"""Read the report of a review, and put each quote at its line in the commit.

A model counts lines badly and sometimes wraps the JSON in Markdown. Both used to lose a whole review that was already paid for.
The strict check of ``repository_actions.verify`` still runs on the result: a quote that is not in the commit refuses the report.
"""
from __future__ import annotations

import json
from bisect import bisect_right
from functools import cache

from . import lazy_re as re, prompt_privacy
from .i18n import tr
from .python_bindings import physical_lines
from .review import unique_object

_MAX_FINDINGS, _MAX_LIMITATIONS, _MAX_ITEMS, _MAX_TEXT, _MAX_SHORT = 32, 16, 8, 4000, 2000


def check_privacy(answer: dict) -> None:
    """Inspect the exact fields of a verified answer before it becomes a local report."""
    blocked = "A verificação de privacidade bloqueou o relatório."
    if prompt_privacy.sensitive(answer["summary"]) or any(map(prompt_privacy.sensitive, answer["limitations"])):
        raise ValueError(blocked)
    for item in answer["findings"]:
        details = (item["observation"], item["recommendation"], item.get("cause"), item.get("impact"),
                   *item.get("preconditions", ()))
        if any(prompt_privacy.sensitive(text) for text in details if text):
            raise ValueError(blocked)
        for citation in (item, *item.get("references", ())):
            if prompt_privacy.sensitive(citation["path"]) or prompt_privacy.sensitive_literal(citation["quote"]):
                raise ValueError(blocked)


def strictly_parsed(text: str) -> dict:
    return json.loads(text, object_pairs_hook=unique_object)


def parsed(text: str) -> dict:
    """The JSON object of an answer, also with a Markdown fence or a sentence around it."""
    try:
        return strictly_parsed(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if not 0 <= start < end or (start == 0 and end == len(text) - 1):
            raise
        return strictly_parsed(text[start:end + 1])


def _cut(value, limit: int):
    """A text that is only too long loses its end. The strict check explains any other problem."""
    return value[:limit - 1] + "…" if isinstance(value, str) and len(value) > limit else value


def _filled(values, limit: int, count: int):
    return [_cut(value, limit) for value in values if value != ""][:count] if isinstance(values, list) else values


def _path(value, files) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    path = value.replace("\\", "/").removeprefix("./")
    if value in files or path in files:
        return value if value in files else path
    ends = [name for name in files if name.endswith("/" + path)]
    return ends[0] if len(ends) == 1 else None


def _squeezed(text: str) -> str:
    return " ".join(text.split())


def _literal_ranges(source: str, path: str):
    """Find Python literals before allowing a whitespace correction; unknown syntax stays exact."""
    if not path.lower().endswith((".py", ".pyi", ".pyw")):
        return None
    import io
    import tokenize

    source = source.replace("\r\n", "\n").replace("\r", "\n")
    offsets = [0]
    for text in source.split("\n")[:-1]:
        offsets.append(offsets[-1] + len(text) + 1)
    starts = {getattr(tokenize, name, None) for name in ("FSTRING_START", "TSTRING_START")} - {None}
    ends = {getattr(tokenize, name, None) for name in ("FSTRING_END", "TSTRING_END")} - {None}
    ranges, opened = [], []

    def position(point):
        return offsets[point[0] - 1] + point[1]

    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            # Some Python tokenizers classify unknown punctuation (such as
            # backticks) as a generic operator even though it isn't Python.
            if (token.exact_type == tokenize.OP
                    or token.type == tokenize.ERRORTOKEN and not token.string.isspace()):
                return None
            if token.type in starts:
                opened.append(token.start)
            elif token.type in ends:
                if not opened:
                    return None
                begin = opened.pop()
                if not opened:
                    ranges.append((position(begin), position(token.end)))
            elif token.type in (tokenize.STRING, tokenize.COMMENT):
                ranges.append((position(token.start), position(token.end)))
    except (IndentationError, SyntaxError, tokenize.TokenError):
        return None
    if opened:
        return None
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return offsets, [start for start, _ in merged], [end for _, end in merged]


def _protected(ranges, start: int, end: int) -> bool:
    _, starts, ends = ranges
    index = bisect_right(starts, start) - 1
    return (index >= 0 and ends[index] > start or
            index + 1 < len(starts) and starts[index + 1] < end)


def _formatted_part(quote: str, text: str, offset: int, ranges, whole: bool) -> bool:
    """Match formatting spaces, retaining every space inside a source literal."""
    words = list(re.finditer(r"\S+", quote))
    if not words:
        return not text.strip() and (text == quote or not _protected(ranges, offset, offset + len(text)))
    pattern = r"(?=(" + r"([ \t]+)".join(re.escape(word.group()) for word in words) + r"))"
    prefix, suffix = quote[:words[0].start()], quote[words[-1].end():]
    for match in re.finditer(pattern, text):
        start, end = match.span(1)
        before, after = text[:start], text[end:]
        if whole and (before.strip() or after.strip()):
            continue
        if whole:
            if before != prefix and _protected(ranges, offset, offset + start + 1):
                continue
            if after != suffix and _protected(ranges, offset + end, offset + len(text) + 1):
                continue
        else:
            if prefix and _protected(ranges, max(offset, offset + start - 1), offset + start + 1):
                if text[max(0, start - len(prefix)):start] != prefix:
                    continue
            if suffix and _protected(ranges, offset + end, offset + end + 1):
                if text[end:end + len(suffix)] != suffix:
                    continue
        for index in range(len(words) - 1):
            begin, finish = match.span(index + 2)
            claimed = quote[words[index].end():words[index + 1].start()]
            if text[begin:finish] != claimed and _protected(ranges, offset + begin, offset + finish):
                break
        else:
            return True
    return False


def _place(item: dict, files: dict[str, str], literals=_literal_ranges, source_lines=physical_lines) -> tuple[str, int, str] | None:
    """Where the quote is in the commit. The text of the quote decides, and the line number only chooses between equal lines."""
    path, line, quote = _path(item.get("path"), files), item.get("line"), item.get("quote")
    if path is None or type(line) is not int or not isinstance(quote, str) or len(quote) > _MAX_TEXT:
        return None
    if "\0" in quote or any(char in quote for char in "\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        return None
    parts = quote.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while parts and not parts[0].strip():
        parts.pop(0)
    while parts and not parts[-1].strip():
        parts.pop()
    if not parts or len(parts[0]) > _MAX_SHORT:
        return None
    quote = parts[0]
    lines = source_lines(files[path])

    def exact(index):
        if len(parts) == 1:
            return quote in lines[index]
        return lines[index:index + len(parts)] == parts

    if 1 <= line <= len(lines) and exact(line - 1):
        return path, line, quote
    found = {number: quote for number, text in enumerate(lines, 1) if quote in text and exact(number - 1)}
    if not found and literals is not None and (wanted := _squeezed(quote)):
        candidates = [index for index, text in enumerate(lines)
                      if len(text) <= _MAX_SHORT and wanted in _squeezed(text)
                      and index + len(parts) <= len(lines)]
        ranges = literals(files[path], path) if candidates else None
        if ranges is not None:
            offsets = ranges[0]
            found = {index + 1: lines[index].strip() for index in candidates
                     if all(len(lines[index + step]) <= _MAX_SHORT and
                            _formatted_part(part, lines[index + step], offsets[index + step], ranges, len(parts) > 1)
                            for step, part in enumerate(parts))}
    if len(found) > 1 and len(re.findall(r"\w", quote)) < 2:
        return None  # a loose bracket is everywhere
    nearest = sorted(found, key=lambda number: abs(number - line))[:2]
    if not nearest or len(nearest) == 2 and abs(nearest[0] - line) == abs(nearest[1] - line):
        return None
    return path, nearest[0], found[nearest[0]]


def valid_reference(reference) -> bool:
    return (isinstance(reference, dict) and set(reference) == {"role", "path", "line", "quote"}
            and reference["role"] in ("source", "sink", "guard", "call", "definition", "context"))


def _finding(item, locate) -> tuple[dict, int] | None:
    """Check every citation before removing duplicates or shortening a report."""
    if not isinstance(item, dict) or (place := locate(item)) is None:
        return None
    moved, seen, references = int(place[1] != item["line"]), {place}, item.get("references")
    if "references" in item:
        if not isinstance(references, list):
            return None
        kept = []
        for reference in references:
            if not valid_reference(reference) or (where := locate(reference)) is None:
                return None
            if len(kept) < _MAX_ITEMS and where not in seen:
                seen.add(where)
                moved += where[1] != reference["line"]
                kept.append({**reference, "path": where[0], "line": where[1], "quote": where[2]})
        references = kept
    changes = {"path": place[0], "line": place[1], "quote": place[2], "references": references, "preconditions": _filled(item.get("preconditions"), _MAX_SHORT, _MAX_ITEMS),
               **{name: _cut(item.get(name), _MAX_TEXT) or None for name in ("cause", "impact")}, **{name: _cut(item.get(name), _MAX_TEXT) for name in ("observation", "recommendation")}}
    return {**item, **{name: value for name, value in changes.items() if name in item}}, moved


def settled(answer, files: dict[str, str], *, first_line: int = 1):
    """The answer with each quote at its line in the commit. The limitations say how many line numbers changed."""
    if not isinstance(answer, dict) or not isinstance(answer.get("findings"), list) or not isinstance(answer.get("limitations"), list):
        return answer  # the strict check explains it
    # An excerpt can start inside a string whose opening delimiter wasn't sent.
    # Keep the token index local to this report, shared by all its citations.
    literals = cache(_literal_ranges) if first_line == 1 else None
    source_lines = cache(physical_lines)

    def locate(citation):
        return _place(citation, files, literals, source_lines)

    results = []
    for item in answer["findings"]:
        result = _finding(item, locate)
        if result is None:
            return answer  # Let the strict check reject the unshortened response.
        if len(results) < _MAX_FINDINGS:
            results.append(result)
    moved = sum(changes for _, changes in results)
    notes = [tr("ANACONDA corrected the line number of 1 quote from its text." if moved == 1 else f"ANACONDA corrected the line numbers of {moved} quotes from their text.")] if moved else []
    return {**answer, "summary": _cut(answer.get("summary"), _MAX_TEXT), "findings": [item for item, _ in results],
            "limitations": [*_filled(answer["limitations"], _MAX_SHORT, _MAX_LIMITATIONS - len(notes)), *notes]}
