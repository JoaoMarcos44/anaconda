"""Compute function summaries and apply catalog control templates."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

from .catalog import Lens, VARIABLE_MARKER
from .containment import _RELATIVE
from .guards import _allowlist, _guard_helper, _lens_guard
from .patterns import (
    _BELONGS, _CONJUNCTION, _DENIES_OR, _IF_SIMPLE, _LIST, _NOT_EMPTY, _SIMPLE, _compile, _fill, _formats_of,
)
from .queries import _sql_compound
from .scopes import (
    _ASSIGNS_IN, _Context, _at_loop_top, _at_top, _body_in_line, _disjoint_parts, _guard_in_line,
    _last_assignment, _output, _reassigns, _returns, _scope, _top,
)
from .syntax import _ASSIGNMENT, _indent, _without_texts


@lru_cache(maxsize=1024)
def _alternatives(model: str) -> tuple[str, ...]:
    """Top-level `|` alternatives of a control template."""
    parts, level, class_name, k, start = [], 0, False, 0, 0
    while k < len(model):
        c = model[k]
        if c == "\\":
            k += 2
            continue
        if class_name:
            class_name = c != "]"
        elif c == "[":
            class_name = True
        elif c == "(":
            level += 1
        elif c == ")":
            level -= 1
        elif c == "|" and level == 0:
            parts.append(model[start:k])
            start = k + 1
        k += 1
    return tuple(parts + [model[start:]])


# A control alternative that checks the value (membership, comparison, prefix, host, ok-flag) is a GUARD: it only
# counts as the condition of a top-level `if` of the sink's function that negates it and always exits. Anything
# else that names the value is a TRANSFORM/binding: the nearest matching statement must be a top-level statement
# before the sink with no later rebinding of the value. `assert` checks never count.
_WORDS_GUARD = ("contains", "includes", "==", "!=", "startsWith", "starts_with", "startswith", "HasPrefix",
                    "IsLocal", "IsAbs", "isAbsolute", "is_safe_url", "url_has_allowed", "matches!", "!ok", "Contains",
                    "is_relative_to", "in\\b", "in\\s", "\\[\\s*@v@", "if\\s", "if\\b")


def _is_guard(model: str) -> bool:
    return any(w in model for w in _WORDS_GUARD)


_RECEIVER_LIST = re.compile(r"(?P<r>[\w$.]+?)\s*(?:\.\s*(?:includes|has|contains|containsKey|Contains)\(|\[)"
                             r"|slices\.Contains\(\s*(?P<s>[\w.]+)|\bin\s+(?P<p>[\w.]+)")


def _control_ok(context: _Context, model: str, value: str, scope: str, i: int) -> bool:
    # segredos controls describe the secret's name (read from env / secret store), not a data-flow check
    if VARIABLE_MARKER not in model or (context.lens is not None and context.lens.id == "segredos"):
        return context.search(model, value, scope, i)
    return any(_alternative_ok(context, a, value, scope, i) for a in _alternatives(model))


def _alternative_ok(context: _Context, model: str, value: str, scope: str, i: int) -> bool:
    if VARIABLE_MARKER not in model:
        return context.search(model, value, scope, i)
    if "assert" in model:
        return False
    pattern = _compile(_fill(model, context.index, context.path), value)
    if _is_guard(model):
        return _json_guard(context, pattern, value, i)
    if scope == "linha":
        return pattern.search(context.logical[i][0]) is not None
    return _bound(context, pattern, value, scope, i)


def _json_guard(context: _Context, pattern: re.Pattern, value: str, i: int) -> bool:
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    code = context.code
    if _reassigns(code[i], value):  # the sink statement creates the value: the very next statement guards it
        j = next((x for x in range(context.logical[i][1] + 1, len(code)) if code[x].strip()), None)
        return j is not None and _indent(code[j]) == _indent(code[i]) and _at_top(context, i, j) \
            and _scope(context, j)[:2] == _scope(context, i)[:2] and _guard_line(context, pattern, value, j)
    last_assignment = _last_assignment(context, value, start_index, i)
    for k in range(i - 1, start_index, -1):
        if last_assignment is not None and k <= last_assignment:
            return False
        if _IF_SIMPLE.match(code[k]) and (_at_top(context, k, i) or _at_loop_top(context, k, i)) \
                and _guard_line(context, pattern, value, k):
            return True
    return False


def _guard_line(context: _Context, pattern: re.Pattern, value: str, k: int) -> bool:
    """Line k is `if <negated check matching padrao>` (no conjunction) whose block always exits, and every
    collection it looks values up in is an immutable literal allowlist."""
    line = context.code[k]
    if not _IF_SIMPLE.match(line):
        return False
    stripped = _without_texts(line)
    body = _body_in_line(stripped, context.language == "python")
    if body is None:
        return False
    condition, condition_without = context.lines[k][:len(stripped) - len(body)], stripped[:len(stripped) - len(body)]
    if not _output(context, k):
        return False
    if not _CONJUNCTION.search(condition_without) and re.search(r"\bnot\b|!", condition_without):
        return bool(pattern.search(condition)) and _constant_receivers(context, condition, value)
    # M1d: extra top-level disjuncts never weaken an exit guard (none of them may assign anything)
    parts = _disjoint_parts(context, k)
    return any(not _CONJUNCTION.search(_without_texts(x)) and re.search(r"\bnot\b|!", _without_texts(x))
               and pattern.search(x) and _constant_receivers(context, x, value) for x in parts)


def _constant_receivers(context: _Context, text: str, value: str) -> bool:
    """Every collection the check looks the value up in is an immutable literal allowlist of the file."""
    lists = re.compile(_fill(_LIST, context.index, context.path))
    for m in _RECEIVER_LIST.finditer(text):
        name = m.group("r") or m.group("s") or m.group("p")
        if name and not name.startswith(value) and not lists.fullmatch(name):
            return False
    return True


def _bound(context: _Context, pattern: re.Pattern, value: str, scope: str, i: int) -> bool:
    start_index, end, own = _scope(context, i)
    code = context.code
    if own and _reassigns(code[i], value):
        # the sink statement creates the value (e.g. a parser factory): its configuration must follow at once, at the
        # same level, before any other use of the value
        usage = re.compile(r"(?<![\w$.])" + re.escape(value) + r"\b")
        for k in range(context.logical[i][1] + 1, end + 1):
            if not usage.search(code[k]):
                continue
            if not re.match(r"\s*" + re.escape(value) + r"\s*\.\s*set\w*\(", code[k]) \
                    or _indent(code[k]) != _indent(code[i]) or not _at_top(context, i, k):
                return False
            if pattern.search(context.logical[k][0]):
                return True
        return False
    if own:
        for k in range(i - 1, start_index - 1, -1):
            if pattern.search(context.logical[k][0]) and _without_comments_ok(code, k):
                return (k == start_index or _at_top(context, k, i)) and not any(
                    _reassigns(code[j], value) for j in range(k + 1, i))
        # a name derived after the sink (not used by the sink itself): its only binding in the function must match
        usage = re.compile(r"(?<![\w$.])" + re.escape(value) + r"\b")
        bindings = [k for k in range(start_index, end + 1) if _reassigns(code[k], value)]
        if not usage.search(context.logical[i][0]) and len(bindings) == 1 and bindings[0] > i \
                and pattern.search(context.logical[bindings[0]][0]):
            return True
    if scope != "arquivo":
        return False
    outside = [k for k in range(len(code)) if context._key("funcao", k)[0] != "funcao"
            and pattern.search(context.logical[k][0]) and _without_comments_ok(code, k)]
    return len(outside) == 1 and not any(_reassigns(code[j], value) for j in range(len(code)) if j != outside[0])


def _without_comments_ok(code: list[str], k: int) -> bool:
    """The statement is code (not blanked away as comment or multi-line literal)."""
    return bool(code[k].strip())


class _Summary(NamedTuple):
    """Helper summary: parameter positions checked by a guard that raises/panics (`exc`), that makes the helper
    return an error (`err`), positions for which every return is the positive check (`pred`), and whether every
    returned value is a literal or a checked value (`returns_value`)."""
    exc: frozenset
    err: frozenset
    pred: frozenset
    returns_value: bool
    sentinel: bool = False  # some return is only a null/false sentinel: callers must exclude it before the sink
    first: bool = False  # M4a: every return is a same-length tuple whose first element is checked (no sentinel)


_SUMMARY_EMPTY = _Summary(frozenset(), frozenset(), frozenset(), False)


def _summarize(lens_: Lens, language: str, params: list[str], body: list[str], index, path: str = "") \
        -> _Summary:
    """Summary of one helper body (already blanked). Fail closed: any unparsed `return` clears pred/retorna."""
    context = _Context(language, body, [(l, j) for j, l in enumerate(body)], "\n".join(body), lens_, index,
                         code=body, path=path)
    exc, err = set(), set()
    base = next((_indent(l) for l in body[1:] if l.strip() and l.strip() not in ("{", "}")), None)
    for k in range(1, len(body)):
        if re.search(r"\b(?:return|yield)\b", _without_texts(body[k])):
            break
        if base is None or _indent(body[k]) != base:
            continue
        for position, name in enumerate(params):
            if any(_reassigns(body[j], name) for j in range(1, k)):
                continue
            kind = _guard_in_line(context, name, k) or _guard_helper(context, name, k)
            if kind == "excecao":
                exc.add(position)
            if kind in ("excecao", "erro"):
                err.add(position)
    returns = _returns(language, body)
    if not returns:
        return _Summary(frozenset(exc), frozenset(err), frozenset(), False)
    positives = [((g.replace(r"\s+(?:not\s+)?in", r"\s+in"),), None)
                 for g in _BELONGS + (_formats_of(lens_.id))]
    fakes = [r for r in returns if r[1].strip().rstrip(";").strip() in ("False", "false")]
    def positive(expression: str, name: str, j: int) -> bool:
        """The expression is the positive check itself, or a conjunction with it as one conjunct (K3): no
        negation/disjunction outside the recognized check. Lens GUARD alternatives count on the name or on a value
        derived from it by a single parse (K2), with constant receivers."""
        rest, found = _NOT_EMPTY.sub(" ", expression), False
        for (g,), _ in positives:
            pattern = _compile(_fill(g, index, path), name)
            if pattern.search(rest):
                rest, found = pattern.sub(" ", rest), True
        for x in [name] + _derived(context, name, j):
            for pattern in _guards_json(context, x):
                if pattern.search(rest) and _constant_receivers(context, rest, x):
                    rest, found = pattern.sub(" ", rest), True
        return found and not _DENIES_OR.search(_without_texts(rest))
    pred = frozenset(
        position for position, name in enumerate(params)
        if len(fakes) < len(returns) and all(r in fakes or positive(r[1], name, r[0]) for r in returns))

    def simple(j: int, expression: str) -> bool:
        for part in _top(expression.strip().rstrip(";").replace(",", ";")):
            if not _part_returned_ok(context, j, part, positives):
                return False
        return True
    returns_value = all(simple(j, expression) for j, expression, _ in returns)
    sentinel = any(all(_SENTINEL.fullmatch(part.strip()) for part in _top(e.strip().rstrip(";").replace(",", ";")))
                    or re.search(r"(?::\s*(?:null|undefined|nil)|\belse\s+None)\s*;?\s*$", e)
                    for _, e, _ in returns)
    tuples = [(j, _top(e.strip().rstrip(";").replace(",", ";"))) for j, e, _ in returns]
    first = (not returns_value and all(len(x) >= 2 and len(x) == len(tuples[0][1]) for _, x in tuples)
                and all(not _SENTINEL.fullmatch(x[0].strip()) and _part_returned_ok(context, j, x[0], positives)
                        for j, x in tuples))
    return _Summary(frozenset(exc), frozenset(err), pred, returns_value, returns_value and sentinel, first)


_SENTINEL = re.compile(r"None|null|nil|undefined|false|False|Optional\.empty\(\)|\(\s*\)")
_WRAPPER = re.compile(r"(?:Ok|Some|Optional\.of|Optional\.ofNullable)\(\s*(?P<x>[^()]*)\)")


def _part_returned_ok(context: _Context, j: int, part: str, positives) -> bool:
    """One returned value: a literal/sentinel, an error (`Err(..)`), or a checked value (possibly wrapped in
    Ok/Some/Optional.of), or `cond ? v : null` / `v if cond else None` where cond is an accepted check of v."""
    part = part.strip()
    wrapper = _WRAPPER.fullmatch(part)
    if wrapper:
        part = wrapper.group("x").strip()
    if _SENTINEL.fullmatch(part) or re.fullmatch(r"Err\(.*\)", part):
        return True
    m = _SIMPLE.fullmatch(part)
    if m:
        name = m.group("i")
        return not name or name in ("true", "True") or _allowlist(context, name, j) \
            or _all_definition_verified(context, name, j) \
            or any(_lens_json_guard(context, x, j) for x in [name] + _derived(context, name, j)) \
            or (context.lens.id == "injecao" and _sql_compound(context, name, j))
    # K11: a SQL fragment the helper composes from literals, placeholders and allowlisted names
    join = (re.fullmatch(r"[rRuU]?(?P<q>[\"'])[^\"'\n]{0,80}(?P=q)\.join\(\s*(?P<n>[A-Za-z_]\w*)\s*\)", part)
              or re.fullmatch(r"strings\.Join\(\s*(?P<n>[A-Za-z_]\w*)\s*,\s*\"[^\"\n]{0,80}\"\s*\)", part))
    if join and context.lens.id == "injecao":
        return _sql_compound(context, join.group("n"), j)
    t = (re.fullmatch(r"(?P<c>[^?:\n]+?)\?\s*(?P<a>[A-Za-z_]\w*)\s*:\s*(?:null|undefined|nil)", part)
         or re.fullmatch(r"(?P<a>[A-Za-z_]\w*)\s+if\s+(?P<c>.+?)\s+else\s+None", part))
    if not t:
        return False
    condition, name = t.group("c").strip(), t.group("a")
    if _DENIES_OR.search(_without_texts(condition)) or _ASSIGNS_IN.search(_without_texts(condition)):
        return False
    if not _constant_receivers(context, condition, name):
        return False
    for x in [name] + _derived(context, name, j):
        for (g,), _ in positives:
            if _compile(_fill(g, context.index, context.path), x).search(condition):
                return True
        if any(p.search(condition) for p in _guards_json(context, x)):
            return True
    return False


_PARSE = r"(?:(?:urllib\.parse\.)?url(?:parse|split)|new\s+URL|url\.Parse|Url::parse|URI\.create|new\s+URI)"


def _derived(context: _Context, name: str, j: int) -> list[str]:
    """Names bound exactly once before line j to a single parse of `name`, with `name` itself never rebound."""
    code = context.code
    if any(_reassigns(code[k], name) for k in range(1, j)):
        return []
    findings = []
    for k in range(1, j):
        m = re.match(r"\s*(?:(?:let|const|var|final)\s+)?(?:[A-Z]\w*\s+)?(?P<d>[a-z_]\w*)\s*(?:,\s*\w+\s*)?:?=\s*"
                     + _PARSE + r"\(\s*" + re.escape(name) + r"\s*\)\s*(?:\?|\.unwrap\(\))?\s*;?\s*$", code[k])
        if m and sum(1 for x in range(len(code)) if _reassigns(code[x], m.group("d"))) == 1:
            findings.append(m.group("d"))
    return findings


def _guards_json(context: _Context, value: str) -> list[re.Pattern]:
    """The lens's own JSON GUARD alternatives for this language, bound to `value`."""
    if context.lens is None:
        return []
    patterns = []
    for n in dict(context.lens.neutralizers).get(context.language, ()):
        for c in n.controls:
            if VARIABLE_MARKER not in c or context.lens.id == "segredos":
                continue
            patterns += [_compile(_fill(a, context.index, context.path), value)
                        for a in _alternatives(c) if VARIABLE_MARKER in a and "assert" not in a and _is_guard(a)]
    return patterns


def _lens_json_guard(context: _Context, value: str, j: int) -> bool:
    """`value` is guarded before line j by a top-level `if` built from one of the lens's JSON GUARD alternatives."""
    return any(_json_guard(context, p, value, j) for p in _guards_json(context, value))


_CALL_UNKNOWN = re.compile(
    r"(?<![\w$.])(?:[a-z_][\w.]*\.)?(?!(?:format|str|int|len|sprintf|Sprintf|concat|join|Join|append|push|"
    r"push_str|WriteString|add|extend|list|tuple|set|sorted)\b)[a-z_]\w*\s*\(")

# Bounded nesting of parentheses (4 levels) without `;`: alternatives are disjoint, so no catastrophic backtracking.
_NESTED = r"[^;()]*"
for _ in range(3):
    _NESTED = r"(?:[^;()]|\(" + _NESTED + r"\))*"
_CONSTRUCTION = {
    ("caminho", "java"): re.compile(r"(?:new\s+File\(|Paths\.get\(|Path\.of\(|[\w.]+\.resolve\()[^;()]*\)"
                                    r"(?:\.toAbsolutePath\(\))?(?:\.normalize\(\))?\s*;\s*"),
    ("caminho", "typescript"): re.compile(r"(?:await\s+)?path\.(?:resolve|join|normalize)\([^;()]*\)\s*;?\s*"),
    ("desserializacao", "java"): re.compile(r"new\s+ObjectInputStream\(" + _NESTED + r"\)\s*;\s*"),
    ("caminho", "python"): re.compile(r"(?:(?:os\.path\.)?(?:realpath|abspath|normpath)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
                                      r"|\((?:[^()]|\([^()]*\))*\)\.resolve\(\))\s*"),
    ("caminho", "go"): re.compile(r"filepath\.(?:Join|Clean|Abs)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*"),
    ("caminho", "rust"): re.compile(
        r"(?:(?:[\w.&]+|(?:Path|PathBuf)::(?:new|from)\(\s*&?[\w.]+\s*\))\.join\([^()]*\)\.canonicalize\(\)"
        r"|fs::canonicalize\(\s*(?:[\w.&]+|(?:Path|PathBuf)::(?:new|from)\(\s*&?[\w.]+\s*\))\.join\([^()]*\)\s*\))"
        r"\s*(?:\.ok\(\)|\.map_err\([^;]*\))?\s*\?\s*;\s*"),
}


def _verified_in_next(context: _Context, i: int) -> bool:
    """`T = <pure construction>` whose very next statement is the lens guard on T: T is checked before any use, so
    the construction itself is not reachable with unchecked data."""
    if _CONSTRUCTION.get((context.lens.id, context.language)) is None:
        return False
    code = context.code
    for _ in range(20):  # the sink may sit on a continuation line of the declaration
        if i == 0 or (context.logical[i - 1][1] < i and not code[i - 1].rstrip().endswith("=")):
            break
        i -= 1
    return _construction_verified(context, i) is not None


_NESTED_OIS = re.compile(r"\bnew\s+ObjectInputStream\(")
_TRY_RESOURCE = re.compile(r"\s*try\s*\(\s*(?:final\s+)?[\w.<>\[\]]{1,80}\s+(?P<t>\w+)\s*=\s*")


def _construction_verified(context: _Context, i: int) -> str | None:
    """K6: line i starts `T = <pure construction>` (or a single-resource try-with-resources header) and the very
    next statement, in the same block at any depth (the first body statement for `try (..) {`), is the lens guard on
    T. Returns T."""
    construction = _CONSTRUCTION.get((context.lens.id, context.language))
    code = context.code
    if construction is None:
        return None
    declaration = "\n".join(context.lines[i:min(len(code), max(context.logical[i][1], i + 5)) + 1])
    declaration = declaration[:declaration.find(";") if ";" in declaration else len(declaration)]
    if context.lens.id == "desserializacao" and (len(_NESTED_OIS.findall(declaration)) > 1 or re.search(
            r"\.(?:readObject|readUnshared)\(", declaration)):
        return None  # an unfiltered deserialization nested in the constructor argument
    resource = _TRY_RESOURCE.match(code[i])
    if resource:
        end = next((x for x in range(i, min(i + 6, len(code))) if _without_texts(code[x]).rstrip().endswith("{")), None)
        if end is None:
            return None
        text = _without_comment_final("\n".join(code[i:end + 1]))[resource.end():].rstrip()
        if not text.endswith("{") or not construction.fullmatch(re.sub(r"\)\s*\{$", "", text).strip() + ";"):
            return None
        t = resource.group("t")
        j = next((x for x in range(end + 1, min(end + 40, len(code))) if code[x].strip()), None)
        if j is None or _indent(code[j]) <= _indent(code[i]) or not _lens_guard(context, t, j, i):
            return None
        return t
    m = _ASSIGNMENT.match(code[i])
    if not m or re.match(r"\s*(?:try|for|using|if|while)\b", code[i]):
        return None
    end = context.logical[i][1]
    for _ in range(20):  # a declaration left open (`T x =`) continues on the next logical line
        if end + 1 >= len(code) or not code[end].rstrip().endswith("=") or code[end].rstrip().endswith(
                ("==", "!=", "<=", ">=")):
            break
        end = context.logical[end + 1][1]
    text = "\n".join(context.lines[i:end + 1])
    if not construction.fullmatch(_without_comment_final(text[m.end():]).strip()):
        return None
    t = m.group("t")
    for _ in range(2):  # the guard, or `r = relative(B, t)` and then the guard on r
        j = next((x for x in range(end + 1, min(end + 40, len(code))) if code[x].strip()), None)
        if j is None or _indent(code[j]) != _indent(code[i]) or code[j].lstrip().startswith("}"):
            return None
        # consecutive statements at the same indentation of the same function: the same block, at any depth
        if _scope(context, j)[:2] != _scope(context, i)[:2]:
            return None
        if _lens_guard(context, t, j, i):
            return t
        binding = _RELATIVE.get(context.language, (None, None))[1]
        if binding is None or not re.match(binding.replace("@r@", r"[\w$]+").replace("@v@", re.escape(t)),
                                           context.logical[j][0]):
            return None
        end = context.logical[j][1]
    return None


def _all_definition_verified(context: _Context, value: str, i: int) -> bool:
    """K6: every write of `value` in its function is a construction immediately followed by the lens guard, and
    `value` is not used (nor a parameter) before its first definition: every value it can hold was checked."""
    if _CONSTRUCTION.get((context.lens.id, context.language)) is None:
        return False
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    code = context.code
    definitions = [k for k in range(start_index + 1, end + 1) if _reassigns(code[k], value)]
    if not definitions or min(definitions) >= i:
        return False
    ref = re.compile(r"(?<![\w.$])" + re.escape(value) + r"(?![\w$])")
    if any(ref.search(_without_texts(code[k])) for k in range(start_index, min(definitions))):
        return False
    return all(_construction_verified(context, k) == value for k in definitions)


def _without_comment_final(text: str) -> str:
    return re.sub(r"\s*//[^\n]*$", "", text)
