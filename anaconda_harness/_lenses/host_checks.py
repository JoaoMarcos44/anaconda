"""Host checks and literal network destinations."""
from __future__ import annotations

import re

from .constants import (
    _BASE_CONFIG, _BASE_CONFIG_INLINE, _LENSES_P4, _READ_CONFIG, _config_base, _shadowed_until, _value_literal,
    _without_config,
)
from .queries import _LIT_STR, _balanced_parentheses, _top_has, _top_parts
from .scopes import _Context, _at_top, _last_assignment, _output, _reassigns, _scope
from .syntax import _arguments, _blind, _first_argument


def _host_list(context: _Context, sequence: str) -> bool:
    """A literal collection of host strings: inline (`{"a", "b"}` / `("a",)` / `["a"]` / Go `[]string{..}`), or a
    name the index proves immutable by construction, literal-only and never passed on (`_Index.listas`, K5: Python
    frozenset/tuple, TS non-exported read-only Set of an ES module, Java Set.of; never a Go map/slice var)."""
    sequence = sequence.strip()
    if re.fullmatch(r"(?:frozenset\(\s*|\[\]string\s*)?[\[({]\s*(?:" + _LIT_STR + r"\s*,?\s*){1,40}[\])}]\s*\)?", sequence):
        return True
    return (context.index is not None and re.fullmatch(r"[A-Za-z_$][\w$]*", sequence) is not None
            and re.fullmatch(context.index.lists(context.path), sequence) is not None)


def _checks_host(context: _Context, text: str, p: str, analyzed: list[str], parsed: bool = False) -> bool:
    """`text` (one top-level conjunct, unnegated) requires the host parsed from `p` to be in a literal host list:
    Python `urlparse(p).hostname in L` / `P.hostname in L` (P = urlparse(p) among `analyzed` lines); TS
    `L.has(new URL(p).hostname)` / `L.includes(u.hostname)` (u = new URL(p))."""
    v = re.escape(p)
    parse = {"python": r"(?:urllib\.parse\.)?urlparse\(\s*" + v + r"\s*\)", "typescript": r"new\s+URL\(\s*" + v + r"\s*\)",
             "go": r"url\.Parse\(\s*" + v + r"\s*\)"}[context.language]
    names = [m.group(1) for l in analyzed for m in [re.match(r"\s*(?:const\s+|let\s+)?([A-Za-z_$][\w$]*)(?:\s*,\s*\w+)?\s*(?::[^=\n]{1,40})?:?="
                                                               r"\s*" + parse + r"\s*;?\s*$", l)] if m]
    if parsed:  # p is itself the parsed URL (`u, err := url.Parse(..)` then `u.String()`)
        names.append(p)
    target = r"(?:\(?\s*" + parse + r"\s*\)?" + ("".join(r"|" + re.escape(n) for n in names)) + r")\.(?:hostname|host|netloc|Hostname\(\)|Host)"
    if context.language == "python":
        m = re.fullmatch(r"\s*\(?\s*" + target + r"\s+in\s+(?P<l>.+?)\s*\)?\s*", text)
    elif context.language == "go":
        m = re.fullmatch(r"\s*(?P<l>[A-Za-z_]\w*)\[\s*" + target + r"\s*\]\s*", text) or re.fullmatch(
            r"\s*slices\.Contains\(\s*(?P<l>[A-Za-z_]\w*|\[\]string\s*\{[^{}\n]*\})\s*,\s*" + target + r"\s*\)\s*", text)
    else:
        m = re.fullmatch(r"\s*(?P<l>[A-Za-z_$][\w$]*)\.(?:has|includes)\(\s*" + target + r"\s*\)\s*", text)
    return bool(m and _host_list(context, m.group("l")))


def _host_guard(context: _Context, x: str, j: int) -> bool:
    """ssrf: a top-level `if not <host check of x>: exit` before line j (after x's last binding), inline or a call of
    the single analysed same-file helper whose returned expression is a top-level conjunction (no `or`/`||`)
    including a host check of the parameter passed x (`_checks_host`). A scheme-only check earns nothing."""
    x = re.sub(r"\.(?:String\(\)|toString\(\)|href|geturl\(\))$", "", x)  # the parsed URL rendered back to text
    if context.language not in ("python", "typescript", "go") or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    start_index, _, own = _scope(context, j)
    if not own:
        return False
    last_assignment = _last_assignment(context, x, start_index, j)
    parsed = last_assignment is not None and re.match(r"\s*(?:const\s+|let\s+)?" + re.escape(x) + r"(?:\s*,\s*\w+)?\s*:?=\s*(?:url\.Parse|new\s+URL|"
                                             r"(?:urllib\.parse\.)?urlparse)\(", context.code[last_assignment]) is not None
    for q in range(j - 1, start_index, -1):
        if last_assignment is not None and q < last_assignment or (last_assignment is not None and q == last_assignment and not parsed):
            return False
        head = re.match(r"\s*if\s*(?P<g>[^\n]+?)\s*(?:\{|:)\s*$", context.code[q]) or re.match(
            r"\s*if\s*(?P<g>\([^\n]+\))\s*\{?\s*(?:throw|return)\b[^\n]*$", context.code[q])  # `if (..) throw ..;`
        if not head or not _at_top(context, q, j) or not _output(context, q):
            continue
        cond = _balanced_parentheses(head.group("g"))
        if cond is None:
            continue
        if parsed and _changed_object(context, x, q + 1, j):
            return False  # the parsed URL checked may be rewritten before the use (`u.hostname = ..`)
        analyzed = context.code[start_index:q]
        for part in _top_parts(cond, ("||", " or ")):  # exits when any part holds: a negated host check suffices
            neg = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<c>.+?)\s*", part)
            if neg and _checks_host(context, _balanced_parentheses(neg.group("c")) or "", x, analyzed, parsed):
                return True
            outside = re.fullmatch(r"\s*(?P<a>.+?)\s+not\s+in\s+(?P<l>.+?)\s*", part)
            if outside and _checks_host(context, outside.group("a") + " in " + outside.group("l"), x, analyzed, parsed):
                return True
        g = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<g>.+)", cond)
        if not g:
            continue
        cond = _balanced_parentheses(g.group("g")) or ""
        h = re.fullmatch(r"\s*(?P<f>[A-Za-z_]\w*)\(\s*(?P<a>[^()\n]*)\)\s*", cond)
        if h and _host_helper(context, h.group("f"), h.group("a"), x):
            return True
    return False


def _changed_object(context: _Context, x: str, first_line: int, stop_line: int) -> bool:
    """A parsed URL object `x` is written (`x.field = ..`, `Object.assign(x, ..)`) or passed to any call other
    than the sink's own reading of it, between lines `de` and `ate` (exclusive)."""
    v = re.escape(x)
    write = re.compile(r"(?<![\w$.])" + v + r"\s*\.\s*\w+\s*(?:[-+*/|&]|\?\?)?=(?![=>])|\bObject\.assign\(\s*" + v + r"\b"
                         r"|\w\(\s*(?:[^()\n]*,\s*)?&?" + v + r"\s*[,)]|(?<![\w$.])" + v + r"\s*=(?!=)")
    return any(write.search(context.code[k]) for k in range(first_line, stop_line))


def _host_helper(context: _Context, f: str, arguments: str, x: str) -> bool:
    if context.index is None:
        return False
    defs = context.index.defs(context.language, f)
    if len(defs) != 1 or defs[0][0] != context.path:
        return False
    _c, _start_index, params, body = defs[0]
    args = [a.strip() for a in _arguments("(" + arguments + ")")]
    if len(args) != len(params) or x not in args:
        return False
    p = params[args.index(x)]
    if any(_reassigns(l, p) for l in body[1:]):
        return False
    lines = [l for l in body[1:] if l.strip()]
    return_value = next((k for k, l in enumerate(lines) if re.match(r"\s*return\b", l)), None)
    if return_value is None or any(re.search(r"\breturn\b", l) for l in lines[return_value + 1:]):
        return False
    text = " ".join(l.strip() for l in lines[return_value:]).strip()
    text = re.sub(r"^return\s+", "", text).rstrip(";").strip().rstrip("}").strip().rstrip(";").strip()
    text = _balanced_parentheses(text) or ""
    if not text or _top_has(text, ("||", " or ")):
        return False
    return any(_checks_host(context, part.strip(), p, lines[:return_value]) for part in _top_parts(text, ("&&", " and ")))


_ORIGIN_LITERAL = re.compile(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?(?:/[^\s\"'?#{}\\]{0,200})?")
_BASE_E_SLASH = (  # (?P<b>BASE) immediately followed by a literal "/" (P6a)
    re.compile(r"^\s*[fF][\"'](?:\{(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\}/)"),  # G-E: `self.base` / `cfg.base`
    re.compile(r"^\s*\x60\$\{(?P<b>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?)\}/"),
    re.compile(r"^\s*&?(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*\+\s*[\"']/"),  # item 5: Go `pkg.Name`
    re.compile(r"^\s*&?format!\(\s*\"\{(?P<b>[A-Za-z_]\w*)\}/"),
    re.compile(r"^\s*&?format!\(\s*\"\{\}/[^\"\n]*\"\s*,\s*&?(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*[,)]"),
    re.compile(r"^\s*fmt\.Sprintf\(\s*\"%s/[^\"\n]*\"\s*,\s*(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*[,)]"),
)

_METHODS_URI = frozenset({"path", "pathSegment", "queryParam", "queryParams", "build"})


def _uri_relative(context: _Context, call: str, argument: str) -> bool:
    """P6b: Spring `.uri(b -> b.path("/x").queryParam("k", v).build())` (only path/pathSegment/queryParam/queryParams/
    build) on a client of a file that configures `.baseUrl(..)`: the URI builder only adds a path and a query."""
    if context.language != "java" or not re.match(r"\.\s*uri\(", call):
        return False
    if not any(".baseUrl(" in l for l in context.code) and not (context.index is not None and any(
            context.index.files[c][0] == "java" and any(".baseUrl(" in l for l in context.index.code(c))
            for c in sorted(context.index.with_word("baseUrl")))):
        return False  # the client's base URL is configured in this file or (bean config) another analysed Java file
    m = re.fullmatch(r"\s*(\w+)\s*->\s*\1\s*((?:\.\s*\w+\s*\((?:[^()\n]|\([^()\n]*\)){0,200}\)\s*){1,20})", argument)
    if not m:
        return False
    methods = re.findall(r"\.\s*(\w+)\s*\(", _blind(m.group(2)))
    return bool(methods) and methods[-1] == "build" and all(x in _METHODS_URI for x in methods)


def _origin_fixed(sinks, context: _Context, i: int) -> bool:
    """P6a: every sink call on the line takes as URL `BASE + "/" + ...` (f-string, template, concat, format!,
    Sprintf), where BASE is a proven literal constant `scheme://host[:port][/path]` not shadowed: the authority is
    fixed whatever data follows the "/"."""
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        rest = logic[m.start():]
        if "(" not in rest:
            return False
        argument = _first_argument(rest)
        if _uri_relative(context, rest, argument):
            continue
        if context.lens.id in _LENSES_P4:  # G-E: an inline operator-config base (`current_app.config["X"]`, `settings.X`)
            read = _BASE_CONFIG_INLINE.search(argument)  # cycle 9: not a key written from request data
            if read and _READ_CONFIG.search(_without_config(read.group(0), context, i)) is None:
                argument = _BASE_CONFIG_INLINE.sub(_BASE_CONFIG, argument, count=1)
        base = next((b.group("b") for b in (f.match(argument) for f in _BASE_E_SLASH) if b), None)
        if base == _BASE_CONFIG:
            continue
        if base is None or _shadowed_until(context, base, i):
            return False
        if _config_base(context, base):
            continue
        value = _value_literal(context, base)
        if value is None or not _ORIGIN_LITERAL.fullmatch(value):
            return False
    return True
