"""URL parsing and redirect validator summaries."""
from __future__ import annotations

import re

from .constants import _constant_literal, _parameter_identifiers, _shadowed_until, _value_literal
from .integrity_checks import _binding_unique
from .patterns import _IF_SIMPLE
from .scopes import (
    _ASSIGNS_IN, _Context, _at_top, _condition, _disjoint, _file_context, _if_end, _output, _output_type,
    _reassigns, _returns, _scope, _top,
)
from .syntax import (
    _arguments, _call_end, _end_grouping, _end_keys, _end_of_statement, _indent, _parameters, _statement,
    _without_texts,
)

# P9: redirect validators. `_redirect_validated(contexto, alvo, i)` is the public proof any redirect sink can call.

_BS = r"(?:\"\\\\\"|'\\\\')"  # a one-backslash literal: "\\" or '\\'
_P9_CHECKS = {  # positive predicates (after `!=`/`!==` -> `==` and a leading `!`/`not` are peeled into a flag)
    "S": (r"@v@\s*\.\s*(?:startsWith|startswith|starts_with)\(\s*(?:\"/\"|'/')\s*\)", r"strings\.HasPrefix\(\s*@v@\s*,\s*\"/\"\s*\)",
          r"@v@\.charAt\(\s*0\s*\)\s*==\s*'/'", r"@v@\[\s*0\s*\]\s*===?\s*(?:\"/\"|'/')",
          r"@v@\.chars\(\)\.next\(\)\s*==\s*Some\('/'\)"),
    "DS": (r"@v@\s*\.\s*(?:startsWith|startswith|starts_with)\(\s*(?:\"//\"|'//')\s*\)", r"strings\.HasPrefix\(\s*@v@\s*,\s*\"//\"\s*\)",
           r"@v@\.charAt\(\s*1\s*\)\s*==\s*'/'", r"@v@\[\s*1\s*\]\s*===?\s*(?:\"/\"|'/')", r"@v@\[\s*:\s*2\s*\]\s*==\s*(?:\"//\"|'//')"),
    "BS": (r"@v@\s*\.\s*(?:contains|includes)\(\s*" + _BS + r"\s*\)", r"strings\.Contains(?:Any|Rune)?\(\s*@v@\s*,\s*(?:\"[^\"\n]*\\\\[^\"\n]*\"|'\\\\')\s*\)",
           _BS + r"\s+in\s+@v@", r"@v@\.charAt\(\s*1\s*\)\s*==\s*'\\\\'", r"@v@\[\s*1\s*\]\s*===?\s*" + _BS,
           r"@v@\s*\.\s*(?:startsWith|startswith|starts_with)\(\s*(?:\"/\\\\\"|'/\\\\')\s*\)",
           r"@v@\.indexOf\(\s*" + _BS + r"\s*\)\s*(?:>=\s*0|!==?\s*-1|>\s*-1)"),
    "CC": (r"@v@\.chars\(\)\.anyMatch\(\s*(?P<c>\w+)\s*->\s*(?P=c)\s*<\s*(?:0x20|32|' ')(?:\s*\|\|\s*(?P=c)\s*==\s*(?:0x7f|127))?\s*\)",
           r"@v@\.chars\(\)\.anyMatch\(\s*Character::isISOControl\s*\)",
           r"/\[[^\]\n]*\\(?:x00|u0000)-\\(?:x1[fF]|u001[fF])[^\]\n]*\]/[a-z]*\.test\(\s*@v@\s*\)",
           r"re\.search\(\s*r?[\"']\[[^\]\n]*\\x00-\\x1[fF][^\]\n]*\][\"']\s*,\s*@v@\s*\)",
           r"any\(\s*ord\((?P<p>\w+)\)\s*<\s*(?:32|0x20)\s+for\s+(?P=p)\s+in\s+@v@\s*\)",
           r"strings\.IndexFunc\(\s*@v@\s*,\s*unicode\.IsControl\s*\)\s*(?:>=\s*0|!=\s*-1)",
           r"strings\.ContainsFunc\(\s*@v@\s*,\s*unicode\.IsControl\s*\)",
           r"@v@\.(?:chars|bytes)\(\)\.any\(\s*\|(?P<r>\w+)\|\s*(?P=r)\.is_(?:ascii_)?control\(\)\s*\)"),
}
_P9_PRINTABLE = r"@v@\.isprintable\(\)"  # positive = no control character (acceptance polarity of CC)
_P9_SIZE = r"(?:@v@\.length\(\)|@v@\.length|len\(\s*@v@\s*\)|@v@\.len\(\))\s*(?:>\s*1|>=\s*2)"


def _without_parentheses_external(c: str) -> str:
    c = c.strip()
    while c.startswith("(") and c.endswith(")") and _end_grouping(c) == len(c):
        c = c[1:-1].strip()
    return c


def _datasets(c: str, lang: str) -> list[str]:
    """Top-level `&&` / `and` operands (string literals and parentheses respected)."""
    stripped, parts, level, start, k = _without_texts(c), [], 0, 0, 0
    while k < len(stripped):
        ch = stripped[k]
        level += ch in "([{"
        level -= ch in ")]}"
        if level == 0 and stripped.startswith("&&", k):
            parts.append(c[start:k])
            start = k = k + 2
            continue
        if level == 0 and lang == "python" and re.match(r"\sand\s", stripped[k:k + 5]):
            parts.append(c[start:k])
            start = k = k + 5
            continue
        k += 1
    return [x.strip() for x in parts + [c[start:]] if x.strip()]


def _check_p9(clause: str, value: str) -> tuple[str, bool] | None:
    """(check, negated) of one clause about `value`, or None."""
    c, neg = _without_parentheses_external(clause), False
    while True:
        m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
        if not m:
            break
        c, neg = _without_parentheses_external(m.group("x")), not neg
    v = re.escape(value)
    if re.fullmatch(_P9_PRINTABLE.replace("@v@", v), c):
        return "CC", not neg
    cmp = re.fullmatch(r"(?P<a>.+?)\s*(?P<o>!==?|===?)\s*(?P<b>.+)", c, re.S)
    if cmp and not cmp.group("a").rstrip().endswith(("!", "=", "<", ">")):
        c, neg = cmp.group("a") + " == " + cmp.group("b"), neg != cmp.group("o").startswith("!")
    for name, patterns in _P9_CHECKS.items():
        if any(re.fullmatch(p.replace("@v@", v), c, re.S) for p in patterns):
            return name, neg
    return None


def _coverage(condition: str, value: str, lang: str, rejection: bool) -> set[str]:
    """Checks that a condition establishes for `value`: an exiting condition (rejeicao) through its disjuncts, an
    accepting one through its conjuncts. A `len > 1 &&` guard only qualifies second-character checks."""
    covers, c = set(), _without_parentheses_external(condition)
    if _ASSIGNS_IN.search(_without_texts(c).replace("==", "  ").replace("!=", "  ").replace("<=", "  ").replace(">=", "  ")):
        return covers
    for part in (_disjoint(c, lang) if rejection else _datasets(c, lang)):
        x = _check_p9(part, value)
        if x and x[1] == (x[0] == "S") if rejection else x and x[1] != (x[0] == "S"):
            covers.add(x[0])
            continue
        if not rejection:
            continue
        parts = _datasets(_without_parentheses_external(part), lang)
        if len(parts) == 2 and re.fullmatch(_P9_SIZE.replace("@v@", re.escape(value)), parts[0]):
            for d in _disjoint(_without_parentheses_external(parts[1]), lang):
                y = _check_p9(d, value)
                if y and y[0] in ("DS", "BS") and not y[1]:
                    covers.add(y[0])
    return covers


_P9_ALL = frozenset(("S", "DS", "BS", "CC"))


def _constant_redirect(context: _Context, expr: str, bases: frozenset = frozenset()) -> bool:
    """A redirect value fixed by the code: a literal (a template interpolating only literal constants), a literal
    constant, a proven constant base, or one of these through `.to_string()`/`.into()`/`String::from`/`.href`."""
    e = expr.strip().rstrip(";").strip()
    for _ in range(3):
        e = re.sub(r"^(?:String::from|String|str)\(\s*(.*)\s*\)$|^(.*?)\s*\.\s*(?:to_string|to_owned|into|toString|String|"
                   r"as_str|clone)\(\s*\)$|^(.*?)\.href$", lambda m: next(g for g in m.groups() if g is not None), e).strip()
        e = re.sub(r"^&\s*", "", e)
    if e in bases:
        return True
    if re.fullmatch(r"\"[^\"\\\n]*\"|'[^'\\\n]*'", e):
        return True
    t = re.fullmatch(r"\x60(?P<c>[^\x60\\\n]*)\x60", e)
    if t:
        return all(_constant_literal(context, n) and not _shadowed_until(context, n, 0)
                   for n in re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", t.group("c"))) and \
            not re.search(r"\$\{(?!\s*[A-Za-z_$][\w$]*\s*\})", t.group("c"))
    return bool(re.fullmatch(r"[A-Za-z_]\w*", e)) and _constant_literal(context, e) and not _shadowed_until(context, e, 0)


def _parse_constant(context: _Context, rhs: str) -> bool:
    """`Url::parse(C)..`, `new URL(C)`, `urlparse(C)`, `URI.create(C)` of a literal or a literal constant."""
    m = re.fullmatch(r"(?:Url::parse|new\s+URL|(?:urllib\.parse\.)?urlparse|URI\.create|new\s+URI)\(\s*(?P<c>[^(),]+?)\s*\)"
                     r"\s*(?:\.expect\([^()]*\)|\.unwrap\(\)|\?)?\s*;?", rhs.strip())
    return bool(m) and _constant_redirect(context, m.group("c"))


def _bases_constants(context: _Context, start_index: int, end: int) -> frozenset:
    """Names bound exactly once in lines ini..fim to a parse of a constant origin."""
    names = set()
    for j in range(start_index, end + 1):
        m = re.match(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:[\w.<>]+\s+)?(?P<n>[a-z_]\w*)\s*(?::\s*[^=\n]{1,40})?\s*:?="
                     r"(?![=>])\s*(?P<r>.+?)\s*;?\s*$", context.code[j])
        if m and _parse_constant(context, m.group("r")) and \
                sum(1 for x in range(start_index, end + 1) if _reassigns(context.code[x], m.group("n"))) == 1:
            names.add(m.group("n"))
    return frozenset(names)


def _origins_constants(context: _Context, name: str) -> bool:
    """`name` is a top-level constant collection (`new Set([..])`, `[..]`, `frozenset({..})`, `Set.of(..)`) of exact
    origins (`scheme://host[:port]`, literals or literal constants), bound once and never mutated in the file."""
    file = _file_context(context)
    key = ("p9_origens", name)
    if key not in file._searches:
        ok, n = False, re.escape(name)
        bindings = [j for j, l in enumerate(file.code) if _reassigns(l, name)]
        if len(bindings) == 1 and file._key("funcao", bindings[0])[0] != "funcao":
            m = re.search(n + r"\s*(?::[^=\n]{1,40})?=\s*(?:Object\.freeze\()?(?:new\s+Set\(\s*\[|\[|frozenset\(\s*[\[{(]|Set\.of\(|\{)"
                          r"(?P<e>[^\[\](){}\n]*)", file.code[bindings[0]])
            items = [x.strip() for x in m.group("e").split(",") if x.strip()] if m else []
            values = [x[1:-1] if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'", x) else _value_literal(context, x)
                       if re.fullmatch(r"[A-Za-z_]\w*", x) else None for x in items]
            ok = bool(values) and all(v is not None and re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?", v)
                                       for v in values) \
                and not any(re.search(r"(?<![\w$.])" + n + r"\s*\.\s*(?:add|push|unshift|splice|update|delete|clear)\(", l)
                            for l in file.code)
        file._searches[key] = ok
    return file._searches[key]


def _origin_equal(context: _Context, clause: str, t: str, bases: frozenset, lang: str) -> bool | None:
    """P9a: the clause compares t's origin with a constant origin exactly (True: equal-when-true; False: the clause
    is the negation, i.e. true when different); None when it is not such a comparison."""
    c, neg = _without_parentheses_external(clause), False
    m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
    if m:
        c, neg = _without_parentheses_external(m.group("x")), True
    tt = re.escape(t)
    side = r"(?:" + tt + r"\.origin(?:\(\))?)"
    other = r"(?:" + "|".join([re.escape(b) + r"\.origin(?:\(\))?" for b in sorted(bases)] + [r"new\s+URL\(\s*[^()]+\)\.origin",
                                                                                              r"[A-Za-z_]\w*"]) + r")"
    cmp = re.fullmatch(r"(?P<a>" + side + r"|" + other + r")\s*(?P<o>!==?|===?)\s*(?P<b>" + side + r"|" + other + r")", c)
    if cmp:
        a, b = cmp.group("a"), cmp.group("b")
        o = b if re.fullmatch(side, a) else a if re.fullmatch(side, b) else None
        if o is None:
            return None
        if re.fullmatch(r"[A-Za-z_]\w*", o):
            v = _value_literal(context, o)
            if not (v and re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?", v)):
                return None
        elif o.startswith("new"):
            if not _parse_constant(context, o.replace(".origin", "")):
                return None
        return neg == cmp.group("o").startswith("!")
    has = re.fullmatch(r"(?P<s>[A-Za-z_]\w*)\.(?:has|includes)\(\s*" + side + r"\s*\)", c)
    if has and _origins_constants(context, has.group("s")):
        return not neg
    return None


def _validator_redirect(context: _Context, name: str) -> tuple[int, int | None] | None:
    """P9: the same-file helper `name` (one definition, never rebound) returns only constants or a validated value of
    one parameter: (validated parameter position, base parameter position for P9a or None). Memoized per file."""
    file = _file_context(context)
    key = ("p9_validador", name)
    if key in file._searches:
        return file._searches[key]
    file._searches[key] = None
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
    if len(defs) != 1 or any(_reassigns(l, name) for l in file.code):
        return None
    start_index, end = defs[0]
    params = _parameters(context.language, file.code, start_index, name)
    context.index.spend((end - start_index) // 8 + 1)
    for p, position in [(p, n) for n, p in enumerate(params)]:
        if any(_reassigns(file.code[j], p) for j in range(start_index + 1, end + 1)):
            continue
        r = _valid_body(file, params, position, start_index, end)
        if r is not None:
            file._searches[key] = r
            return r
    return None


def _valid_body(file: _Context, params: list[str], position: int, start_index: int, end: int) -> tuple[int, int | None] | None:
    lang, code, p = file.language, file.code, params[position]
    bases_locals = _bases_constants(file, start_index + 1, end)
    if lang == "rust":
        return _valid_rust(file, params, position, start_index, end, bases_locals)
    returns = _returns(lang, code[start_index:end + 1])
    if not returns:
        return None
    base = next((_indent(l) for l in code[start_index + 1:end + 1] if l.strip() and l.strip() not in ("{", "}")), None)
    joined = {}  # P9a (TS): names bound only to `new URL(p, CONST)` in the helper
    for t in set(re.findall(r"(?<![\w$.])([a-z_]\w*)\s*=\s*new\s+URL\(\s*" + re.escape(p) + r"\s*,", "\n".join(code[start_index:end + 1]))):
        bindings = [j for j in range(start_index + 1, end + 1) if _reassigns(code[j], t)]
        ok = all(re.search(re.escape(t) + r"\s*=\s*new\s+URL\(\s*" + re.escape(p) + r"\s*,\s*(?P<b>[^()]+?)\s*\)\s*;?\s*$", code[j])
                 and _constant_redirect(file, re.search(r"new\s+URL\(\s*[^,]+,\s*(?P<b>[^()]+?)\s*\)", code[j]).group("b"))
                 for j in bindings) and not any(re.search(r"(?<![\w$.])" + re.escape(t) + r"\.\w+\s*=(?!=)", code[j])
                                            for j in range(start_index + 1, end + 1))
        if ok and bindings:
            joined[t] = True
    for j, expr, _ in returns:
        j += start_index
        e = _top(expr.strip().rstrip(";").replace(",", ";"))[0].strip() if lang == "go" else expr.strip().rstrip(";").strip()
        if _constant_redirect(file, e, bases_locals):
            continue
        covers, target = set(), e
        ternary = (re.fullmatch(r"(?P<c>[^?\n]+?)\s*\?\s*(?P<a>[^:?\n]+?)\s*:\s*(?P<b>.+)", e) if lang in ("typescript", "java")
                    else re.fullmatch(r"(?P<a>\S+)\s+if\s+(?P<c>.+?)\s+else\s+(?P<b>.+)", e) if lang == "python" else None)
        if ternary:
            if not _constant_redirect(file, ternary.group("b"), bases_locals):
                return None
            target = ternary.group("a").strip()
        root = re.sub(r"\.(?:href|toString\(\))$", "", target)
        rebuilt = _go_rebuilt(file, target, p, start_index, j) if lang == "go" else None
        if rebuilt is not None:  # Go: `url.URL{Path: u.Path, RawQuery: u.RawQuery}.String()` with u = url.Parse(p)
            covers = {"CC", "BS"} if _url_parse_output(file, p, start_index, j, base) else set()
            for h in _outputs_top(file, start_index, j, base):
                covers |= _coverage(_condition(file, h), rebuilt, lang, True)
            if not _P9_ALL <= covers:
                return None
            continue
        if root in joined:
            if not (ternary and _origin_equal(file, ternary.group("c"), root, bases_locals, lang)) and not any(
                    _origin_equal(file, d, root, bases_locals, lang) is False
                    for h in _outputs_top(file, start_index, j, base) for d in _disjoint(_condition(file, h), lang)):
                return None
            continue
        if target != p:
            return None
        if ternary:
            covers |= _coverage(ternary.group("c"), p, lang, False)
        for h in _outputs_top(file, start_index, j, base):
            covers |= _coverage(_condition(file, h), p, lang, True)
        accepts = _if_accepting(file, start_index, j, base)
        if accepts is not None:
            covers |= _coverage(accepts, p, lang, False)
        if lang == "go" and _url_parse_output(file, p, start_index, j, base):
            covers.add("CC")
        if not _P9_ALL <= covers:
            return None
    return position, None


def _go_rebuilt(file: _Context, target: str, p: str, start_index: int, j: int) -> str | None:
    """Go: `target` is `X.String()` where X is bound once to `url.URL{Path: u.Path[, RawQuery: u.RawQuery][, Fragment:
    u.Fragment]}` and u once to `url.Parse(p)`: returns "u.Path" (re-serialization escapes backslashes)."""
    m = re.fullmatch(r"(?P<x>[a-z_]\w*)\.String\(\)", target)
    lx = _binding_unique(file, m.group("x"), start_index, j) if m else None
    c = re.fullmatch(r"&?url\.URL\{\s*(?P<c>[^{}]*)\}", lx[1].strip()) if lx else None
    if not c:
        return None
    fields = [x.strip() for x in c.group("c").split(",") if x.strip()]
    us = {re.fullmatch(r"(?:Path|RawQuery|Fragment)\s*:\s*(?P<u>[a-z_]\w*)\.(?:Path|RawQuery|Fragment)", x) for x in fields}
    if None in us or not any(x.startswith("Path") for x in fields) or len({x.group("u") for x in us}) != 1:
        return None
    u = next(iter(us)).group("u")
    lu = [h for h in range(start_index + 1, j) if re.match(r"^\s*" + re.escape(u) + r"\s*,\s*\w+\s*:?=\s*url\.(?:Parse|ParseRequestURI)\(\s*"
                                                 + re.escape(p) + r"\s*\)\s*$", file.code[h])]
    if len(lu) != 1 or sum(1 for h in range(start_index + 1, j) if _reassigns(file.code[h], u)) != 1 \
            or any(re.search(r"(?<![\w$.])" + re.escape(u) + r"\.\w+\s*=(?!=)", file.code[h]) for h in range(start_index + 1, j)):
        return None
    return u + ".Path"


def _outputs_top(file: _Context, start_index: int, j: int, base: int | None) -> list[int]:
    """Top-level `if` lines of the helper before line j whose block always exits."""
    return [h for h in range(start_index + 1, j) if base is not None and _indent(file.code[h]) == base
            and _condition(file, h) is not None and _output(file, h)]


def _if_accepting(file: _Context, start_index: int, j: int, base: int | None) -> str | None:
    """Condition of the top-level `if` whose only statement is the return at line j (same line or a one-line block)."""
    code = file.code
    if base is not None and _indent(code[j]) == base and _condition(file, j) is not None:
        return _condition(file, j)
    h = j - 1
    if h > start_index and base is not None and _indent(code[h]) == base and _condition(file, h) is not None \
            and _indent(code[j]) > base and (j + 1 >= len(code) or _indent(code[j + 1]) <= base):
        if file.language == "python" or (code[h].rstrip().endswith("{") and code[j + 1].strip().startswith("}")):
            return _condition(file, h)
    return None


def _url_parse_output(file: _Context, p: str, start_index: int, j: int, base: int | None) -> bool:
    """Go: `u, err := url.Parse(p)` at top level, then an exiting `if` with an `err != nil` disjunct (url.Parse
    rejects ASCII control characters)."""
    for h in range(start_index + 1, j):
        m = re.match(r"^\s*\w+\s*,\s*(?P<e>\w+)\s*:?=\s*url\.(?:Parse|ParseRequestURI)\(\s*" + re.escape(p) + r"\s*\)\s*$",
                     file.code[h])
        if m and _indent(file.code[h]) == base:
            return any(re.fullmatch(re.escape(m.group("e")) + r"\s*!=\s*nil", d)
                       for k in _outputs_top(file, h, j, base) for d in _disjoint(_condition(file, k), "go"))
    return False


def _body_rust(text: str) -> str | None:
    """Tail expression of a Rust function body text (from its first `{`)."""
    a = text.find("{")
    if a < 0:
        return None
    end = a + _end_grouping(text[a:])
    body = text[a + 1:end - 1]
    stripped, level, last_index = _without_texts(body), 0, -1
    for k, ch in enumerate(stripped):
        level += ch in "([{"
        level -= ch in ")]}"
        if ch == ";" and level == 0:
            last_index = k
    return body[last_index + 1:].strip() or None


def _arms_rust(expr: str) -> list[tuple[str, str | None, str]] | None:
    """Arms of a Rust `match X { .. }` [(pattern, guard, value)] or of `if C { A } else { B }` [("if", C, A),
    ("else", None, B)]; None when the expression is neither."""
    e = expr.strip()
    m = re.match(r"match\s+(?P<s>[^{]+?)\s*\{", e)
    if m:
        a = m.end() - 1
        if a + _end_grouping(e[a:]) != len(e):
            return None
        body, arms = e[a + 1:-1], []
        stripped, level, start = _without_texts(body), 0, 0
        chunks = []
        for k, ch in enumerate(stripped):
            level += ch in "([{"
            level -= ch in ")]}"
            if ch == "," and level == 0:
                chunks.append(body[start:k])
                start = k + 1
        chunks.append(body[start:])
        for b in (x.strip() for x in chunks if x.strip()):
            q = re.fullmatch(r"(?P<p>[^=]+?)(?:\s+if\s+(?P<g>.+?))?\s*=>\s*(?P<v>.+)", b, re.S)
            if not q:
                return None
            v = q.group("v").strip()
            if v.startswith("{") and v.endswith("}"):
                v = v[1:-1].strip()
            arms.append((q.group("p").strip(), q.group("g"), v))
        return arms
    m = re.match(r"if\s+(?P<c>[^{]+?)\s*\{", e)
    if m:
        a = m.end() - 1
        f1 = a + _end_grouping(e[a:])
        rest = re.match(r"\s*else\s*\{", e[f1:])
        if not rest:
            return None
        b = f1 + rest.end() - 1
        if b + _end_grouping(e[b:]) != len(e):
            return None
        return [("if", m.group("c"), e[a + 1:f1 - 1].strip()), ("else", None, e[b + 1:-1].strip())]
    return None


def _valid_rust(file: _Context, params: list[str], position: int, start_index: int, end: int, bases: frozenset):
    """Rust helper whose tail is `match B.join(p) { Ok(t) if t.origin() == B.origin() => t.., _ => CONST }` (P9a; B a
    local constant parse or a parameter checked at the call site) or `if <P9b checks of p> { p.. } else { CONST }`."""
    p, text = params[position], "\n".join(file.code[start_index:end + 1])
    if re.search(r"(?<![\w$])return\b", _without_texts(text)):
        return None
    tail_expression = _body_rust(text)
    arms = _arms_rust(tail_expression) if tail_expression else None
    if not arms:
        return None
    j = re.match(r"match\s+&?(?P<b>[a-z_]\w*)\.join\(\s*&?" + re.escape(p) + r"\s*\)", tail_expression)
    if j:
        b = j.group("b")
        base_param = params.index(b) if b in params else None
        if base_param is None and b not in bases:
            return None
        all_items = bases | {b}
        for pattern, guard, value in arms:
            if _constant_redirect(file, value, all_items) or re.fullmatch(re.escape(b) + r"\.join\(\s*\"[^\"\n]*\"\s*\)\s*"
                                                                          r"(?:\.unwrap\(\)|\.expect\([^()]*\))\s*\.to_string\(\)", value):
                continue
            t = re.fullmatch(r"Ok\(\s*(?P<t>[a-z_]\w*)\s*\)", pattern)
            if not (t and guard and re.fullmatch(re.escape(t.group("t")) + r"(?:\.to_string\(\)|\.into\(\)|\.as_str\(\)\.to_owned\(\))?",
                                                  value)):
                return None
            if not any(_origin_equal(file, g, t.group("t"), frozenset({b}), "rust") for g in _datasets(guard, "rust")):
                return None
        return position, base_param
    if arms[0][0] == "if":
        _, cond, a = arms[0]
        if not re.fullmatch(re.escape(p) + r"(?:\.to_string\(\)|\.into\(\)|\.to_owned\(\))?", a) or \
                not _constant_redirect(file, arms[1][2], bases):
            return None
        return (position, None) if _P9_ALL <= _coverage(cond, p, "rust", False) else None
    return None


def _call_redirect_ok(context: _Context, expr: str, i: int) -> bool:
    """`expr` calls a P9 validator helper; a P9a base parameter must receive a constant-origin parse."""
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\?)\s*$", "", expr.strip())
    m = re.fullmatch(r"(?:(?:this|self|Self)\s*(?:\.|::)\s*)?(?P<f>[A-Za-z_]\w*)\s*(?P<a>\(.*\))", e, re.S)
    if not m or _call_end(m.group("a")) != len(m.group("a")):
        return False
    r = _validator_redirect(context, m.group("f"))
    if r is None:
        return False
    args = [re.sub(r"^&\s*", "", a.strip()) for a in _arguments(m.group("a"))]
    if r[1] is None:
        return True
    start_index, end, own = _scope(context, i)
    return own and len(args) > r[1] and args[r[1]] in _bases_constants(context, start_index, end)


def _redirect_validated(context: _Context, target: str, i: int) -> bool:
    """P9 (public): the redirect target expression `target` at line i is proven safe: a constant, a call to a same-file
    validator helper (every return a constant or the parameter after a same-origin check against a constant base
    (P9a) or the local-path checks: starts with "/", not "//", no backslash, control characters rejected (P9b)), or a
    name whose every binding in its function is one of these (Rust `match`/`if` arms included). Callable by any
    redirect sink (framework redirect APIs, raw `Location` headers)."""
    if context.index is None or context.path not in context.index.files:
        return False
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\.as_ref\(\))\s*$", "", target.strip())
    if _constant_redirect(context, e) or _call_redirect_ok(context, e, i):
        return True
    if not re.fullmatch(r"[a-z_]\w*", e):
        return False
    start_index, end, own = _scope(context, i)
    if not own or e in _parameters(context.language, context.code, start_index, "") or \
            e in _parameter_identifiers(_file_context(context)):
        return False
    bindings = [j for j in range(start_index, end + 1) if _reassigns(context.code[j], e)]
    if not bindings:
        return False
    bases = _bases_constants(context, start_index, end)
    guard = _guard_redirect(context, e, i, start_index, bases)
    if guard is not None:  # a dominating check whose failure exits or resets e to a constant: later bindings only
        bindings = [j for j in bindings if j > guard[1]]
        if not bindings:
            return True
    for j in bindings:
        text = _statement(context.code, j) if context.language != "rust" else "\n".join(context.code[j:end + 1])
        m = re.match(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:[\w.<>]+\s+)?" + re.escape(e) + r"\s*(?P<t>,\s*\w+\s*)?"
                     r"(?::\s*[^=\n]{1,40})?\s*:?=(?![=>])\s*", text)
        if not m:
            return False
        rhs = text[m.end():]
        if context.language == "rust":
            a = rhs.find("match") if rhs.startswith("match") else -1
            if a == 0:
                opens = rhs.find("{")
                rhs = rhs[:opens + _end_grouping(rhs[opens:])]
            else:
                rhs = rhs.split(";")[0]
        rhs = rhs.strip().rstrip(";").strip()
        if _constant_redirect(context, rhs, bases) or _call_redirect_ok(context, rhs, j):
            continue
        arms = _arms_rust(rhs) if context.language == "rust" else None
        if not arms or not all(_constant_redirect(context, v, bases) or _call_redirect_ok(context, v, j)
                                 for _, _, v in arms):
            return False
    return True


_P9_PREDICATES = re.compile(r"(?:url_has_allowed_host_and_scheme|is_safe_url)\(\s*(?:url\s*=\s*)?(?P<v>[a-z_]\w*)\b")


def _guard_redirect(context: _Context, e: str, i: int, start_index: int, bases: frozenset) -> tuple[int, int] | None:
    """(header, last line) of a top-level `if` dominating line i that rejects `e` unless it is safe (a negated
    Django `url_has_allowed_host_and_scheme`/`is_safe_url` of e, or the four P9b checks as disjuncts) and whose
    block exits or only rebinds e to a constant (or a Python `settings.UPPER` value); None otherwise."""
    python = context.language == "python"
    for h in range(i - 1, start_index, -1):
        if not _IF_SIMPLE.match(context.code[h]) or not _at_top(context, h, i):
            continue
        text = _statement(context.code, h)
        m = re.match(r"\s*if\s*(?P<c>.*?)\s*(?::|\{)?\s*$", text, re.S) if python else \
            re.match(r"\s*if\s*(?P<c>\(.*\))\s*\{?\s*$", text, re.S) or re.match(r"\s*if\s+(?P<c>[^{]*?)\s*\{\s*$", text, re.S)
        if not m:
            continue
        c = _without_parentheses_external(m.group("c"))
        neg = re.fullmatch(r"(?:not\s+|!\s*)(?P<x>.+)", c, re.S)
        x = _P9_PREDICATES.match(neg.group("x").strip()) if neg and python else None
        if not ((x and x.group("v") == e and _call_end(neg.group("x").strip()) == len(neg.group("x").strip()))
                or _P9_ALL <= _coverage(c, e, context.language, True)):
            continue
        end_h = _end_of_statement(context.code, h)
        if end_h == h:
            end = _if_end(context, h)
        elif python:
            end = end_h
            for j in range(end_h + 1, len(context.code)):
                if context.code[j].strip() and _indent(context.code[j]) <= _indent(context.code[h]):
                    break
                end = j
        else:
            end = _end_keys(context.code, h)
        body = [l.strip() for l in context.code[end_h + 1:end + 1] if l.strip() and l.strip() not in ("{", "}")]
        if _output(context, h) and end_h == h:
            return h, end
        r = re.fullmatch(re.escape(e) + r"\s*=\s*(?P<r>.+?)\s*;?", body[0]) if len(body) == 1 else None
        if r and (_constant_redirect(context, r.group("r"), bases)
                  or (python and re.fullmatch(r"(?:settings|config|conf)\.[A-Z][A-Z0-9_]*", r.group("r")))):
            return h, end
        if body and _output_type(body[-1]) and len(body) <= 2 and end_h != h:
            return h, end
        return None
    return None


_P9_SINKS = {  # S0 redirect sinks whose target argument position is known: (call regex, argument selector)
    "python": ((re.compile(r"(?<![\w.])(?:redirect|HttpResponseRedirect|HttpResponsePermanentRedirect|RedirectResponse)\("), 0),),
    "java": ((re.compile(r"\.sendRedirect\("), 0), (re.compile(r"\"redirect:\"\s*\+\s*"), "resto")),
    "typescript": ((re.compile(r"\b(?:res|ctx|reply|response)\.redirect\("), "url"),),
    "rust": ((re.compile(r"\bRedirect::(?:to|temporary|permanent|see_other)\("), 0),),
    "go": ((re.compile(r"\bhttp\.Redirect\("), 2),),
}


def _redirects_validated(sinks, context: _Context, i: int) -> bool:
    """P9 hook: every sink match on line i is a known redirect call whose target passes `_redirect_validated`."""
    shapes = _P9_SINKS.get(context.language)
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not shapes or not findings:
        return False
    for m in findings:
        shape = next(((rx, sel) for rx, sel in shapes if rx.match(logic, m.start())), None)
        if shape is None:
            return False
        rx, sel = shape
        r = rx.match(logic, m.start())
        if sel == "resto":
            target = logic[r.end():].strip().rstrip(";").strip()
            if len(_top(target.replace("+", ";"))) != 1 or target.endswith(")") and _call_end(target) != len(target):
                return False
        else:
            args = [a.strip() for a in _arguments(logic[r.end() - 1:])]
            if sel == "url":
                args = [a for a in args if not re.fullmatch(r"\d+|(?:HttpStatus|StatusCodes|http\.Status)\.\w+", a)]
                if len(args) != 1:
                    return False
                target = args[0]
            else:
                if len(args) <= sel:
                    return False
                target = re.sub(r"^url\s*=\s*", "", args[sel])
        if not _redirect_validated(context, target, i):
            return False
    return True
