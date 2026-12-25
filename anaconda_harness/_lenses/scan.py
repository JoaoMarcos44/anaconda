"""Apply the lens catalog and collect evidence in source order."""
from __future__ import annotations

import itertools
import re
from bisect import bisect_left

from . import prefilter
from .call_sites import _r7b_logical
from .catalog import Lens, Signal
from .command_arguments import (
    _EXEC_DYNAMIC, _POPEN_INTERPRETER, _POPEN_WITH, _alias_calls, _interpreter_stdin,
)
from .controls import _neutralized_statement
from .expressions import (
    _C7_CALL, _R92_CALL, _R9_GO_QUERY, _c7_nosql_text, _c9_query_builder, _r92_compound, _r9_go_request,
    _r9_stdin,
)
from .index import _Exhausted
from .patterns import NEUTRALIZATION_COST, _ALIASES
from .prefilter import _can_match_in_targets, _candidate_lines, _matches_patterns, _sink_patterns, _union
from .redaction import _seg_merge, _seg_signals
from .request_values import _R2_CALL, _R3_LOG, _r2_go_mapping, _r2_nosql, _r3_log_integer, _r8_cookie
from .scopes import _Context
from .serialization import _R4_RESPONSE, _r4_serialized
from .syntax import _IMPORTS, _functions, _normal, _ordered
from .validators import _location_target

WRAPPER_DEPTH = 2
MAX_NEUTRALIZATION_ATTEMPTS = 64


def _no_possible_signal(lens_: Lens, language: str, lines: list[str], logical, normal: dict[int, str], groups,
                        index) -> bool:
    """C7-1: no line of the file can yield any signal of this lens: no required literal of any sink or source
    pattern occurs in the file text nor in its normalized statements, and (injection) no exec alias of the project,
    dynamic exec lookup or interpreter Popen can occur either. Strict over-approximation of the per-line scan."""
    patterns, text = tuple(p for _, ps in groups for p in ps), "\n".join(lines)
    targets = itertools.chain((l.lstrip() for l in lines), (t for i, (t, end) in enumerate(logical) if end > i),
                            normal.values())
    if _can_match_in_targets(patterns, text + "\n" + "\n".join(normal.values()), targets, index):
        return False
    if any(trigger.search(text) for trigger, _ in _R7B_CLASSES.get((lens_.id, language), ())):
        return False  # cycle 7b code-defined sinks: the same whole-file triggers `_recall_7b_sinks` runs them on
    if lens_.id != "injecao":
        return True
    extras = (_EXEC_DYNAMIC,) + ((_POPEN_INTERPRETER, _POPEN_WITH) if language == "python" else ())
    if prefilter._can_match(extras, text):
        return False
    if language in _ALIASES:
        names = index.aliases(language) if index is not None else frozenset(
            m.group("a") for m in map(_ALIASES[language].search, text.splitlines()) if m)
        if any(name in text for name in names):
            return False
    return True


def _findings(lens_: Lens, language: str, path: str, lines: list[str], logical, index=None) -> list[Signal]:
    """Line signals; a sink neutralized by a recognized control is reported as 'guard'."""
    text = "\n".join(lines)
    sinks = _sink_patterns(lens_, language, text)
    groups = (("sink", sinks), ("source", dict(lens_.sources).get(language, ())))
    starts, total = [], 0
    for line in lines:
        starts.append(total)
        total += len(line) + 1
    normal = index.normal(path, logical) if index is not None else _normal(logical)
    if _no_possible_signal(lens_, language, lines, logical, normal, groups, index):
        if index is not None:  # C7-1: literal searches over the file, charged like a whole-file scan
            index.spend(len(lines) // 8 + 1)
        return _seg_signals(lens_, language, path, lines, index)  # C8: segredos structural sinks
    candidates = [_candidate_lines(patterns, text, starts, logical) for _, patterns in groups]
    if index is not None:  # regex calls actually made: prefilter bytes, then per candidate line and pattern
        index.spend(len(lines) + len(text) // 64 + sum(
            (len(lines) if cand is None else len(cand) + len(normal)) * len(_union(tuple(patterns)))
            for (_, patterns), cand in zip(groups, candidates)))
    for (_, patterns), cand in zip(groups, candidates):
        if cand is not None:
            cand.update(i for i, n in normal.items() if any(p.search(n) for p in _union(tuple(patterns))))
    findings = []
    for i in range(len(lines)):
        if (i % 64 == 0 or len(lines[i]) > 1_000) and index is not None and index.exhausted():
            raise _Exhausted
        findings += [Signal(path, i + 1, "guard" if role == "sink" and _unused_import(language, lines, i, text)
                          else role)
                    for (role, patterns), cand in zip(groups, candidates)
                    if (cand is None or i in cand) and (_matches_patterns(patterns, lines, i, logical[i]) or (
                        i in normal and any(p.search(normal[i]) for p in _union(tuple(patterns)))))]
    # K8: an import line is never a sink by itself when every use of what it imports is a sink line of its own
    lines_sink = {s.line - 1 for s in findings if s.role == "sink"}
    findings = [Signal(s.path, s.line, "guard") if s.role == "sink" and _covered_import(
        language, lines, s.line - 1, lines_sink) else s for s in findings]
    hard: set[int] = set()
    if lens_.id == "injecao" and language in _ALIASES:
        findings, hard = _alias_calls(language, path, lines, logical, findings, index)
    if lens_.id == "injecao" and language == "python":
        extras = _interpreter_stdin(lines)
        hard = hard | extras
        known_lines = {s.line for s in findings if s.role == "sink"}
        findings = _ordered(findings + [Signal(path, n, "sink") for n in sorted(extras - known_lines)])
    if lens_.id == "segredos":  # C8: structural sinks (S1, S2, S4 inbound, S5) are hard
        findings, hard = _seg_merge(findings, hard, _seg_signals(lens_, language, path, lines, index))
    if lens_.id in _R7B_LENSES and index is not None:  # cycle 7b recall sinks defined in code (see that block)
        findings, hard = _with_recall_7b(lens_, language, path, lines, logical, findings, hard, index)
    neutral = dict(lens_.neutralizers).get(language, ())
    if not any(s.role == "sink" for s in findings):
        return findings
    code = index.code(path) if index is not None else None
    context, output, attempts, opened = _Context(language, lines, logical, text, lens_, index, code,
                                                            path), [], 0, False
    for s in findings:
        # Once a sink stays open (or the attempt budget runs out) the lens is selected anyway: stop checking.
        if s.role == "sink" and s.line in hard:
            opened = True
        elif s.role == "sink" and not opened and attempts < MAX_NEUTRALIZATION_ATTEMPTS:
            attempts += 1
            if index is not None:
                index.spend(NEUTRALIZATION_COST * (1 + len(neutral)))
            if _neutralized_statement(neutral, sinks, context, s.line - 1) or _location_target(context, s.line - 1):
                s = Signal(s.path, s.line, "guard")
            else:
                opened = True
        output.append(s)
    return output


def _imported_names(language: str, m: re.Match) -> list[str]:
    groups = m.groupdict()
    if language in ("go", "java") or (language == "python" and groups.get("m")):
        name = groups.get("a") or (groups.get("m") or "").replace("/", ".").split(".")[-1]
        if language == "go" and re.fullmatch(r"v\d+", name or ""):
            name = (groups.get("m") or "").split("/")[-2]
        return [name] if name else []
    if language == "rust":
        return re.findall(r"\w+", groups.get("n") or "") if groups.get("n") else [(groups.get("m") or "").split("::")[-1]]
    text = groups.get("n") or groups.get("r") or ""
    return [x for x in re.findall(r"(?:\bas\s+)?(\w+)", re.sub(r"\b\w+\s+as\s+", "", text)) if x not in ("type", "as")]


def _unused_import(language: str, lines: list[str], i: int, text: str) -> bool:
    """An import line is not a sink by itself: only when none of the imported names is used in the file."""
    pattern = _IMPORTS.get(language)
    m = pattern.match(lines[i]) if pattern else None
    if not m:
        return False
    names = [n for n in _imported_names(language, m) if n and n != "_"]
    alias = _ALIASES.get(language)
    rest = "\n".join(l for k, l in enumerate(lines)
                      if k != i and not (alias and alias.search(l)) and not (pattern.match(l)))
    return not any(re.search(r"(?<![\w$.])" + re.escape(n) + r"\b", rest) for n in names)


def _covered_import(language: str, lines: list[str], i: int, lines_sink: set[int]) -> bool:
    """The import at line i is used, and only on lines that are sinks themselves (the call sites decide)."""
    pattern = _IMPORTS.get(language)
    m = pattern.match(lines[i]) if pattern else None
    if not m:
        return False
    names = [n for n in _imported_names(language, m) if n and n != "_"]
    usage = re.compile(r"(?<![\w$.])(?:" + "|".join(map(re.escape, names)) + r")\b") if names else None
    uses = [k for k, l in enumerate(lines) if k != i and usage is not None and not pattern.match(l) and usage.search(l)]
    if language == "go":  # M7c: calls of encode-only members are not decoder uses
        return bool(uses) and all(k in lines_sink or all(
            re.match(r"\s*\.\s*(?:NewEncoder|Marshal|MarshalIndent)\(", lines[k][u.end():]) for u in usage.finditer(lines[k]))
            for k in uses)
    return bool(uses) and all(k in lines_sink for k in uses)


def _wrappers(files, signals: dict[str, list[Signal]], index=None) -> None:
    """Record calls to local functions that contain a sink (depth 1-2), per language, as 'wrapper'. C7-1: the
    definitions of a file are only computed (and charged) when it holds a marked sink or a call to a wrapper name."""
    functions: dict[str, list] = {}

    def defs(c):
        if c not in functions:
            l, lines = files[c]
            functions[c] = _functions(l, lines)
            if index is not None:  # definition scan plus the brace walk of every definition
                index.spend(len(lines) + sum(end - start_index + 1 for _, start_index, end in functions[c]) // 32)
        return functions[c]
    for ident, sequence in signals.items():
        marked = {(s.path, s.line) for s in sequence if s.role == "sink"}
        seen: set[str] = set()
        for _ in range(WRAPPER_DEPTH):
            lines_marked: dict[str, list[int]] = {}
            for c2, n in sorted(marked):
                lines_marked.setdefault(c2, []).append(n)
            names = {(files[c][0], name) for c in files if c in lines_marked for name, start_index, end in defs(c)
                     if name not in seen and _any_between(lines_marked[c], start_index + 1, end + 1)}
            if not names:
                break
            seen |= {name for _, name in names}
            new = _calls(files, defs, names, index)
            sequence.extend(s for s in new if s not in sequence)
            marked = {(s.path, s.line) for s in new}


def _any_between(ordered: list[int], a: int, b: int) -> bool:
    k = bisect_left(ordered, a)
    return k < len(ordered) and ordered[k] <= b


def _calls(files, defs, names: set[tuple[str, str]], index=None) -> list[Signal]:
    found = []
    for path, (language, lines) in files.items():
        targets = sorted(n for l, n in names if l == language)
        if not targets:
            continue
        call = re.compile(r"(?<![\w$])(" + "|".join(map(re.escape, targets)) + r")\s*\(")
        if index is not None:
            index.spend(len(lines) // 8 + 1)
        if not call.search("\n".join(lines)):  # `\s*` may cross lines in the joined text: over-approximation
            continue
        definitions = {start_index: name for name, start_index, _ in defs(path)}
        found += [Signal(path, i + 1, "wrapper") for i, line in enumerate(lines)
                    if any(m.group(1) != definitions.get(i) for m in call.finditer(line))]
    return found


# ===================================================================================================================
# Cycle 7b recall sinks defined in code (the pattern-expressible ones, R1/R5/R6/R7 and R2a in TS/Python, live in
# lenses.json). Classes: R2 Mongo filters fed by request data (injecao), R3 whole request headers/body/cookies logged
# and R4 secret-bearing types serialized into a response (segredos), R8 unsigned client-state cookies decoded into a
# struct (desserializacao, CWE-565). Each class judges its own lines: an open line is a sink no later control clears
# (reported in `hard`); a credited one is a 'guard'. The credits reuse the existing machinery (_protected: K8/P13 MAC
# guards, allowlists, helpers; _sem_mascaras: K12). `_R7B_CLASSES` maps (lens, language) to (trigger, class): the
# trigger is a regex over the blanked file and the literal prefilter of the class (a file it does not match is never
# analysed by that class).
# ===================================================================================================================
_R7B_LENSES = frozenset(("injecao", "segredos", "desserializacao"))


def _with_recall_7b(lens_: Lens, language: str, path: str, lines: list[str], logical, findings, hard, index):
    """Merge the code-defined recall sinks of the file into the line signals: open lines are added as sinks (and to
    `hard`, so no later control clears them); credited ones as 'guard' when the line has no signal yet."""
    marks = _recall_7b_sinks(lens_, language, path, lines, index, logical)
    if not marks:
        return findings, hard
    open_items = {n for n, opened in marks.items() if opened}
    known_lines = {s.line for s in findings if s.role in ("sink", "guard")}
    new = [Signal(path, n, "sink" if opened else "guard") for n, opened in sorted(marks.items()) if n not in known_lines]
    findings = [Signal(s.path, s.line, "sink") if s.role == "guard" and s.line in open_items else s for s in findings]
    return _ordered(findings + new), hard | open_items


def _recall_7b_sinks(lens_: Lens, language: str, path: str, lines: list[str], index, logical=None) -> dict:
    """{1-based line: open?} of the code-defined recall sinks of one file for one lens (cached per lens and file;
    one whole-file trigger scan charged at 1/8 unit per line)."""
    if index is None or path not in index.files:
        return {}
    key = ("recall7b", lens_.id, path)
    if key in index._summaries:
        return index._summaries[key]
    triggers = _R7B_CLASSES.get((lens_.id, language), ())
    if not any(g.search("\n".join(lines)) for g, _ in triggers):
        # integration: same raw-text test as the cycle-7b prefilter trigger, before paying for the blanked code
        index.spend(len(lines) // 8 + 1)
        index._summaries[key] = {}
        return {}
    code = index.code(path)
    index.spend(len(code) // 8 + 1)
    text, output = "\n".join(code), {}
    classes = [(g, f) for g, f in _R7B_CLASSES.get((lens_.id, language), ()) if g.search(text)]
    if classes:
        logical = logical if logical is not None else _r7b_logical(index, path)
        context = _Context(language, lines, logical, "\n".join(lines), lens_, index, code, path)
        for _, class_name in classes:
            for n, opened in class_name(context).items():
                output[n] = output.get(n, False) or opened
    index._summaries[key] = output
    return output


_R7B_CLASSES = {
    ("injecao", "typescript"): ((_R2_CALL, _r2_nosql), (_R92_CALL, _r92_compound),
                               (_C7_CALL["typescript"], _c7_nosql_text)),
    ("injecao", "python"): ((_R2_CALL, _r2_nosql), (re.compile(r"Popen|create_subprocess_exec"), _r9_stdin),
                           (_R92_CALL, _r92_compound), (_C7_CALL["python"], _c7_nosql_text)),
    ("injecao", "go"): ((re.compile(r"\bbson\.[MD]\b"), _r2_go_mapping), (_R9_GO_QUERY, _r9_go_request),
                       (_C7_CALL["go"], _c7_nosql_text)),
    ("injecao", "java"): ((_C7_CALL["java"], _c7_nosql_text),),
    ("injecao", "rust"): ((re.compile(r"\bQueryBuilder\b|\.separated\("), _c9_query_builder),),
    ("segredos", "typescript"): ((_R3_LOG["typescript"], _r3_log_integer),),
    ("segredos", "python"): ((_R3_LOG["python"], _r3_log_integer), (_R4_RESPONSE["python"], _r4_serialized)),
    ("segredos", "go"): ((_R3_LOG["go"], _r3_log_integer), (_R4_RESPONSE["go"], _r4_serialized)),
    ("segredos", "java"): ((_R3_LOG["java"], _r3_log_integer), (_R4_RESPONSE["java"], _r4_serialized)),
    ("segredos", "rust"): ((_R4_RESPONSE["rust"], _r4_serialized),),
    ("desserializacao", "python"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "typescript"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "go"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "rust"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
}
