"""Host, schema and origin checks."""
from __future__ import annotations

import re

from .constants import _config_base, _constant_literal, _shadowed_until, _value_literal
from .host_checks import _ORIGIN_LITERAL
from .patterns import _IF_SIMPLE, _SIBLING_C
from .redirects import (
    _arms_rust, _bases_constants, _body_rust, _constant_redirect, _datasets, _without_parentheses_external,
)
from .scopes import (
    _Context, _HEAD_WITHOUT_KEYS, _condition, _disjoint, _dominates, _exits_in, _if_end, _levels, _loops,
    _output, _output_type, _reassigns, _scope, _top,
)
from .syntax import (
    _arguments, _call_end, _end_grouping, _end_keys, _end_of_statement, _first_argument, _indent, _without_texts,
)

# ---------------------------------------------------------------- G3 (cycle 8): ssrf_xxe_redirect classes
# C1 exact-host allowlist, C8 join onto a trusted base + origin equality, C4 resolve/check-all/pin, C5 connect-time
# IP hook, C9 custom XML entity resolver without I/O, C7 option-object merge order. Every credit is reached only from
# the one `_g3_credit` hook in `_via_helper` (ssrf_xxe_redirect only); results are memoized per file view of one
# selection and every whole-file scan is charged to the work budget.

def _g3_spend(context: _Context, text) -> None:
    """Charge one whole-file scan: 1/8 unit per character, plus one (bounds real work on very long lines too)."""
    if context.index is not None:
        n = len(text) if isinstance(text, str) else sum(len(l) + 1 for l in text)
        context.index.spend(n // 8 + 1)


def _g3_memo(context: _Context, key: tuple, calculation):
    """Per-file, per-selection memo (a key in progress reads as 'not credited': recursion fails closed)."""
    key = ("g3",) + key
    if key not in context._searches:
        context._searches[key] = False
        context._searches[key] = calculation()
    return context._searches[key]


def _g3_integer(context: _Context) -> bool:
    """The context is a whole analysed file (not a helper-body summary view)."""
    project_index = context.index
    return project_index is not None and context.path in project_index.files and project_index.code(context.path) is context.code


def _g3_statement(code: list[str], j: int, limit: int = 40) -> tuple[str, int]:
    """Statement starting at line j joined until (), [] and {} balance and no trailing operator continues it."""
    text, level, k = "", 0, j
    while k < len(code) and k - j < limit:
        stripped = _without_texts(code[k])
        text = (text + " " + code[k].strip()) if text else code[k]
        level += sum(stripped.count(c) for c in "([{") - sum(stripped.count(c) for c in ")]}")
        next_item = code[k + 1].strip() if k + 1 < len(code) else ""
        if level <= 0 and not stripped.rstrip().endswith(("||", "&&", "+", ",", "\\", "=", ".")) \
                and not next_item.startswith((".", "||", "&&", "+", "?", ":")):
            return text, k
        k += 1
    return text, k


_G3_BINDS = (r"^\s*(?:(?:let|const|var|final|val|mut|static|pub|private|public|protected|readonly|export)\s+)*"
            r"(?:[\w.<>\[\]?]+(?:<[^=\n]{{0,80}}>)?\s+)?(?:\*\s*)?{n}(?:\s*,\s*\w+)?(?:\s*:\s*[^=\n]{{1,80}})?\s*:?="
            r"(?![=>])\s*(?P<r>.+?)\s*;?\s*$")


def _g3_rhs(context: _Context, name: str, j: int) -> str | None:
    """Right-hand side of the (single) binding of `name` at line j (whole statement), or None."""
    text, _ = _g3_statement(context.code, j)
    m = re.match(_G3_BINDS.format(n=re.escape(name)), text, re.S)
    return m.group("r").strip() if m else None


def _g3_bindings(context: _Context, name: str, start_index: int, end: int) -> list[int]:
    """Lines of the function that (re)bind or mutate `name` (assignments, `x.f = ..`, `x[k] = ..`, setters, push)."""
    n = re.escape(name)
    mutates = re.compile(r"(?<![\w$.])" + n + r"\s*(?:\.\s*\w+\s*|\[[^\]\n]*\]\s*)(?:[-+*/|&]|<<|>>)?=(?![=>])|"
                      r"(?<![\w$.])" + n + r"\s*\.\s*(?:set_\w+|set[A-Z]\w*|clear|remove|discard|pop|delete|"
                      r"splice|unshift)\s*\(|\bdelete\(\s*" + n + r"\s*,")
    continuations = _g3_continuations(context)
    walrus = re.compile(r"(?<![\w$.])" + n + r"\s*:=")
    return [j for j in range(start_index, end + 1)
            if (_reassigns(context.code[j], name) if j not in continuations else walrus.search(_without_texts(context.code[j])))
            or mutates.search(_without_texts(context.code[j]))]


def _g3_continuations(context: _Context) -> frozenset:
    """Lines that continue a statement opened on an earlier line (inside `(`/`[` or after a trailing operator): their
    `name, value,` argument lists are not destructuring bindings."""
    def calculate():
        code, output, level = context.code, set(), 0
        _g3_spend(context, code)
        for k, line in enumerate(code):
            if level > 0:
                output.add(k)
            stripped = _without_texts(line)
            level = max(0, level + stripped.count("(") + stripped.count("[") - stripped.count(")") - stripped.count("]"))
            if level == 0 and stripped.rstrip().endswith(("||", "&&", "+", "\\")) and k + 1 < len(code):
                output.add(k + 1)
        return frozenset(output)
    return _g3_memo(context, ("continuacoes",), calculate)


def _g3_scope(context: _Context, i: int) -> tuple[int, int, bool]:
    """`_scope` of line i, skipping a one-line callback opened on line i itself (the call's arguments live outside)."""
    start_index, end, own = _scope(context, i)
    if own and start_index == end == i and i > 0:
        outside = _scope(context, i - 1)
        if outside[2] and outside[0] < i <= outside[1]:
            return outside
    if (not own or start_index == end) and context.language == "rust":
        return _g3_memo(context, ("escopo_rs", i), lambda: _g3_fn_rust(context, i) or (start_index, end, own))
    return start_index, end, own


_G3_FN_RS = re.compile(r"\s*(?:pub(?:\([^()]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+[a-z_]\w*")


def _g3_fn_rust(context: _Context, i: int) -> tuple[int, int, bool] | None:
    """Rust fn whose signature spans several lines (the engine's fn index sees only its first line): nearest
    `fn` header above line i whose body (opened by the first `) [-> T] {` line) contains line i."""
    code = context.code
    for j in range(i, -1, -1):
        if not _G3_FN_RS.match(code[j]):
            continue
        k = next((k for k in range(j, min(i, j + 40) + 1) if re.search(r"\)\s*(?:->\s*[^{};]+)?\{\s*$", code[k])), None)
        if k is None or any("{" in code[x] or ";" in code[x] for x in range(j, k)):
            return None
        end = _end_keys(code, k)
        return (j, end, True) if k < i <= end else None
    return None


def _g3_unique(context: _Context, name: str, i: int) -> tuple[int, str] | None:
    """(line, rhs) of the only binding of local `name` in the function of line i, placed before i, never mutated."""
    start_index, end, own = _g3_scope(context, i)
    if not own or not re.fullmatch(r"[A-Za-z_]\w*", name or ""):
        return None
    bindings = _g3_bindings(context, name, start_index, end)
    if len(bindings) != 1 or not start_index < bindings[0] < i:
        return None
    rhs = _g3_rhs(context, name, bindings[0])
    return (bindings[0], rhs) if rhs is not None else None


def _g3_if_that_exits(context: _Context, h: int, sinks=()) -> tuple[str, int] | None:
    """(condition, last body line) of the `if` at line h whose body always exits (header on one or more lines)."""
    code, python = context.code, context.language == "python"
    if not _IF_SIMPLE.match(code[h]):
        return None
    end_h = _end_of_statement(code, h)
    if end_h == h:
        c = _condition(context, h)
        return (c, _if_end(context, h)) if c is not None and _output(context, h) else None
    text = " ".join(l.strip() for l in code[h:end_h + 1])
    m = re.match(r"\s*if\s*(?P<c>.*?)\s*:\s*$", text, re.S) if python else (
        re.match(r"\s*if\s*(?P<c>\(.*\))\s*\{\s*$", text, re.S) or re.match(r"\s*if\s+(?P<c>[^{]*?)\s*\{\s*$", text, re.S))
    if not m:
        return None
    if python:
        end = end_h
        for j in range(end_h + 1, len(code)):
            if code[j].strip() and _indent(code[j]) <= _indent(code[h]):
                break
            end = j
        body = code[end_h + 1:end + 1]
    else:
        end = _end_keys(code, h)
        body = code[end_h + 1:end]
    body = [_without_texts(l).strip() for l in body if l.strip()]
    if not body or not _exits_in(";".join(body)) or any(p.search(l) for l in body for p in sinks):
        return None
    c = m.group("c")
    return (c[1:-1] if not python and c.startswith("(") and _end_grouping(c) == len(c) else c), end


def _g3_dominates(context: _Context, h: int, i: int) -> bool:
    """Line h is on every path to line i inside their function: same or enclosing block, no sibling branch opened
    between them (else/catch/case/except), no brace-less header right before h."""
    start_index, end, own = _g3_scope(context, i)
    if not (own and start_index < h < i):
        return False
    if context.language == "python":
        return _dominates(context, h, i)
    code = context.code
    levels, base = _levels(context, start_index, end)
    if base is None or levels[h][0] < base[0] or code[h].lstrip().startswith("}"):
        return False
    previous = next((_without_texts(code[j]).strip() for j in range(h - 1, start_index - 1, -1) if code[j].strip()), "")
    if _HEAD_WITHOUT_KEYS.match(previous) and not previous.endswith(("{", ";", "}")):
        return False
    d = levels[h][0]
    return all(levels[j][0] > d or (levels[j][0] == d and not _SIBLING_C.match(code[j])) for j in range(h + 1, i + 1))


def _g3_guards(context: _Context, first_line: int, i: int) -> list[tuple[int, str]]:
    """(line, condition) of every exiting `if` after line `de` that dominates line i and ends before it."""
    def calculate():
        sinks = dict(context.lens.sinks).get(context.language, ()) if context.lens is not None else ()
        output = []
        for h in range(first_line + 1, i):
            if not _IF_SIMPLE.match(context.code[h]):
                continue
            r = _g3_if_that_exits(context, h, sinks)
            if r and r[1] < i and _g3_dominates(context, h, i):
                output.append((h, r[0]))
        return output
    return _g3_memo(context, ("guardas", first_line, i), calculate)


def _g3_negation(clause: str) -> tuple[str, bool]:
    """Clause without outer parentheses and leading `!`/`not` (second item: an odd number of negations)."""
    c, neg = _without_parentheses_external(clause), False
    while True:
        m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
        if not m or (m.group(0).startswith("!") and m.group("x").startswith("=")):
            return c, neg
        c, neg = _without_parentheses_external(m.group("x")), not neg


_G3_FOLLOWS = re.compile(r"follow_redirects\s*=\s*True|allow_redirects\s*=\s*True|Redirect\.(?:ALWAYS|NORMAL)\b|"
                       r"CheckRedirect\s*:\s*func\s*\([^)]*\)\s*error\s*\{\s*return\s+nil\b|redirect\s*:\s*[\"']follow[\"']|"
                       r"followRedirects?\s*:\s*true|maxRedirects\s*:\s*[1-9]|redirect::Policy::(?:limited|custom)|"
                       r"\.redirect\(\s*(?:reqwest::)?(?:redirect::)?Policy::(?:limited|custom)")


def _g3_follows_redirects(context: _Context) -> bool:
    """The file visibly configures some client to follow redirects (defaults are neither credited nor penalized)."""
    def calculate():
        _g3_spend(context, context.text)
        return any(_G3_FOLLOWS.search(l) for l in context.code)
    return _g3_memo(context, ("segue",), calculate)


def _g3_base_trusted(context: _Context, expr: str, i: int) -> bool:
    """C8 base B. P4 GLUE POINT: operator config/env bases (P4) are accepted here once the P4 line is merged; for now
    only a literal absolute URL constant (P6): a literal `scheme://host[:port][/path]`, a proven literal constant
    bound to one, or a name bound once in the function to a parse of one (`Url::parse(C)`, `new URL(C)`,
    `URI.create(C)`, `urlparse(C)`)."""
    e = re.sub(r"^\s*&\s*", "", expr.strip())
    lit = re.fullmatch(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'", e)
    if lit:
        return _ORIGIN_LITERAL.fullmatch(next(g for g in lit.groups() if g is not None)) is not None
    if re.fullmatch(r"(?:self|this)\.[A-Za-z_]\w*", e) and _config_base(context, e):
        return True  # integration P4 glue: a field only ever assigned from env/config (F-155 DI/config base)
    if not re.fullmatch(r"[A-Za-z_]\w*", e):
        return False
    if _config_base(context, e) and not _shadowed_until(context, e, i):
        return True  # integration P4 glue: an immutable constant bound to env/config reads (`_LENSES_P4` scope)
    if _constant_literal(context, e) and not _shadowed_until(context, e, 0):
        value = _value_literal(context, e)
        return value is not None and _ORIGIN_LITERAL.fullmatch(value) is not None
    start_index, end, own = _g3_scope(context, i)
    return own and e in _bases_constants(context, start_index, end)


# ---------------------------------------------------------------- C1: exact-host allowlist on the parsed URL

_G3_PARSE = {
    "python": (r"(?:urllib\.parse\.|parse\.)?(?:urlsplit|urlparse)\(", r""),
    "java": (r"(?:new\s+URI|URI\.create|new\s+URL)\(", r"(?:\.\s*normalize\(\s*\))?"),
    "go": (r"url\.(?:Parse|ParseRequestURI)\(", r""),
    "typescript": (r"new\s+URL\(", r""),
    "rust": (r"(?:url::)?Url::parse\(", r"(?:\?|\.unwrap\(\)|\.expect\([^()]*\)|\.ok\(\)\?|\.map_err\(.*\)\s*\?)"),
}
_G3_HOST = {"python": r"\.hostname", "java": r"\.getHost\(\)", "go": r"\.Hostname\(\)", "typescript": r"\.(?:hostname|host)",
            "rust": r"\.host_str\(\)"}
_G3_SERIAL = {"python": r"(?:\.geturl\(\))?", "java": r"(?:\.toString\(\)|\.toURL\(\))?", "go": r"\.String\(\)",
              "typescript": r"(?:\.href|\.toString\(\))?", "rust": r"(?:\.as_str\(\)|\.to_string\(\)|\.clone\(\))?"}


def _g3_parse(lang: str, rhs: str) -> list[str] | None:
    """Arguments of `rhs` when it is exactly a URL parse call (plus an allowed error-propagation suffix)."""
    if lang not in _G3_PARSE or rhs is None:
        return None
    start, suffix = _G3_PARSE[lang]
    r = rhs.strip()
    if not re.match(start, r):
        return None
    end = _call_end(r)
    if end >= len(r) and not r.endswith(")"):
        return None
    if not re.fullmatch(suffix, r[end:].strip().rstrip(";").strip(), re.S):
        return None
    return [a.strip() for a in _arguments(r[:end])]


def _g3_parsed(context: _Context, name: str, i: int) -> int | None:
    """Line of the only binding of `name` (function of line i, before i, never mutated) to a URL parse."""
    u = _g3_unique(context, name, i)
    return u[0] if u and _g3_parse(context.language, u[1]) is not None else None


def _g3_expr_host(lang: str, e: str, p: str) -> bool:
    """`e` is the host of parsed URL `p`, optionally lowercased once and/or with a null default."""
    e = e.strip()
    for _ in range(4):
        previous = e
        e = _without_parentheses_external(re.sub(r"^&\s*", "", e))
        if lang == "python":
            e = re.sub(r"^(.*?)\.lower\(\)$|^(.*?)\s+or\s+(?:\"\"|'')$", lambda m: m.group(1) or m.group(2), e, flags=re.S)
        elif lang == "java":
            t = re.fullmatch(r"(?P<a>.+?)\s*==\s*null\s*\?\s*\"\"\s*:\s*(?P<b>.+)", e, re.S)
            if t and re.fullmatch(re.escape(p) + _G3_HOST[lang], t.group("a").strip()):
                e = t.group("b")
            e = re.sub(r"^(.*?)\.toLowerCase\(\s*(?:Locale\.\w+)?\s*\)$", r"\1", e, flags=re.S)
        elif lang == "go":
            e = re.sub(r"^strings\.ToLower\((.*)\)$", r"\1", e, flags=re.S)
        elif lang == "typescript":
            e = re.sub(r"^(.*?)\.toLowerCase\(\)$|^(.*?)\s*\?\?\s*(?:\"\"|'')$", lambda m: m.group(1) or m.group(2), e,
                       flags=re.S)
        elif lang == "rust":
            e = re.sub(r"^(.*?)\.(?:unwrap_or\(\s*\"\"\s*\)|unwrap_or_default\(\)|to_ascii_lowercase\(\)|to_lowercase\(\))$",
                       r"\1", e, flags=re.S)
        if e == previous:
            break
    return re.fullmatch(re.escape(p) + _G3_HOST.get(lang, r"(?!)"), e.strip()) is not None


def _g3_e_host(context: _Context, e: str, p: str, h: int) -> bool:
    """`e` is p's host expression, or a local alias bound once (before line h) to one."""
    if _g3_expr_host(context.language, e, p):
        return True
    name = re.sub(r"^&\s*", "", e.strip())
    u = _g3_unique(context, name, h) if re.fullmatch(r"[A-Za-z_]\w*", name) else None
    return bool(u) and _g3_expr_host(context.language, u[1], p)


_G3_ITEMS = r"\s*(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,\s*)*(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,?\s*"


def _g3_collection(context: _Context, name: str) -> bool:
    """C1 rule 3: `name` is a file-level constant collection of string literals (set/frozenset/tuple/list, Set.of,
    new Set([..]), array literal, map[string]bool{..: true}, Rust array/HashSet::from), bound once in the analysed
    files, never mutated. A Python str (substring `in`) is not a collection."""
    def calculate():
        if context.index is None or not re.fullmatch(r"[A-Za-z_]\w*", name):
            return False
        code, lang = context.code, context.language
        _g3_spend(context, code)
        bindings = _g3_bindings(context, name, 0, len(code) - 1)
        if len(bindings) != 1 or context._key("funcao", bindings[0])[0] == "funcao":
            return False
        text, _ = _g3_statement(code, bindings[0])
        head = text.split("=", 1)[0]
        r = _g3_rhs(context, name, bindings[0])
        if r is None:
            return False
        r = re.sub(r"\s*as\s+const\s*$", "", r.strip())
        items = _G3_ITEMS
        shapes = {
            "python": r"(?:frozenset|set|tuple)\(\s*[\[{(]" + items + r"[\]})]\s*\)|\{" + items + r"\}|\[" + items + r"\]|"
                      r"\(\s*(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,\s*)+(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*)?\)",
            "java": r"(?:Set|List)\.of\(" + items + r"\)",
            "typescript": r"(?:Object\.freeze\()?(?:new\s+Set\(\s*\[" + items + r"\]\s*\)|\[" + items + r"\])\)?",
            "go": r"map\[string\]bool\s*\{\s*(?:\"[^\"\\\n]+\"\s*:\s*true\s*,\s*)*\"[^\"\\\n]+\"\s*:\s*true\s*,?\s*\}",
            "rust": r"&?\[" + items + r"\]|(?:std::collections::)?HashSet::from\(\s*\[" + items + r"\]\s*\)",
        }
        if not re.fullmatch(shapes.get(lang, r"(?!)"), r, re.S):
            return False
        if lang == "typescript" and not re.search(r"\bconst\b", head):
            return False
        if lang == "rust" and (not re.search(r"\b(?:const|static)\b", head) or re.search(r"\bmut\b", head)):
            return False
        mutate, go_loose = _g3_mutators(context, name)
        return not mutate and not (go_loose - {context.path})
    return _g3_memo(context, ("colecao", name), calculate)


def _g3_memo_selection(context: _Context, key: tuple, calculation):
    """Per-selection memo shared by every file (cross-file facts are computed once, not once per file)."""
    memo = vars(context.index).setdefault("_g3_memo", {})
    if key not in memo:
        memo[key] = False
        memo[key] = calculation()
    return memo[key]


def _g3_mutators(context: _Context, name: str) -> tuple[frozenset, frozenset]:
    """Analysed files that may mutate or rebind module constant `name`: a mutating method call, an item write, or a
    qualified rebinding (`mod.NAME = ..`); second item: Go files with an unqualified write (package scope is shared)."""
    def calculate():
        n = re.escape(name)
        mutates = re.compile(r"(?<![\w$])(?:\w+\.)?" + n + r"\s*(?:\.\s*(?:add|update|append|extend|insert|push|put|set|clear|"
                          r"remove|discard|pop|delete|splice|unshift|difference_update|intersection_update)\s*\(|"
                          r"\[[^\]\n]*\]\s*=(?!=))|\bdelete\(\s*" + n + r"\s*,|\bglobal\s+(?:\w+\s*,\s*)*" + n + r"\b|"
                          r"(?<![\w$])\w+\." + n + r"\s*(?:[-+|&]|\|\|)?=(?![=>])")
        loose = re.compile(r"(?<![\w$.])" + n + r"\s*(?:[-+|&]|\|\|)?=(?![=>])")
        output, loose_items = set(), set()
        for c in sorted(context.index.with_word(name)):
            lang, other = context.index.files[c][0], context.index.code(c)
            _g3_spend(context, other)
            if any(mutates.search(_without_texts(l)) for l in other):
                output.add(c)
            if lang == "go" and any(loose.search(_without_texts(l)) for l in other):
                loose_items.add(c)
        return frozenset(output), frozenset(loose_items)
    return _g3_memo_selection(context, ("mutadores", name), calculate)


def _g3_outside_of_list(context: _Context, clause: str, p: str, h: int) -> bool:
    """C1 rule 3: the clause holds exactly when p's host is NOT in a proven constant collection (or differs from a
    literal host)."""
    c, neg = _g3_negation(clause)
    lang = context.language
    m = None
    if lang == "python":
        m = re.fullmatch(r"(?P<h>.+?)\s+(?P<n>not\s+)?in\s+(?P<c>[A-Za-z_]\w*)", c, re.S)
        if m:
            neg = neg != bool(m.group("n"))
    elif lang == "go":
        m = re.fullmatch(r"(?P<c>[A-Za-z_]\w*)\[(?P<h>.+)\]", c, re.S)
    else:
        m = re.fullmatch(r"(?P<c>[A-Za-z_]\w*)\s*\.\s*(?:contains|has|includes)\((?P<h>.+)\)", c, re.S)
        if m and _call_end(c[m.start("c"):]) != len(c) - m.start("c"):
            m = None
    if m:
        return neg and _g3_e_host(context, m.group("h"), p, h) and _g3_collection(context, m.group("c"))
    lit = r"(?:\"[A-Za-z0-9.-]+\"|'[A-Za-z0-9.-]+')"
    eq = re.fullmatch(r"(?P<a>.+?)\s*(?P<o>!==?|===?)\s*(?P<b>.+)", c, re.S)
    if eq:
        a, b = eq.group("a").strip(), eq.group("b").strip()
        h_e = a if re.fullmatch(lit, b) else b if re.fullmatch(lit, a) else None
        return h_e is not None and (neg != eq.group("o").startswith("!")) and _g3_e_host(context, h_e, p, h)
    if lang == "java":
        q = re.fullmatch(r"(?P<l>" + lit + r")\.equals(?:IgnoreCase)?\((?P<h>.+)\)|(?P<h2>.+)\.equals(?:IgnoreCase)?\((?P<l2>"
                         + lit + r")\)", c, re.S)
        if q:
            return neg and _g3_e_host(context, q.group("h") or q.group("h2"), p, h)
    return False


def _g3_schema_outside(context: _Context, clause: str, p: str) -> bool:
    """C1 rule 5: the clause holds when p's scheme is not http(s) (`!=`, `not in (..)`, `!"https".equals(..)`, or a
    conjunction of such inequalities)."""
    parts = _datasets(_without_parentheses_external(clause), context.language)
    if len(parts) > 1:
        return all(_g3_schema_outside(context, x, p) for x in parts)
    c, neg = _g3_negation(clause)
    v, lang = re.escape(p), context.language
    lhs = {"python": v + r"\.scheme", "java": v + r"\.getScheme\(\)", "go": v + r"\.Scheme", "typescript": v + r"\.protocol",
           "rust": v + r"\.scheme\(\)"}.get(lang)
    if lhs is None:
        return False
    lit = r"[\"']https?:?[\"']"
    m = re.fullmatch(r"(?:" + lhs + r"\s*(?P<o>!==?|===?)\s*" + lit + r"|" + lit + r"\s*(?P<o2>!==?|===?)\s*" + lhs + r")", c)
    if m and lang != "java":
        return neg != (m.group("o") or m.group("o2")).startswith("!")
    if lang == "python":
        t = re.fullmatch(lhs + r"\s+(?P<n>not\s+)?in\s+[(\[{]\s*" + lit + r"\s*(?:,\s*" + lit + r"\s*)*,?\s*[)\]}]", c)
        return bool(t) and neg != bool(t.group("n"))
    if lang == "java":
        t = re.fullmatch(lit + r"\.equals(?:IgnoreCase)?\(\s*" + lhs + r"\s*\)|" + lhs + r"\.equals(?:IgnoreCase)?\(\s*"
                         + lit + r"\s*\)", c)
        return bool(t) and neg
    return False


def _g3_c1_guarded(context: _Context, p: str, j: int, i: int) -> bool:
    """C1 rules 3-5: exiting `if`s after p's parse (line j) dominating line i reject a host outside a constant
    collection and a scheme other than http(s)."""
    def calculate():
        host = schema = False
        for h, cond in _g3_guards(context, j, i):
            for d in _disjoint(cond, context.language):
                host = host or _g3_outside_of_list(context, d, p, h)
                schema = schema or _g3_schema_outside(context, d, p)
        return host and schema
    return _g3_memo(context, ("c1_guarda", p, j, i), calculate)


_G3_FIELDS = {"python": r"\.(?:path|query|fragment|params)", "java": r"\.(?:getRawPath|getRawQuery|getPath|getQuery)\(\)",
              "go": r"\.(?:Path|RawQuery|EscapedPath\(\)|RequestURI\(\)|Fragment)", "typescript": r"\.(?:pathname|search|hash)",
              "rust": r"\.(?:path\(\)|query\(\)\.unwrap_or\(\s*\"\"\s*\))"}


def _g3_field(context: _Context, e: str, p: str) -> bool:
    """A path/query part of p, optionally with a literal default (`or "/"`, `|| "/"`), or a literal."""
    e = _without_parentheses_external(e.strip())
    if re.fullmatch(r"\"[^\"\\\n{}$]*\"|'[^'\\\n{}]*'", e):
        return True
    e = re.sub(r"\s*(?:\bor\b|\|\||\?\?)\s*(?:\"[^\"\n]*\"|'[^'\n]*')$", "", e)
    return re.fullmatch(re.escape(p) + _G3_FIELDS.get(context.language, r"(?!)"), e.strip()) is not None


def _g3_parts(context: _Context, rhs: str) -> list[tuple[str, str]] | None:
    """(kind, text) pieces of a string built by f-string/template/`+`/format!: ('lit', s) or ('expr', e)."""
    r, lang = rhs.strip(), context.language
    f = re.fullmatch(r"[fF]\"([^\"\\\n]*)\"|[fF]'([^'\\\n]*)'", r) if lang == "python" else \
        re.fullmatch(r"\x60([^\x60\\\n]*)\x60", r) if lang == "typescript" else None
    if f:
        body, parts = next(g for g in f.groups() if g is not None), []
        opens = r"\{" if lang == "python" else r"\$\{"
        for k, chunk in enumerate(re.split(opens + r"([^{}]*)\}", body)):
            if k % 2:
                parts.append(("expr", chunk))
            elif chunk:
                if "{" in chunk or "}" in chunk:
                    return None
                parts.append(("lit", chunk))
        return parts
    if lang == "rust":
        m = re.fullmatch(r"format!\(\s*\"(?P<f>[^\"\\\n]*)\"\s*,(?P<a>.*)\)", r, re.S)
        if not m:
            return None
        args = [a.strip() for a in _arguments("(" + m.group("a") + ")") if a.strip()]
        chunks = re.split(r"\{\}", m.group("f"))
        if len(chunks) != len(args) + 1 or re.search(r"[{}]", "".join(chunks)):
            return None
        parts = []
        for k, chunk in enumerate(chunks):
            if chunk:
                parts.append(("lit", chunk))
            if k < len(args):
                parts.append(("expr", args[k]))
        return parts
    terms = _top(_without_texts(r).replace("+", ";")) if "+" in r else None
    if not terms or len(terms) < 2:
        return None
    parts, k = [], 0
    for t in terms:
        raw = r[k:k + len(t)]
        k += len(t) + 1
        lit = re.fullmatch(r"\s*(?:\"([^\"\\\n]*)\"|'([^'\\\n]*)')\s*", raw)
        parts.append(("lit", next(g for g in lit.groups() if g is not None)) if lit else ("expr", raw.strip()))
    return parts


def _g3_reconstruction(context: _Context, rhs: str, i: int) -> str | None:
    """C1 rule 6: `rhs` rebuilds a URL as "<literal scheme>://" + H + <path/query parts of P>, H being P's checked
    host: returns P."""
    parts = _g3_parts(context, rhs)
    if not parts or len(parts) < 2 or parts[0][0] != "lit" or not re.fullmatch(r"https?://", parts[0][1]) \
            or parts[1][0] != "expr":
        return None
    host = parts[1][1]
    start_index, _, own = _g3_scope(context, i)
    if not own:
        return None
    for p in sorted(set(re.findall(r"(?<![\w$.])([A-Za-z_]\w*)\s*\.", rhs + " " + host))):
        if _g3_parsed(context, p, i) is None or not _g3_e_host(context, host, p, i):
            continue
        rest = parts[2:]
        if rest and rest[0][0] == "lit" and not rest[0][1].startswith(("/", "?", "#")):
            continue
        if all(t == "lit" and not re.search(r"[@\\]", x) or t == "expr" and _g3_field(context, x, p) for t, x in rest):
            return p
    return None


def _g3_t_reconstructed(context: _Context, name: str, i: int) -> str | None:
    """`name` is first bound to a rebuild (rule 6) and then only extended with `+=` of P's parts: returns P."""
    start_index, end, own = _g3_scope(context, i)
    if not own or not re.fullmatch(r"[A-Za-z_]\w*", name):
        return None
    bindings = [j for j in _g3_bindings(context, name, start_index, end) if j < i or j == i]
    after = [j for j in _g3_bindings(context, name, start_index, end) if j > i]
    if not bindings or after and _loops(context, start_index, i):
        return None
    rhs = _g3_rhs(context, name, bindings[0])
    p = _g3_reconstruction(context, rhs, bindings[0]) if rhs else None
    if p is None:
        return None
    for j in bindings[1:]:
        m = re.match(r"^\s*" + re.escape(name) + r"\s*\+=\s*(?P<r>.+?)\s*;?\s*$", context.code[j])
        parts = _g3_parts(context, m.group("r")) if m else None
        if parts is None and m and _g3_field(context, m.group("r"), p):
            continue
        if not parts or not all(t == "lit" and not re.search(r"[@\\]", x) or t == "expr" and _g3_field(context, x, p)
                                 for t, x in parts):
            return None
    return p


def _g3_c1_url(context: _Context, arg: str, i: int) -> str | None:
    """Rule 6: the sink URL argument is P, P's serialization, or a name holding a rebuild from P: returns P."""
    a = re.sub(r"^\s*&\s*|^\s*(?:String|str)\((.*)\)\s*$", r"\1", arg.strip()).strip()
    m = re.fullmatch(r"(?P<p>[A-Za-z_]\w*)" + _G3_SERIAL.get(context.language, ""), a)
    if m and _g3_parsed(context, m.group("p"), i) is not None:
        return m.group("p")
    return _g3_t_reconstructed(context, a, i) if re.fullmatch(r"[A-Za-z_]\w*", a) else None


def _g3_c1_line(sinks, context: _Context, i: int) -> bool:
    """C1 at sink line i: every sink match is either a request taking a guarded P (or its rebuild), the rebuild
    binding itself, or the parse site of a P whose every consuming request sink is credited (rule 8)."""
    def calculate():
        if _g3_follows_redirects(context):
            return False
        logic = context.logical[i][0]
        findings = [m for p in sinks for m in p.finditer(logic)]
        if not findings:
            return False
        start_index, end, own = _g3_scope(context, i)
        if not own:
            return False
        target = re.match(r"^\s*(?:(?:let|const|var|final|val|mut)\s+)*(?:[\w.<>\[\]?]+\s+)?(?P<t>[A-Za-z_]\w*)"
                        r"(?:\s*:\s*[^=\n]{1,60})?\s*\+?:?=(?![=>])", context.code[i])
        t = target.group("t") if target else None
        if t is not None:
            p = _g3_t_reconstructed(context, t, i)
            if p is not None:
                j = _g3_parsed(context, p, i)
                return j is not None and _g3_c1_guarded(context, p, j, i)
            if _g3_parsed(context, t, i + 1) == i:  # rule 8: the parse site of P
                return _g3_c1_consumers(sinks, context, t, i, end)
        for m in findings:
            rest = logic[m.start():]
            if "(" not in rest:
                return False
            p = _g3_c1_url(context, _first_argument(rest), i)
            j = _g3_parsed(context, p, i) if p else None
            if j is None or not _g3_c1_guarded(context, p, j, i):
                return False
        return True
    return _g3_memo(context, ("c1", i), calculate)


def _g3_c1_consumers(sinks, context: _Context, p: str, i: int, end: int) -> bool:
    usage = re.compile(r"(?<![\w$.])" + re.escape(p) + r"\b")
    uses = [k for k in range(i + 1, end + 1) if usage.search(_without_texts(context.code[k]))
            and any(s.search(context.logical[k][0]) for s in sinks)]
    return bool(uses) and all(_g3_c1_line(sinks, context, k) for k in uses)


# ---------------------------------------------------------------- C8: join onto a trusted base + origin equality

def _g3_join(context: _Context, rhs: str) -> str | None:
    """Base expression B of a join `B.join(x)` (Rust Url), `new URL(x, B)`, `urljoin(B, x)`, `B.resolve(x)`
    (java.net.URI), with an error-propagation suffix for Rust; None when rhs is not a join."""
    r, lang = rhs.strip(), context.language
    if lang == "rust":
        m = re.fullmatch(r"&?(?P<b>[A-Za-z_]\w*)\.join\((?P<a>.*)\)\s*(?:\?|\.unwrap\(\)|\.expect\([^()]*\)|"
                         r"\.map_err\(.*\)\s*\?)", r, re.S)
    elif lang == "typescript":
        m = re.fullmatch(r"new\s+URL\((?P<a>.*)\)", r, re.S)
        if m:
            args = _arguments(r[r.find("("):])
            return args[1].strip() if len(args) == 2 and _call_end(r) == len(r) else None
    elif lang == "python":
        m = re.fullmatch(r"(?:urllib\.parse\.|parse\.)?urljoin\((?P<a>.*)\)", r, re.S)
        if m:
            args = _arguments(r[r.find("("):])
            return args[0].strip() if len(args) == 2 and _call_end(r) == len(r) else None
    elif lang == "java":
        m = re.fullmatch(r"(?P<b>[A-Za-z_]\w*)\.resolve\((?P<a>.*)\)(?:\.normalize\(\))?", r, re.S)
    else:
        return None
    return m.group("b") if m else None


def _g3_same_origin(context: _Context, clause: str, t: str, b: str) -> bool | None:
    """True: the clause holds when t's origin equals base b's; False: when it differs; None: other clause."""
    lang, c = context.language, None
    c, neg = _g3_negation(clause)
    tt, bb = re.escape(t), re.escape(b)
    if lang in ("rust", "typescript"):
        side_t = tt + r"\.origin(?:\(\))?"
        side_b = r"(?:" + bb + r"\.origin(?:\(\))?|new\s+URL\(\s*" + bb + r"\s*\)\.origin)"
        m = re.fullmatch(r"(?:" + side_t + r"\s*(?P<o>!==?|===?)\s*" + side_b + r"|" + side_b + r"\s*(?P<o2>!==?|===?)\s*"
                         + side_t + r")", c)
        return None if not m else neg == (m.group("o") or m.group("o2")).startswith("!")
    if lang == "python":
        side_t = r"(?:urllib\.parse\.)?url(?:split|parse)\(\s*" + tt + r"\s*\)\[\s*:\s*2\s*\]"
        side_b = r"(?:urllib\.parse\.)?url(?:split|parse)\(\s*" + bb + r"\s*\)\[\s*:\s*2\s*\]"
        m = re.fullmatch(r"(?:" + side_t + r"\s*(?P<o>[!=]=)\s*" + side_b + r"|" + side_b + r"\s*(?P<o2>[!=]=)\s*" + side_t + r")", c)
        return None if not m else neg == (m.group("o") or m.group("o2")).startswith("!")
    return None


def _g3_java_origin(context: _Context, disjoint: list[str], t: str, b: str) -> bool:
    """Java: the rejecting disjuncts cover scheme, host and port inequality between t and base b."""
    tt, bb, covers = re.escape(t), re.escape(b), set()
    for d in disjoint:
        c, neg = _g3_negation(d)
        for name, get in (("s", "getScheme"), ("h", "getHost")):
            if neg and re.fullmatch(r"(?:" + tt + r"\." + get + r"\(\)\.equals(?:IgnoreCase)?\(\s*" + bb + r"\." + get + r"\(\)\s*\)|"
                                    + bb + r"\." + get + r"\(\)\.equals(?:IgnoreCase)?\(\s*" + tt + r"\." + get + r"\(\)\s*\)|"
                                    r"Objects\.equals\(\s*(?:" + tt + "|" + bb + r")\." + get + r"\(\)\s*,\s*(?:" + tt + "|" + bb
                                    + r")\." + get + r"\(\)\s*\))", c):
                covers.add(name)
        if not neg and re.fullmatch(r"(?:" + tt + "|" + bb + r")\.getPort\(\)\s*!=\s*(?:" + tt + "|" + bb + r")\.getPort\(\)", c) \
                and c.count(t + ".getPort") == 1:
            covers.add("p")
    return covers == {"s", "h", "p"}


def _g3_c8_target(context: _Context, t: str, i: int) -> bool:
    """C8: t is bound once to a join onto a trusted base, and its use at line i is guarded by origin equality with
    that base (exiting `if`, or a Rust `match` guard whose other arms abort or yield a constant)."""
    def calculate():
        start_index, end, own = _g3_scope(context, i)
        if not own:
            return False
        bindings = _g3_bindings(context, t, start_index, end)
        if len(bindings) != 1 or not bindings[0] < i:
            return False
        j, lang = bindings[0], context.language
        if lang == "rust":
            text = "\n".join(context.code[j:end + 1])
            m = re.match(r"^\s*let\s+(?:mut\s+)?" + re.escape(t) + r"(?:\s*:\s*[^=\n]{1,60})?\s*=\s*", text)
            rhs = text[m.end():] if m else ""
            if rhs.startswith("match"):
                opens = rhs.find("{")
                rhs = rhs[:opens + _end_grouping(rhs[opens:])]
                return _g3_c8_match(context, rhs, i)
            rhs = rhs.split(";")[0]
            if _g3_c8_helper(context, rhs):
                return True
        else:
            rhs = _g3_rhs(context, t, j)
        b = _g3_join(context, rhs or "")
        if b is None or not _g3_base_trusted(context, b, i):
            return False
        guards = _g3_guards(context, j, i)
        if lang == "java":
            return any(_g3_java_origin(context, _disjoint(c, lang), t, b) for _, c in guards)
        return any(_g3_same_origin(context, d, t, b) is False for _, c in guards for d in _disjoint(c, lang))
    return _g3_memo(context, ("c8", t, i), calculate)


def _g3_c8_match(context: _Context, rhs: str, i: int) -> bool:
    """Rust `match B.join(x) { Ok(t) if t.origin() == B.origin() [&& ..] => t, _ => <exit or constant> }`, or
    `match x.and_then(|n| B.join(n).ok()) { Some(t) if <same guard> => t.., _ => .. }`; B a trusted base. A fallback
    arm may also be `B.join("literal")` (a fixed path on the trusted origin)."""
    m = re.match(r"match\s+&?(?P<b>[A-Za-z_]\w*)\.join\(", rhs)
    some = None if m else re.match(r"match\s+[^{]+?\.and_then\(\s*\|\s*(?P<n>[a-z_]\w*)\s*\|\s*"
                                   r"(?P<b>[A-Za-z_]\w*)\.join\(\s*&?(?P=n)\s*\)\.ok\(\)\s*\)\s*\{", rhs)
    m = m or some
    arms = _arms_rust(rhs) if m else None
    if not arms or not _g3_base_trusted(context, m.group("b"), i):
        return False
    b, ok = m.group("b"), False
    fixed = re.escape(b) + r"\.join\(\s*\"[^\"\n]*\"\s*\)\s*(?:\.unwrap\(\)|\.expect\([^()]*\))\s*(?:\.to_string\(\)|\.into\(\))?"
    for pattern, guard, value in arms:
        q = re.fullmatch(r"(?:Some|Ok)\(\s*(?P<t>[a-z_]\w*)\s*\)", pattern)
        if q and q.group(0).startswith("Some") != bool(some):
            return False
        if q and guard and re.fullmatch(re.escape(q.group("t")) + r"(?:\.clone\(\)|\.to_string\(\)|\.into\(\)|"
                                         r"\.as_str\(\)\.to_owned\(\))?", value):
            if not any(_g3_same_origin(context, g, q.group("t"), b) for g in _datasets(guard, "rust")):
                return False
            ok = True
        elif not (_output_type(value) or _constant_redirect(context, value) or re.fullmatch(fixed, value)):
            return False
    return ok


def _g3_c8_helper(context: _Context, expr: str) -> bool:
    """Rust: `expr` calls a same-file fn (one definition, never rebound, no `return`) whose tail expression is a C8
    match (`_g3_c8_match`) on a base bound inside the helper: the helper proves the property on every path."""
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\?)\s*$", "", expr.strip())
    m = re.fullmatch(r"(?P<f>[a-z_]\w*)\s*(?P<a>\(.*\))", e, re.S)
    if context.language != "rust" or not m or _call_end(m.group("a")) != len(m.group("a")):
        return False

    def calculate():
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == m.group("f")]
        if len(defs) != 1:
            return False
        a, b = defs[0]
        text = "\n".join(context.code[a:b + 1])
        if re.search(r"(?<![\w$])return\b", _without_texts(text)):
            return False
        tail_expression = _body_rust(text)
        return bool(tail_expression) and tail_expression.startswith("match") and _g3_c8_match(context, tail_expression, b)
    return _g3_memo(context, ("c8_aj", m.group("f")), calculate)


def _g3_c8_line(sinks, context: _Context, i: int) -> bool:
    """C8 at line i: every request sink takes T (or its serialization) proven by `_g3_c8_target`."""
    if _g3_follows_redirects(context):
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        rest = logic[m.start():]
        if "(" not in rest:
            return False
        a = re.sub(r"^\s*&\s*", "", _first_argument(rest).strip())
        t = re.fullmatch(r"(?P<t>[A-Za-z_]\w*)(?:\.href|\.toString\(\)|\.as_str\(\)|\.to_string\(\)|\.clone\(\)|\.toURL\(\))?", a)
        if _g3_c8_helper(context, a):
            continue
        if not t or not _g3_c8_target(context, t.group("t"), i):
            return False
    return True
