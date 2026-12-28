"""Read local A/B inputs and report precheck results without exposing case data."""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from heapq import nsmallest
import io
import json
import math
import ntpath
from pathlib import Path, PureWindowsPath
import re

from . import prompt_privacy
from .contained_files import regular_file
from .rsi_dataset import IntegrityViolation, validate_dataset_root
from .rsi_metrics import ARM, InconsistentMetrics, _hits, _valid_case, matches_prompt_budget


class CaseError(ValueError):
    """A fixed diagnostic and, when available, its metadata document and line."""

    def __init__(self, code: str, source: str | None = None, line: int | None = None):
        super().__init__(code)
        self.code = code
        self.source = source
        self.line = line


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _finite_number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError
    return value


def json_object(text: str) -> dict:
    """Read an unambiguous object from a dataset or an evaluation report."""
    # Decoder recursion limits differ across Python versions. Bound nesting
    # before allocating containers, skipping escapes and quoted delimiters.
    depth, quoted = 0, False
    for match in re.finditer(r'\\.|["{}\[\]]', text):
        token = match[0]
        if token == '"':
            quoted = not quoted
        elif not quoted:
            depth += 1 if token in "[{" else -1
            if not 0 <= depth <= 64:
                raise ValueError
    value = json.loads(text, object_pairs_hook=_unique, parse_constant=_finite_number,
                       parse_float=_finite_number)
    if not isinstance(value, dict):
        raise ValueError
    return value


def _records(folder: Path, source: str):
    try:
        with regular_file(folder / source, single_link=True) as binary:
            with io.TextIOWrapper(binary, encoding="utf-8", newline=None) as stream:
                for number, line in enumerate(stream, 1):
                    if not line.strip():
                        continue
                    try:
                        record = json_object(line)
                    except (ValueError, RecursionError):
                        raise CaseError("invalid_record", source, number) from None
                    yield number, record
    except (OSError, UnicodeError):
        raise CaseError("document_unreadable", source) from None


def _portable(value, *, component: bool = False) -> bool:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return False
    parts = value.split("/")
    if component and len(parts) != 1:
        return False
    for part in parts:
        if (not part or part in {".", ".."} or part.casefold() == ".git" or part.endswith((" ", "."))
                or any(char in '<>"|?*' or ord(char) < 32 or ord(char) == 127
                       or 0xD800 <= ord(char) <= 0xDFFF for char in part)
                or (ntpath.isreserved(part) if hasattr(ntpath, "isreserved") else PureWindowsPath(part).is_reserved())):
            return False
    return True


def _case_records(folder: Path):
    source = "casos.jsonl"
    cases = {}
    for line, record in _records(folder, source):
        ident = record.get("id")
        if not isinstance(ident, str) or not ident.strip():
            raise CaseError("invalid_record", source, line)
        if not _portable(ident, component=True):
            raise CaseError("invalid_path", source, line)
        if ident in cases:
            raise CaseError("duplicate_id", source, line)
        language, files, target = record.get("language"), record.get("files"), record.get("target")
        if (not isinstance(language, str) or not language.strip() or not language.isprintable()
                or prompt_privacy.sensitive(language) or not isinstance(record.get("query"), str)
                or not isinstance(files, list) or not files or not isinstance(target, dict)
                or not isinstance(target.get("file"), str) or not isinstance(target.get("symbol"), str)):
            raise CaseError("invalid_record", source, line)
        if any(not _portable(name) for name in files) or not _portable(target["file"]):
            raise CaseError("invalid_path", source, line)
        if target["file"] not in files:
            raise CaseError("unlisted_target", source, line)
        record["files"] = list(dict.fromkeys(files))
        cases[ident] = (line, record)
    if not cases:
        raise CaseError("empty_cases", source)
    return cases


def _oracle_records(folder: Path):
    source = "gabarito.jsonl"
    oracles = {}
    for line, record in _records(folder, source):
        ident = record.get("id")
        if not isinstance(ident, str) or not ident.strip():
            raise CaseError("invalid_record", source, line)
        if not _portable(ident, component=True):
            raise CaseError("invalid_path", source, line)
        if ident in oracles:
            raise CaseError("duplicate_id", source, line)
        oracles[ident] = (line, record)
    return oracles


def _line_count(path: Path, line: int) -> int:
    try:
        with regular_file(path, single_link=True) as binary:
            with io.TextIOWrapper(binary, encoding="utf-8", newline=None) as stream:
                total, last = 0, ""
                while chunk := stream.read(64 * 1024):
                    total += chunk.count("\n")
                    last = chunk[-1]
                return total + int(bool(last) and last != "\n")
    except (OSError, UnicodeError):
        raise CaseError("file_unreadable", "casos.jsonl", line) from None


def _line_pairs(mapping, counts: dict[str, int], line: int) -> set[tuple[str, int]]:
    source = "gabarito.jsonl"
    if not isinstance(mapping, dict):
        raise CaseError("invalid_record", source, line)
    pairs = set()
    for name, values in mapping.items():
        if not _portable(name):
            raise CaseError("invalid_path", source, line)
        if name not in counts:
            raise CaseError("unlisted_source", source, line)
        if not isinstance(values, list):
            raise CaseError("invalid_record", source, line)
        for value in values:
            if type(value) is int:
                number = value
            elif isinstance(value, str) and value.isdecimal():
                try:
                    number = int(value)
                except ValueError:
                    raise CaseError("invalid_line", source, line) from None
            else:
                raise CaseError("invalid_line", source, line)
            if number < 1 or number > counts[name]:
                raise CaseError("invalid_line", source, line)
            pairs.add((name, number))
    return pairs


def _possible_precision(precision, hits: int, high: int) -> bool:
    """Find an integer selection size using the same quotient as the evaluator."""
    low = hits
    while low <= high:
        count = (low + high) // 2
        measured = hits / count
        if measured == precision:
            return True
        if measured > precision:
            low = count + 1
        else:
            high = count - 1
    return False


def _legacy_selection(scores: dict, first: int, last: int, unrelated: int) -> bool:
    """Can any relevant hit count in [first, last] match the precision and byte bounds?"""
    precision = scores["precisao_relevantes"]
    if precision == 0:
        # Only an explicit line byte count can rule out the empty selection.
        return first == 0 and (unrelated > 0 or not scores.get("bytes_linhas"))

    # Even empty lines need one LF between neighbors. Without bytes_linhas,
    # all the recorded bytes are an upper bound for the content alone.
    limit = min(last + unrelated, scores.get("bytes_linhas", scores["bytes"]) + 1)
    first = first or 1
    if first > last or first > limit:
        return False
    if precision == 1:
        return True
    if not unrelated or (limit > 2**26 and first / min(first + unrelated, limit) > precision):
        return False

    if last - first >= 32 and limit <= 2**26:
        # Distinct fractions with denominators up to D differ by at least 1/D**2.
        # For D <= 2**26 that gap exceeds a binary64 rounding interval in [0, 1].
        # Only the nearest fraction can work. Check its smallest allowed multiple.
        ratio = Fraction(precision).limit_denominator(limit)
        hits, selected = ratio.numerator, ratio.denominator
        if hits / selected != precision:
            return False
        copies = (first + hits - 1) // hits
        return (copies * hits <= last and copies * selected <= limit
                and copies * (selected - hits) <= unrelated)

    for hits in range(first, min(last, limit) + 1):
        if _possible_precision(precision, hits, min(hits + unrelated, limit)):
            return True
    return False


@dataclass(frozen=True)
class _Case:
    line: int
    language: str
    essential_lines: int
    relevant_lines: int
    source_lines: int

    def checked_scores(self, row: dict) -> tuple[dict, int]:
        try:
            scores = row["bracos"][ARM]
        except (KeyError, TypeError):
            raise InconsistentMetrics from None
        if not _valid_case(scores):
            raise InconsistentMetrics
        essential = _hits(scores["recall_essenciais"], self.essential_lines)
        relevant = None
        if "recall_relevantes" in scores:
            relevant = _hits(scores["recall_relevantes"], self.relevant_lines)
        if "linhas" in scores:
            selected = scores["linhas"]
            if type(selected) is not int or not 0 <= selected <= self.source_lines:
                raise InconsistentMetrics
            matches = _hits(scores["precisao_relevantes"], selected)
            if relevant is not None and matches != relevant:
                raise InconsistentMetrics
            if selected - matches > self.source_lines - self.relevant_lines:
                raise InconsistentMetrics
            relevant = matches
        else:
            # Only nonessential relevant lines can add to the known essential hits.
            if relevant is None:
                first, last = essential, essential + self.relevant_lines - self.essential_lines
            else:
                first = last = relevant
            if not _legacy_selection(scores, first, last, self.source_lines - self.relevant_lines):
                raise InconsistentMetrics
        # Essential lines are included in the evaluator's set of relevant lines.
        if relevant is not None and not 0 <= relevant - essential <= self.relevant_lines - self.essential_lines:
            raise InconsistentMetrics
        return scores, essential


@dataclass(frozen=True)
class CheckedCases:
    counts: dict[str, int]
    by_id: dict[str, _Case] = field(repr=False)

    def matches(self, data: dict) -> bool:
        """Compare each ID and its language without depending on evaluation order."""
        rows = data.get("casos") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) != len(self.by_id):
            return False
        remaining = self.by_id.copy()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                return False
            case = remaining.pop(row["id"], None)
            if case is None or case.language != row.get("linguagem"):
                return False
        return True

    def validate_scores(self, data: dict) -> None:
        """Validate every paired result even when the operator did not request case details."""
        for row in data["casos"]:
            self.by_id[row["id"]].checked_scores(row)

    def _scores(self, data: dict, budget_bytes: int | None):
        """Use only numeric scores and a failure flag after checking identities."""
        if budget_bytes is not None and not matches_prompt_budget(data, budget_bytes):
            raise InconsistentMetrics
        for row in data["casos"]:
            case = self.by_id[row["id"]]
            scores, hits = case.checked_scores(row)
            values = {"missing_lines": case.essential_lines - hits, "recall": scores["recall_essenciais"],
                      "precision": scores["precisao_relevantes"], "bytes": scores["bytes"],
                      "failed": "erro" in scores}
            if "recall_relevantes" in scores:
                values["relevant_recall"] = scores["recall_relevantes"]
            if budget_bytes is not None and "bytes_prompt" in scores:
                size = scores["bytes_prompt"]
                values.update(prompt_bytes=size, remaining_bytes=budget_bytes - size)
            yield case, values

    def details(self, data: dict, limit: int, *, budget_bytes: int | None = None) -> list[dict]:
        """Summarize the weakest checked cases by input line, retaining no evaluator text."""
        def rows():
            for case, scores in self._scores(data, budget_bytes):
                yield {"line": case.line, "essential_lines": case.essential_lines, **scores}

        return nsmallest(limit, rows(), key=lambda r: (not r["failed"], r["recall"], r["precision"], r["line"]))


def _priority(change: dict) -> tuple[int, int]:
    before, after = change["baseline"], change["candidate"]
    if after["failed"] and not before["failed"]:
        rank = 0
    elif before["missing_lines"] == 0 and after["missing_lines"]:
        rank = 1
    elif after["missing_lines"] > before["missing_lines"]:
        rank = 2
    elif after["precision"] < before["precision"]:
        rank = 3
    elif ("relevant_recall" in before and "relevant_recall" in after
          and after["relevant_recall"] < before["relevant_recall"]):
        rank = 4
    else:
        rank = 5
    return rank, change["line"]


@dataclass
class CaseComparison:
    """Two measurements of one local diff, kept outside the journal and patch history."""
    limit: int
    budget_bytes: int | None = None
    details: list[dict] | None = field(default=None, init=False)
    _baseline: dict[int, dict] | None = field(default=None, init=False, repr=False)

    def add(self, checked: CheckedCases, data: dict) -> None:
        if self._baseline is None:
            self._baseline = {case.line: scores for case, scores in checked._scores(data, self.budget_bytes)}
            return

        def changes():
            for case, candidate in checked._scores(data, self.budget_bytes):
                baseline = self._baseline[case.line]
                # Only compare optional measurements present on both sides.
                if any(baseline[key] != candidate[key] for key in baseline.keys() & candidate.keys()):
                    yield {"line": case.line, "essential_lines": case.essential_lines,
                           "baseline": baseline, "candidate": candidate}

        self.details = nsmallest(self.limit, changes(), key=_priority)


def case_documents(folder: Path):
    """Pair validated case and oracle records for the local reader and the offline evaluator."""
    folder = Path(folder)
    try:
        validate_dataset_root(folder)
    except IntegrityViolation:
        raise CaseError("invalid_root") from None
    cases = _case_records(folder)
    oracles = _oracle_records(folder)
    for ident, (case_line, case) in cases.items():
        if ident not in oracles:
            raise CaseError("missing_oracle", "casos.jsonl", case_line)
        oracle_line, oracle = oracles[ident]
        if oracle.get("essenciais") is None or oracle["essenciais"] == {}:
            raise CaseError("empty_essentials", "gabarito.jsonl", oracle_line)
        yield case_line, case, oracle_line, oracle
    for ident, (oracle_line, _) in oracles.items():
        if ident not in cases:
            raise CaseError("orphan_oracle", "gabarito.jsonl", oracle_line)


def oracle_lines(oracle: dict, counts: dict[str, int], line: int):
    """Resolve both sets against the same physical files the caller will measure."""
    essential = _line_pairs(oracle["essenciais"], counts, line)
    if not essential:
        raise CaseError("empty_essentials", "gabarito.jsonl", line)
    return essential, _line_pairs(oracle.get("relevantes", {}), counts, line)


def inspect_cases(folder: Path) -> CheckedCases:
    """Keep the checked identities in memory for matching against the evaluator."""
    folder = Path(folder)
    by_id = {}
    languages = set()
    file_count = essential_count = relevant_count = 0
    for case_line, case, oracle_line, oracle in case_documents(folder):
        ident, language, files = case["id"], case["language"], case["files"]
        counts = {name: _line_count(folder / "casos" / ident / name, case_line) for name in files}
        essential, additional = oracle_lines(oracle, counts, oracle_line)
        relevant = essential | additional
        by_id[ident] = _Case(case_line, language, len(essential), len(relevant), sum(counts.values()))
        languages.add(language)
        file_count += len(files)
        essential_count += len(essential)
        relevant_count += len(relevant)
    totals = {"cases": len(by_id), "files": file_count, "languages": len(languages),
              "essential_lines": essential_count, "relevant_lines": relevant_count}
    return CheckedCases(totals, by_id)


def check_cases(folder: Path) -> dict[str, int]:
    """Check A/B inputs locally, returning counts and no case-specific values."""
    return inspect_cases(folder).counts
