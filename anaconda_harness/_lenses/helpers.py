"""Trace helper return values and their callers."""
from __future__ import annotations

import posixpath
import re

from .constants import _LENSES_P4, _parameter_identifiers, _without_config
from .index import _ASYNCHRONOUS, _TEST, _imported_module, _matches_module
from .operands import _data_names
from .path_joins import (
    _ga_bases_ok, _ga_file, _gb_only_component, _gb_rel_in_next, _gb_value, _gb_without_joins,
)
from .patterns import _RETURN_IN
from .prefilter import _sink_patterns
from .scopes import _Context, _at_top, _last_assignment, _output, _reassigns, _scope, _sentinel_excluded
from .syntax import (
    _Code, _QUALIFIED_JAVA, _RESERVED, _SPACE_SCORE, _arguments, _balance, _call_end, _candidates, _identifiers,
    _indent, _logic, _truncated_statement, _without_blocks, _without_texts,
)
from .validators import _location_target

# ----------------------------------------------------------------------------------------------------------------
# Cycle 8 G-A / G-C (all names `_ga_`). G-A: a sink argument bound from a call of a helper defined in the analysed
# files is credited when every value the helper hands back is either null-like (excluded at the call site: guard
# with exit, Rust `?` / `Some(p) =>` arm / `if let`, Java `orElseThrow`) or a value the lens's own inline guards
# credit when that return is judged as a synthetic sink of the lens in the helper's file. G-C: framework file APIs
# that confine a name to a directory (werkzeug/Django safe_join, Go os.OpenInRoot / http.Dir) with a trusted root.
# Hooks (outside this block): `_protected.own` (G-A) and `_via_helper` (G-C).

_GA_LENSES = frozenset(("caminho", "ssrf_xxe_redirect", "injecao"))
_GA_SINK = {  # the synthetic sink a returned value is judged as (the lens's own guards decide)
    "caminho": {"python": "open(@)", "typescript": "fs.readFileSync(@);", "go": "os.Open(@)",
                "rust": "std::fs::read(@);", "java": "Files.readAllBytes(@);"},
    "ssrf_xxe_redirect": {"python": "requests.get(@)", "typescript": "fetch(@);", "go": "http.Get(@)",
                          "rust": "reqwest::get(@);", "java": "new URL(@).openStream();"},
}
_GA_NULL = re.compile(r"\s*(?:None|null|undefined|nil|Option::None|\"\"|''|Optional\.empty\(\)|Err\(.*\))\s*;?\s*")
_GA_WRAPPER = re.compile(r"\s*(?P<w>Some|Ok|Optional\.of|Optional\.ofNullable)\(\s*(?P<v>.*?)\s*\)\s*;?\s*")
_GA_ERROR_GO = re.compile(r"\s*(?:errors\.New\(.*\)|fmt\.Errorf\(.*\)|Err[A-Z]\w*|&?[A-Z]\w*Error\{.*\})\s*")
_GA_CALL = (r"(?P<aw>await\s+|try\s+)?(?P<q>(?:(?:self|this)\.|[A-Za-z_]\w*(?:\.|::))?)(?P<f>[A-Za-z_]\w*)\s*\(")
_GA_ASSIGN = re.compile(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:mut\s+)?(?:[A-Z][\w.]*(?:<[\w<>, ?.]*>)?(?:\[\])?\s+)?"
                       r"(?P<x>[A-Za-z_$][\w$]*)(?:\s*,\s*(?P<e>[A-Za-z_]\w*))?\s*(?::\s*[^=\n]{1,80}?)?\s*:?=\s*"
                       + _GA_CALL)
_GA_REST = {  # what may follow the helper call in the binding statement, and the exclusion it gives
    "propagado": re.compile(r"\s*(?:\.ok_or(?:_else)?\([^\n]*\)\s*)?\?\s*;\s*$|\s*\.orElseThrow\([^\n]*\)\s*;\s*$"),
    "simples": re.compile(r"\s*;?\s*$"),
}
_GA_ROOT_API = {  # G-C: framework calls confining their name argument to their (first) directory argument
    "go": re.compile(r"(?<![\w.])(?:os\.OpenInRoot|http\.Dir)\("),
}


def _ga_memo(index) -> dict:
    return vars(index).setdefault("_ga_memo", {})


def _ga_definition(context: _Context, name: str, q: str, k: int):
    """(file, first line, last line) of the single analysed definition the call at line k resolves to (the same
    resolution as `_Index.summary`; Go: also a plain function of the same package directory), else None."""
    project_index, language, path = context.index, context.language, context.path
    candidates = [d for d in project_index.defs(language, name) if d[0] == path or not _TEST.search(d[0])]
    q = q.strip()
    q = q[:-2] if q.endswith("::") else q[:-1] if q.endswith(".") else q
    own, code = project_index.classes(path, k), project_index.code(path)
    if q in ("self", "this"):
        selected = [d for d in candidates if d[0] == path and own and project_index.classes(d[0], d[1])[:1] == own[:1]]
    elif not q:
        selected = [d for d in candidates if d[0] == path and
                      (not project_index.classes(d[0], d[1]) or project_index.classes(d[0], d[1])[0] in own)]
        if not selected and not any(d[0] == path for d in candidates):
            if language == "go":
                selected = [d for d in candidates if posixpath.dirname(d[0]) == posixpath.dirname(path)
                              and not re.match(r"\s*func\s*\(", project_index.code(d[0])[d[1]])]
            else:
                module = _imported_module(language, code, name, False)
                selected = [d for d in candidates if module and _matches_module(path, d[0], module, language)
                              and not project_index.classes(d[0], d[1])]
    elif re.fullmatch(r"[A-Za-z_]\w*", q) and language in ("python", "typescript", "rust"):
        module = _imported_module(language, code, q, True)
        selected = [d for d in candidates if not project_index.classes(d[0], d[1]) and module
                      and _matches_module(path, d[0], module, language)]
    else:
        selected = []
    if len(selected) != 1:
        return None
    c, start_index, _, body = selected[0]
    if any(start_index <= x <= start_index + len(body) for x in getattr(project_index.code(c), "uncertain", ())):
        return None
    return c, start_index, start_index + len(body) - 1


def _ga_shadowed(context: _Context, name: str, c: str, start_index: int) -> bool:
    """The helper name is rebound in the caller's file or the helper's file (any binding but its definition)."""
    project_index = context.index
    memo, key = _ga_memo(project_index), ("sombreado", context.lens.id, context.path, name, c, start_index)
    if key not in memo:
        memo[key] = _ga_shadowed_in(context, name, c, start_index)
    return memo[key]


def _ga_shadowed_in(context: _Context, name: str, c: str, start_index: int) -> bool:
    project_index = context.index
    for file in dict.fromkeys((context.path, c)):
        code = project_index.code(file)
        project_index.spend(len(code) // 8 + 1)
        if name in _parameter_identifiers(_ga_file(context, file)):
            return True
        if any(_reassigns(line, name) for j, line in enumerate(code) if not (file == c and j == start_index)):
            return True
    return False


def _ga_outputs(language: str, code: list[str], start_index: int, end: int):
    """[(line, kind, start, end, value)] of every way the helper body hands a value back: kind 'nulo' (null-like),
    'erro' (a Go error result), 'valor' (`value` at columns start..end of the line, to be judged). Python/TS falling
    off the end is a 'nulo'. None when some exit cannot be parsed (fail closed)."""
    outputs = []
    for j in range(start_index + 1, end + 1):
        stripped = _without_texts(code[j])
        if re.search(r"\byield\b", stripped) or (language == "python" and re.match(r"\s*(?:async\s+)?def\s", stripped)):
            return None
        findings = list(_RETURN_IN.finditer(stripped))
        if len(findings) != len(re.findall(r"\breturn\b", stripped)):
            return None
        for m in findings:
            expr = m.group("e").strip()
            end_e = m.end("e")
            if language != "python" and stripped[end_e:end_e + 1] == ";":
                end_e += 1
            if _balance(expr) != 0 or (language != "python" and stripped[m.end("e"):m.end("e") + 1] not in (";", "}", "")):
                return None
            outputs.append(_ga_classifies(language, code, j, stripped.index("return", m.start()), end_e, expr))
        if language == "rust":
            text = stripped.strip()
            if re.search(r"\bbreak\s+[^\s;']", text):
                return None
            if "=>" in text:
                arm = text.split("=>", 1)[1].strip().rstrip(",").strip()
                if not (arm.endswith("{") or arm.startswith("return") or _GA_NULL.fullmatch(arm)
                        or arm.endswith(";")):
                    return None
                continue
            if (not text or j == start_index or text.endswith((";", "{", ",", "(", "[", "&&", "||", "+", "=", "-", "*", "|"))
                    or text == "}" or text.startswith("return")):
                continue
            if text.endswith(("}", ")", "]")) and re.fullmatch(r"[)\]}]+", text):
                return None
            if text.endswith("}"):
                return None
            start = len(stripped) - len(stripped.lstrip())
            outputs.append(_ga_classifies(language, code, j, start, start + len(text), text))
    if any(s is None for s in outputs):
        return None
    if language in ("python", "typescript"):
        base = next((_indent(l) for l in code[start_index + 1:end + 1] if l.strip() and l.strip() not in ("{", "}")), None)
        last_assignment = next((l for l in reversed(code[start_index + 1:end + 1]) if l.strip() and l.strip() not in ("}", "};")), "")
        if base is None or _indent(last_assignment) != base or not re.match(r"\s*(?:return\b|raise\b|throw\b)", last_assignment):
            outputs.append((end, "nulo", 0, 0, ""))
    return outputs


def _ga_classifies(language: str, code: list[str], j: int, a: int, b: int, expr: str):
    expr = expr.strip().rstrip(";").strip()
    if expr.startswith("return"):
        expr = expr[len("return"):].strip()
    if language == "go":
        parts = [x.strip() for x in _arguments("(" + expr + ")")] if expr else []
        if len(parts) == 2:
            if parts[1] == "nil":
                expr = parts[0]
            elif _GA_ERROR_GO.fullmatch(parts[1]) or (parts[1] == "err" and re.search(
                    r"\bif\b[^{\n]*\berr\s*!=\s*nil\s*\{\s*$", next((_without_texts(code[t]) for t in range(j - 1, -1, -1)
                                                                    if code[t].strip()), ""))):
                return (j, "erro", a, b, "")
            else:
                return None
        elif len(parts) != 1:
            return None
    if not expr or _GA_NULL.fullmatch(expr):
        return (j, "nulo", a, b, "")
    wrapper = _GA_WRAPPER.fullmatch(expr)
    if wrapper:
        expr = wrapper.group("v")
        if not expr or _GA_NULL.fullmatch(expr) or _GA_WRAPPER.fullmatch(expr):
            return None
    return (j, "valor", a, b, expr)


def _ga_verdict(context: _Context, c: str, start_index: int, end: int):
    """(credited, may hand back a null, may hand back a Go error) for the helper at c[ini..fim]; memoized per
    selection (recursive calls of a helper under evaluation get no credit)."""
    project_index, lens_ = context.index, context.lens
    memo, key = _ga_memo(project_index), ("veredito", lens_.id, c, start_index)
    if key in memo:
        return memo[key]
    memo[key] = (False, True, True)
    language, lines = project_index.files[c]
    code = project_index.code(c)
    outputs = _ga_outputs(language, code, start_index, end)
    values = [s for s in outputs or () if s[1] == "valor"]
    ok = bool(values) and all(_ga_return_ok(context, c, j, a, b, v) for j, _, a, b, v in values)
    if ok and lens_.id == "caminho":
        ok = _ga_bases_ok(context, c, start_index, end)
    result = (ok, any(s[1] == "nulo" for s in outputs or ()), any(s[1] == "erro" for s in outputs or ()))
    memo[key] = result
    return result


class _GaContext(_Context):
    """Synthetic helper view: a check on a value derived from the returned one never credits the returned value."""

    def aliases(self, value: str, i: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return (), super().aliases(value, i)[1]


def _ga_return_ok(context: _Context, c: str, j: int, a: int, b: int, value: str) -> bool:
    """The helper's file with this return replaced by the lens's synthetic sink of `value`: the lens's own inline
    guards (dominating checks with exit, containment, allowlists) credit that sink."""
    # A helper return is checked with the same rules as its caller.
    from .controls import _neutralized_statement

    project_index, lens_ = context.index, context.lens
    language, lines = project_index.files[c]
    model = _GA_SINK.get(lens_.id, {}).get(language)
    if model is None:
        return False
    reversed_value = _ga_reversed(language, lines, project_index.code(c), j, a, b, model.replace("@", value))
    if reversed_value is not None:
        new, j = reversed_value
    else:
        new = list(lines)
        new[j] = lines[j][:a] + model.replace("@", value) + lines[j][b:]
    text = "\n".join(new)
    project_index.spend(len(text) // 8 + 1 + len(new))
    logical = [_logic(new, k) for k in range(len(new))]
    sinks = _sink_patterns(lens_, language, text)
    if not any(p.search(new[j]) or p.search(logical[j][0]) for p in sinks):
        return False
    synthetic = _GaContext(language, new, logical, text, lens_, project_index, _without_blocks(language, new), c)
    neutral = dict(lens_.neutralizers).get(language, ())
    return _neutralized_statement(neutral, sinks, synthetic, j) or _location_target(synthetic, j)


def _ga_binding(context: _Context, x: str, j: int):
    """How `x` (used at line j) is bound from a helper call: (line, qualifier, name, await, exclusion kind, error
    name) with kind 'propagado' (Rust `?`, `.ok_or(..)?`, Java `.orElseThrow(..)`), 'braco' (`Some(x) =>` arm or
    `if let Some(x) =` block) or 'simples' (a top-level assignment dominating j); None otherwise."""
    code = context.code
    start_index, _, own = _scope(context, j)
    if not own:
        return None
    if context.language == "rust":
        arm = _ga_arm(context, x, start_index, j)
        if arm is not None:
            return arm
    k = _last_assignment(context, x, start_index, j)
    if k is None or not _at_top(context, k, j):
        return None
    text = code[k]
    m = _GA_ASSIGN.match(text)
    if not m or m.group("x") != x:
        return None
    end = m.start("f") + _call_end(text[m.start("f"):])
    if end > len(text) or text[end - 1:end] != ")":
        return None
    for kind, rest in _GA_REST.items():
        if rest.match(text[end:]):
            return k, m.group("q"), m.group("f"), bool(m.group("aw")), kind, m.group("e")
    return None


def _ga_arm(context: _Context, x: str, start_index: int, j: int):
    """Rust: line j lies in the `Some(x) =>`/`Ok(x) =>` arm of `match h(..) {` or the block of `if let Some(x) =
    h(..) {`, with `x` not rebound in between."""
    code, v = context.code, re.escape(x)
    indent_j = _indent(code[j])
    for a in range(j, start_index, -1):
        line = code[a]
        if not line.strip():
            continue
        if a < j and _indent(line) >= indent_j:
            continue
        arm = re.match(r"\s*(?:Some|Ok)\(\s*" + v + r"\s*\)\s*=>", line)
        head = re.match(r"\s*(?:\}\s*else\s+)?if\s+let\s+(?:Some|Ok)\(\s*" + v + r"\s*\)\s*=\s*" + _GA_CALL, line)
        if head and a < j:
            end = head.start("f") + _call_end(line[head.start("f"):])
            if not re.match(r"\s*\{\s*$", line[end:]) or any(_reassigns(code[t], x) for t in range(a + 1, j)):
                return None
            return a, head.group("q"), head.group("f"), bool(head.group("aw")), "braco", None
        if arm:
            if any(_reassigns(code[t], x) for t in range(a + 1, j)) or (a < j and not arm.group(0).rstrip().endswith(
                    "=>")):
                return None
            for h in range(a - 1, start_index, -1):
                if not code[h].strip():
                    continue
                if _indent(code[h]) >= _indent(line):
                    continue
                header_match = re.match(r"\s*(?:let\s+[A-Za-z_]\w*\s*=\s*)?(?:return\s+)?match\s+" + _GA_CALL, code[h])
                if not header_match:
                    return None
                end = header_match.start("f") + _call_end(code[h][header_match.start("f"):])
                if not re.match(r"\s*\{\s*$", code[h][end:]):
                    return None
                return h, header_match.group("q"), header_match.group("f"), bool(header_match.group("aw")), "braco", None
            return None
        if a < j:
            return None
    return None


def _ga_excluded(context: _Context, x: str, error: str | None, k: int, j: int, null: bool, failure_go: bool) -> bool:
    """The call site leaves the helper's null / Go error results out before line j."""
    if failure_go:
        if not error or error == "_":
            return False
        e = re.escape(error)
        checks = re.compile(r"^\s*if\s+" + e + r"\s*!=\s*nil\s*\{")
        if not any(checks.match(context.code[t]) and _at_top(context, t, j) and _output(context, t)
                   and not any(_reassigns(context.code[u], error) for u in range(k + 1, t)) for t in range(k + 1, j)):
            return False
    if null:
        v = re.escape(x)
        empty = re.compile(r"^\s*if\s+\(?\s*" + v + r"\s*===?\s*\"\"\s*\)?\s*\{")
        return _sentinel_excluded(context, x, k, j) or any(
            empty.match(context.code[t]) and _at_top(context, t, j) and _output(context, t) for t in range(k + 1, j))
    return True


def _ga_helper(context: _Context, x: str, j: int) -> bool:
    """G-A: `x` at line j is the checked result of an analysed helper (see the block comment)."""
    if context.index is None or context.lens is None or context.lens.id not in _GA_SINK \
            or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    memo = ("ga_ajudante", x, j)
    if memo in context._searches:
        return context._searches[memo]
    context._searches[memo] = False
    if _scope(context, j)[0] == j:  # the sink line opens a callback: judge the call in the enclosing function
        opened = _ga_without_closure(context, j)
        context._searches[memo] = opened is not None and _ga_helper(opened, x, j)
        return context._searches[memo]
    if _gb_value(context, x, j):
        context._searches[memo] = True
        return True
    binding = _ga_binding(context, x, j)
    result = False
    if binding is not None:
        k, q, name, waits, kind, error = binding
        definition = _ga_definition(context, name, q, k)
        if definition is None and name == "safe_join" and context.lens.id == "caminho":
            result = _ga_safe_join(context, x, binding, j)
        elif definition is not None and not _ga_shadowed(context, name, definition[0], definition[1]):
            c, start_index, end = definition
            asynchronous = _ASYNCHRONOUS.search(context.index.code(c)[start_index])
            ok, null, failure_go = _ga_verdict(context, c, start_index, end)
            result = ok and (waits or not asynchronous) and (
                kind in ("propagado", "braco") or _ga_excluded(context, x, error, k, j, null, failure_go))
    context._searches[memo] = result
    return result


# Possessive quantifiers: a long run of spaces has one split only, so an aligned line does not take seconds.
_GA_CLOSURE = re.compile(r"(?:,\s*)?(?:async\s+)?(?:\([^()\n]*\)|[A-Za-z_$][\w$]*+)\s*(?::\s*[\w<>\[\]|]+\s*)?=>\s*\{\s*$"
                       r"|(?:,\s*)?(?:function\s*+\w*+|func)\s*\([^()\n]*\)[^{\n]*\{\s*$|(?:,\s*)?(?:move\s+)?\|[^|\n]*\|\s*\{\s*$"
                       r"|(?:,\s*)?\(?[\w, ]*+\)?\s*->\s*\{\s*$")


def _ga_without_closure(context: _Context, j: int):
    """The file seen with the callback opened at the end of line j cut away (its body blanked, the call closed),
    so the call's other arguments are judged in the enclosing function. None when the line has another shape."""
    start_index, end, own = _scope(context, j)
    line = context.code[j]
    if not own or context.language == "python" or end <= j or not line.rstrip().endswith("{"):
        return None
    m = _GA_CLOSURE.search(line)
    if m is None:
        return None
    memo = _ga_memo(context.index)
    key = ("sem_fecho", context.lens.id, context.path, j)
    if key not in memo:
        context.index.spend(len(context.code) // 8 + 1)
        closure = re.sub(r"\S", " ", line[m.start():])
        code = _Code(context.code[:j] + [line[:m.start()] + ");" + closure[2:]]
                         + [" " * len(l) for l in context.code[j + 1:end + 1]] + context.code[end + 1:])
        code.uncertain = getattr(context.code, "uncertain", frozenset())
        memo[key] = _Context(context.language, code, [(l, k) for k, l in enumerate(code)], "\n".join(code),
                                context.lens, context.index, code, context.path)
    return memo[key]


_GA_OUTPUT_NULL = {"python": "return None", "typescript": "return null;", "java": "return null;", "rust": "return None;"}


def _ga_deny(condition: str, python: bool) -> str | None:
    """De Morgan negation of a conjunction of simple checks (None when a part has a top-level disjunction)."""
    stripped = _without_texts(condition)
    if re.search(r"\|\||\bor\b", stripped) or _balance(condition) != 0:
        return None
    parts, marker = [], 0
    separator = re.compile(r"\s+and\s+" if python else r"\s*&&\s*")
    for m in separator.finditer(stripped):
        before = stripped[:m.start()]
        if before.count("(") - before.count(")") == 0 and before.count("[") - before.count("]") == 0:
            parts.append(condition[marker:m.start()].strip())
            marker = m.end()
    parts.append(condition[marker:].strip())
    denied = []
    for part in parts:
        if re.search(r"(?<![=!<>])==(?!=)", _without_texts(part)) and part.count("==") == 1 and "!=" not in part:
            denied.append(part.replace("==", "!=", 1))
        elif python:
            denied.append(part[4:] if part.startswith("not ") else "not " + part)
        else:
            denied.append(part[1:] if part.startswith("!") and not part.startswith("!=") else "!" + part)
    return (" or " if python else " || ").join(denied)


def _ga_reversed(language: str, lines: list[str], code: list[str], r: int, a: int, b: int, sink: str):
    """The positive form `if C { return v } else { return null }` (or `if C: return v` then a null exit) rewritten
    as the equivalent early exit `if not C { return null }` followed by the sink of v; None for any other shape."""
    if language not in _GA_OUTPUT_NULL or r < 1 or code[r][:a].strip() not in ("",) or code[r][b:].strip():
        return None
    python = language == "python"
    h = r - 1
    header_match = re.match(r"(?P<i>\s*)if\s*(?:\((?P<c>.*)\)|(?P<d>[^{:]*?))\s*(?P<f>\{|:)\s*$", code[h])
    if not header_match or _indent(code[h]) >= _indent(code[r]) or (header_match.group("f") == ":") != python:
        return None
    condition = _ga_deny((header_match.group("c") or header_match.group("d") or "").strip(), python)
    if not condition:
        return None
    indent, new = header_match.group("i"), list(lines)

    def null(k: int) -> bool:
        text = _without_texts(code[k]).strip().rstrip(";").strip()
        text = text[len("return"):].strip() if text.startswith("return") else text
        return bool(re.match(r"(?:raise|throw)\b", text)) or bool(_GA_NULL.fullmatch(text))
    rest = [k for k in range(r + 1, min(len(code), r + 5)) if code[k].strip()]
    if python:
        if not rest or _indent(code[rest[0]]) != len(indent) or not null(rest[0]):
            return None
        new[h] = indent + "if " + condition + ":"
        new[r] = lines[r][:a] + _GA_OUTPUT_NULL[language]
        new[rest[0]] = indent + sink
        return new, rest[0]
    if len(rest) >= 3 and re.fullmatch(r"\s*\}\s*else\s*\{\s*", code[rest[0]]) and null(rest[1]) \
            and re.fullmatch(r"\s*\}\s*", code[rest[2]]):
        end, sink_index = rest[2], rest[1]
    elif len(rest) >= 2 and re.fullmatch(r"\s*\}\s*", code[rest[0]]) and null(rest[1]) \
            and _indent(code[rest[1]]) == len(indent):
        end, sink_index = None, rest[1]
    else:
        return None
    new[h] = indent + "if " + ("(" + condition + ")" if language in ("java", "typescript") else condition) + " {"
    new[r] = lines[r][:a] + _GA_OUTPUT_NULL[language]
    new[rest[0]] = indent + "}"
    new[sink_index] = indent + sink
    if end is not None:
        new[end] = ""
    return new, sink_index


def _ga_root(context: _Context, expr: str, i: int, depth: int = 0) -> bool:
    """G-C: a directory expression that carries no request data: literals, path joins of names the engine already
    proves constant/config (`_protected`), or a call of an argument-less analysed helper every return of which is
    such an expression."""
    # Root expressions recurse into the value analysis of the caller.
    from .value_flow import _protected

    expr = expr.strip()
    if not expr:
        return False
    call = re.fullmatch(r"(?P<q>(?:(?:self|this)\.)?)(?P<f>[A-Za-z_]\w*)\(\s*\)", expr)
    if call:
        if depth >= 2:
            return False
        definition = _ga_definition(context, call.group("f"), call.group("q"), i)
        if definition is None or _ga_shadowed(context, call.group("f"), definition[0], definition[1]):
            return False
        c, start_index, end = definition
        outputs = _ga_outputs(context.index.files[c][0], context.index.code(c), start_index, end)
        file = _ga_file(context, c)
        return bool(outputs) and all(s[1] == "valor" and _ga_root(file, s[4], s[0], depth + 1)
                                    for s in outputs)
    text = re.sub(r"(?<![\w.])(?:os\.path\.join|filepath\.Join|path\.join|path\.resolve|str|Path)\(", "(", expr)
    if context.lens.id in _LENSES_P4:
        text = _without_config(text, context, i)
    names = _data_names(text)
    return names is not None and all(_protected(context, n, i) for n in names)


def _ga_api_safe(context: _Context, sinks, i: int) -> bool:
    """G-C: the sink statement is a Go call that confines its name argument to its directory argument
    (`os.OpenInRoot`, `http.Dir(root)`), the directory carries no request data and nothing else in the statement is
    a sink. (Flask `send_from_directory` already has a line-scope neutralizer in lenses.json.)"""
    pattern = _GA_ROOT_API.get(context.language)
    if pattern is None or context.lens is None or context.lens.id != "caminho" or context.index is None:
        return False
    text = context.logical[i][0]
    m = pattern.search(text)
    if m is None or _truncated_statement(context.lines, i):
        return False
    end = m.start() + _call_end(text[m.start():])
    args = _arguments(text[m.start():end])
    rest = text[:m.start()] + " x " + text[end:]
    if not args or any(p.search(rest) for p in sinks):
        return False
    return _ga_root(context, args[0], i)


def _ga_safe_join(context: _Context, x: str, binding, j: int) -> bool:
    """G-C: `x = safe_join(base, ..)` imported from werkzeug/flask (None on escape: the None must be excluded) or
    from Django's `django.utils._os` (raises), with a base that carries no request data."""
    k, q, name, _, kind, _ = binding
    module = _imported_module("python", context.code, "safe_join", False) if not q else None
    if context.language != "python" or q or kind != "simples" or module is None:
        return False
    if context.index.defs("python", "safe_join") or _ga_shadowed(context, "safe_join", context.path, -1):
        return False
    line = context.code[k]
    start = re.search(r"(?<![\w.])safe_join\(", line).start()
    args = _arguments(line[start:])
    if len(args) < 2 or not _ga_root(context, args[0], k):
        return False
    if module == "django.utils._os":
        return True
    return module in ("werkzeug.security", "werkzeug.utils", "flask") and _ga_excluded(context, x, None, k, j, True,
                                                                                        False)


def _gb_credit(context: _Context, sinks, i: int) -> bool:
    if context.lens is None or context.index is None:
        return False
    if _gb_duplicate(context, sinks, i):
        return True
    text = context.logical[i][0]
    if _truncated_statement(context.lines, i):
        return False
    new = _gb_without_inline(context, text, i)
    if context.lens.id == "caminho" and _gb_only_component(context, i):
        return True
    if context.lens.id == "caminho":
        new = _gb_without_joins(context, new, i)
        if _gb_rel_in_next(context, i) is not None:
            return True
    if new == text:
        return False
    if not any(p.search(new) for p in sinks):
        return True
    _, args = _candidates(new, None)
    return not args and not _identifiers(new, None, True)


def _gb_duplicate(context: _Context, sinks, i: int) -> bool:
    """Line i matches no sink itself; its joined statement does only through later lines that match on their own
    (each a signal judged by itself). With those lines blanked, neither the joined text nor its normalized form
    matches any sink."""
    lines = context.lines
    logic, end = context.logical[i]
    if end <= i or any(p.search(lines[i]) for p in sinks) or not _GA_CLOSURE.search(context.code[i]):
        return False  # only a line that opens a callback body: the later lines are whole statements of their own
    parts = [lines[i]]
    for k in range(i + 1, end + 1):
        parts.append(" " * len(lines[k].strip()) if any(p.search(lines[k]) for p in sinks) else lines[k].strip())
    reduced = " ".join(parts)
    normal = _SPACE_SCORE.sub(r"\1", _QUALIFIED_JAVA.sub("", reduced))
    return not any(p.search(reduced) or p.search(normal) for p in sinks)


def _gb_without_inline(context: _Context, text: str, i: int) -> str:
    """D-057: an inline call `h(..)` of an analysed helper whose every result is credited (G-A verdict) and never
    null/error is replaced by a literal."""
    if context.lens.id not in _GA_SINK:
        return text
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<q>(?:(?:self|this)\.)?)(?P<f>[a-z_]\w*)\(", text))):
        if m.group("f") in _RESERVED or m.start() == 0 and context.language != "go":
            continue
        definition = _ga_definition(context, m.group("f"), m.group("q"), i)
        if definition is None or _ga_shadowed(context, m.group("f"), definition[0], definition[1]):
            continue
        if _ASYNCHRONOUS.search(context.index.code(definition[0])[definition[1]]):
            continue
        ok, null, failure = _ga_verdict(context, *definition)
        if ok and not null and not failure:
            end = m.start() + _call_end(text[m.start():])
            text = text[:m.start()] + '"x"' + text[end:]
    return text
