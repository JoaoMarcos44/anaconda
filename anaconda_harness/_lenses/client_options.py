"""Resolver, connection, parser and options checks."""
from __future__ import annotations

import re

from .patterns import _IF_SIMPLE
from .redirects import _datasets, _without_parentheses_external
from .scopes import _Context, _disjoint, _reassigns
from .syntax import _arguments, _call_end, _end_grouping, _end_keys, _parameters, _without_texts
from .url_origins import (
    _g3_bindings, _g3_c1_line, _g3_c8_line, _g3_guards, _g3_if_that_exits, _g3_integer, _g3_memo,
    _g3_memo_selection, _g3_mutators, _g3_negation, _g3_parsed, _g3_rhs, _g3_scope, _g3_spend, _g3_statement,
    _g3_unique,
)

# ---------------------------------------------------------------- C4: resolve, check all addresses, pin

_G3_RESOLVE = {
    "python": re.compile(r"\bsocket\.getaddrinfo\(|\bgetaddrinfo\("),
    "rust": re.compile(r"\.to_socket_addrs\(\)|\blookup_host\("),
    "go": re.compile(r"\bnet\.(?:LookupIP|LookupNetIP|LookupHost)\(|\.Lookup(?:IP|NetIP|IPAddr|Host)\("),
}


def _g3_predicate_py(context: _Context, expr: str, var: str) -> bool:
    """Python predicate over loop variable `var`: `<..var..>.is_global`, or a same-file function returning it."""
    e = expr.strip()
    if re.fullmatch(r"(?:ipaddress\.ip_address\(\s*)?" + re.escape(var) + r"(?:\[[^\]\n]*\])*\s*\)?\.is_global", e):
        return True
    m = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(\s*" + re.escape(var) + r"\s*\)", e)
    if not m or context.index is None:
        return False
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == m.group("f")]
    if len(defs) != 1:
        return False
    body = [l.strip() for l in context.code[defs[0][0] + 1:defs[0][1] + 1] if l.strip() and not l.strip().startswith("#")]
    return len(body) == 1 and re.fullmatch(r"return\s+(?:ipaddress\.ip_address\(\s*\w+\s*\)|\w+)\.is_global", body[0]) is not None


def _g3_predicate_rust(context: _Context, body: str) -> bool:
    """Rust predicate: a closure body calling a same-file fn (or inline) covering private, loopback, link-local and
    unspecified, plus IPv6 handling."""
    text = body
    f = re.search(r"(?<![\w.:])(?P<f>[a-z_]\w*)\(", body)
    if f and context.index is not None:
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == f.group("f")]
        if len(defs) == 1:
            text += "\n".join(context.code[defs[0][0]:defs[0][1] + 1])
    return all(re.search(p, text) for p in (r"\.is_private\(\)", r"\.is_loopback\(\)", r"\.is_link_local\(\)",
                                               r"\.is_unspecified\(\)", r"to_ipv4_mapped|to_canonical|0xfc00|0xfe80"))


def _g3_all_ok(context: _Context, clause: str, a: str) -> bool:
    """The clause holds when NOT every address of `a` passes a recognized predicate (`not all(..)`, `!a.iter().all(..)`)."""
    c, neg = _g3_negation(clause)
    if not neg:
        return False
    v = re.escape(a)
    if context.language == "python":
        m = re.fullmatch(r"all\(\s*(?P<p>.+?)\s+for\s+(?P<x>[A-Za-z_]\w*)\s+in\s+" + v + r"\s*\)", c, re.S)
        return bool(m) and _g3_predicate_py(context, m.group("p"), m.group("x"))
    if context.language == "rust":
        m = re.fullmatch(v + r"\.iter\(\)\.all\(\s*\|\s*&?(?P<x>[a-z_]\w*)\s*\|\s*(?P<p>.+)\)", c, re.S)
        return bool(m) and re.search(r"(?<![\w$])" + re.escape(m.group("x")) + r"\b", m.group("p")) is not None \
            and _g3_predicate_rust(context, m.group("p"))
    return False


def _g3_resolved(context: _Context, a: str, i: int) -> bool:
    """`a` is bound once (before line i) to a resolution, or to a comprehension over a name bound to one."""
    u = _g3_unique(context, a, i)
    rx = _G3_RESOLVE.get(context.language)
    if not u or rx is None:
        return False
    if rx.search(u[1]):
        return True
    m = re.fullmatch(r"\[.+\s+for\s+\w+\s+in\s+(?P<r>[A-Za-z_]\w*)\s*\]", u[1], re.S) if context.language == "python" else None
    v = _g3_unique(context, m.group("r"), u[0]) if m else None
    return bool(v) and rx.search(v[1]) is not None


def _g3_verified(context: _Context, a: str, i: int) -> bool:
    """C4 rules 1-2: `a` holds resolved addresses and an exiting `if` dominating line i rejects unless all pass."""
    def calculate():
        u = _g3_unique(context, a, i)
        if not u or not _g3_resolved(context, a, i):
            return False
        return any(_g3_all_ok(context, d, a) for _, c in _g3_guards(context, u[0], i)
                   for d in _disjoint(c, context.language))
    return _g3_memo(context, ("c4_ver", a, i), calculate)


def _g3_resolve_helper(context: _Context, name: str) -> bool:
    """Python: same-file helper (one definition) whose every return is the checked list or a projection of it
    (`[str(x) for x in A]`, `sorted(A)`, `list(A)`, `A`)."""
    def calculate():
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        if len(defs) != 1 or any(_reassigns(l, name) for l in context.code):
            return False
        start_index, end = defs[0]
        returns = [(j, l.strip()[len("return"):].strip()) for j, l in enumerate(context.code[start_index:end + 1], start_index)
                    if re.match(r"\s*return\b", l)]
        if not returns:
            return False
        for j, e in returns:
            m = re.fullmatch(r"\[\s*(?:str\()?\s*(?P<x>\w+)\s*\)?\s+for\s+(?P=x)\s+in\s+(?P<a>\w+)\s*\]|"
                             r"(?:sorted|list|tuple)\(\s*(?P<b>\w+)\s*\)|(?P<c>\w+)", e)
            a = m and (m.group("a") or m.group("b") or m.group("c"))
            if not a or not _g3_verified(context, a, j):
                return False
        return True
    return _g3_memo(context, ("c4_aj", name), calculate)


def _g3_pinned(context: _Context, e: str, i: int, level: int = 0) -> bool:
    """C4 rule 4: `e` is an element of a checked address list (`A[k]`, `sorted(A)[k]`, `next(iter(A))`, Rust
    `&A[k]`/`&A[..]`/`A.as_slice()`), a helper result as such, or a local name bound once to one."""
    x = re.sub(r"^\s*&\s*\*?\s*", "", e.strip())
    m = re.fullmatch(r"(?:sorted\(\s*(?P<s>.+?)\s*\)|(?P<a>[A-Za-z_]\w*(?:\([^()]*\))?))\s*\[\s*(?:\d+|\.\.)?\s*\]|"
                     r"next\(\s*iter\(\s*(?P<n>.+?)\s*\)\s*\)|(?P<r>[A-Za-z_]\w*)\.as_slice\(\)|(?P<v>[A-Za-z_]\w*)", x)
    if not m:
        return False
    target = m.group("s") or m.group("a") or m.group("n") or m.group("r")
    if target:
        f = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(.*\)", target)
        if f and context.language == "python":
            return _g3_resolve_helper(context, f.group("f"))
        return re.fullmatch(r"[A-Za-z_]\w*", target) is not None and _g3_verified(context, target, i)
    v = m.group("v")
    if context.language == "rust" and level == 0 and e.strip().startswith("&") and _g3_verified(context, v, i):
        return True  # &A: every address of A is checked (connect tries them in order)
    u = _g3_unique(context, v, i)
    return level == 0 and bool(u) and _g3_pinned(context, u[1], u[0], 1)


def _g3_c4_line(sinks, context: _Context, i: int) -> bool:
    """C4 at line i: every sink connects to a pinned checked address (Python socket/HTTP(S)Connection/urllib3 pool
    with redirects off; Rust TcpStream::connect[_timeout])."""
    def calculate():
        logic, lang = context.logical[i][0], context.language
        findings = [m for p in sinks for m in p.finditer(logic)]
        if not findings or lang not in ("python", "rust"):
            return False
        for m in findings:
            rest = logic[m.start():]
            if "(" not in rest:
                return False
            args = [a.strip() for a in _arguments(rest)]
            call = rest[:rest.find("(")]
            if lang == "rust":
                if not re.match(r"(?:std::net::)?TcpStream::connect(?:_timeout)?$", call.strip()) or not args \
                        or not _g3_pinned(context, args[0], i):
                    return False
                continue
            if re.search(r"create_connection$", call.strip()):
                tuple_value = re.fullmatch(r"\(\s*(?P<h>[^,()]+(?:\([^()]*\))?(?:\[[^\]]*\])?)\s*,.*\)", args[0] if args else "", re.S)
                if not tuple_value or not _g3_pinned(context, tuple_value.group("h"), i):
                    return False
                continue
            if re.search(r"HTTPS?Connection$", call.strip()):
                if not args or not _g3_pinned(context, args[0], i):
                    return False
                continue
            k = re.fullmatch(r"(?:self\.)?(?P<k>[A-Za-z_]\w*)\.(?:request|urlopen)", call.strip())
            u = _g3_unique(context, k.group("k"), i) if k else None
            pool = re.fullmatch(r"(?:urllib3\.)?(?:connectionpool\.)?HTTPS?ConnectionPool\((?P<a>.*)\)", u[1], re.S) if u else None
            if not pool:
                return False
            pargs = [a.strip() for a in _arguments(u[1][u[1].find("("):])]
            if not pargs or "=" in pargs[0] or not _g3_pinned(context, pargs[0], u[0]):
                return False
            if not (any(re.fullmatch(r"retries\s*=\s*False", a) for a in pargs)
                    or any(re.fullmatch(r"redirect\s*=\s*False", a) for a in args)):
                return False
        return True
    return _g3_memo(context, ("c4", i), calculate)


# ---------------------------------------------------------------- C5: connect-time IP validation hook (Go)

def _g3_go_block(context: _Context, name: str) -> str | None:
    """Text of the single binding of Go name `name` in the file (composite literal joined), or None."""
    bindings = _g3_bindings(context, name, 0, len(context.code) - 1)
    if len(bindings) != 1 or context.index is None or _g3_mutators(context, name)[1] - {context.path}:
        return None
    return _g3_rhs(context, name, bindings[0])


def _g3_control_go(context: _Context, name: str) -> bool:
    """C5 rule 3: same-file func `name` parses its address and returns an error when the ip is nil or loopback,
    private, link-local unicast or unspecified (no earlier `return nil`)."""
    def calculate():
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        if len(defs) != 1:
            return False
        start_index, end = defs[0]
        body = "\n".join(context.code[start_index:end + 1])
        if not re.search(r"net\.SplitHostPort\(|netip\.ParseAddrPort\(", body):
            return False
        for h in range(start_index + 1, end):
            r = _g3_if_that_exits(context, h)
            if r is None:
                if re.match(r"\s*return\s+nil\b", context.code[h]):
                    return False
                continue
            body_if = " ".join(context.code[h:r[1] + 1])
            if not re.search(r"\breturn\s+(?:errors\.New|fmt\.Errorf)\(", body_if):
                continue
            ds = _disjoint(r[0], "go")
            ip = next((m.group(1) for d in ds for m in [re.fullmatch(r"(\w+)\s*==\s*nil", d.strip())] if m and m.group(1) != "err"), None)
            if ip is None and not any(re.fullmatch(r"!\s*(\w+)\.IsValid\(\)", d.strip()) for d in ds):
                continue
            ip = ip or next(m.group(1) for d in ds for m in [re.fullmatch(r"!\s*(\w+)\.IsValid\(\)", d.strip())] if m)
            if all(any(re.fullmatch(re.escape(ip) + r"\." + f + r"\(\)", d.strip()) for d in ds)
                   for f in ("IsLoopback", "IsPrivate", "IsLinkLocalUnicast", "IsUnspecified")):
                return True
            return False
        return False
    return _g3_memo(context, ("c5_ctl", name), calculate)


def _g3_client_go(context: _Context, name: str) -> bool:
    """C5 rules 1-2: Go client `name` (single binding) is `&http.Client{.. Transport: &http.Transport{DialContext:
    (&net.Dialer{.. Control: F}).DialContext ..}}` (Transport/Dialer possibly through one named binding each), with no
    Proxy other than nil."""
    def calculate():
        rhs = _g3_go_block(context, name)
        if not rhs or not re.match(r"&?http\.Client\s*\{", rhs):
            return False
        tr = re.search(r"\bTransport\s*:\s*(?P<t>&?http\.Transport\s*\{|[A-Za-z_]\w*\s*[,}])", rhs)
        if not tr:
            return False
        transport = rhs[tr.start("t"):] if "{" in tr.group("t") else _g3_go_block(context, tr.group("t").rstrip(",} "))
        if not transport or not re.match(r"&?http\.Transport\s*\{", transport):
            return False
        a = transport.find("{")
        transport = transport[:a + _end_grouping(transport[a:])]
        proxy = re.search(r"\bProxy\s*:\s*(?P<p>[^,}]+)", transport)
        if proxy and proxy.group("p").strip() != "nil":
            return False
        dial = re.search(r"\bDialContext\s*:\s*(?:\(\s*&?net\.Dialer\s*(?P<d>\{.*?\})\s*\)|(?P<v>[A-Za-z_]\w*))\.DialContext\b",
                         transport, re.S)
        if not dial or re.search(r"\bDial\s*:|DialTLS", transport):
            return False
        dialer = dial.group("d")
        if dialer is None:
            d = _g3_go_block(context, dial.group("v"))
            dialer = d if d and re.match(r"&?net\.Dialer\s*\{", d) else None
        ctl = re.search(r"\bControl(?:Context)?\s*:\s*(?P<f>[A-Za-z_]\w*)\s*[,}]", dialer or "")
        return bool(ctl) and _g3_control_go(context, ctl.group("f"))
    return _g3_memo(context, ("c5_cli", name), calculate)


def _g3_def_ts(context: _Context, name: str) -> str | None:
    """Text of the only same-file TS definition of `name` (function or const arrow), or None."""
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
    if len(defs) != 1 or len(_g3_bindings(context, name, 0, len(context.code) - 1)) > 1:
        return None
    a, b = defs[0]
    if re.match(r"\s*(?:export\s+)?const\s+" + re.escape(name) + r"\b[^{]*=>[^{]*;\s*$", context.code[a]):
        b = a  # one-line arrow: its body ends on its own line
    return "\n".join(context.code[a:b + 1])


def _g3_predicate_ts(context: _Context, expr: str, var: str) -> bool:
    """TS address predicate over `var`: a same-file function recognized by body (ipaddr.js `range() === "unicast"`,
    or private + loopback + link-local checks) applied to `var` / `var.address`."""
    m = re.fullmatch(r"(?P<f>[A-Za-z_$][\w$]*)\(\s*" + re.escape(var) + r"(?:\.address)?\s*\)", expr.strip())
    body = _g3_def_ts(context, m.group("f")) if m else None
    if not body:
        return False
    return re.search(r"\.range\(\)\s*===?\s*[\"']unicast[\"']", body) is not None or all(
        re.search(p, body, re.I) for p in (r"private", r"loopback", r"link-?local"))


def _g3_lookup_ts(context: _Context, name: str) -> bool:
    """C5 (TS) rule 2: same-file lookup `name` calls `dns.lookup(h, {all: true}, ..)` and fails (returns the callback
    with an Error) unless `.every(pred)` holds over the addresses."""
    def calculate():
        body = _g3_def_ts(context, name)
        if not body or not re.search(r"\bdns\.(?:promises\.)?lookup\([^;]*?\ball\s*:\s*true\b", body, re.S) \
                or re.search(r"\.some\(", body):
            return False
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        for h in range(defs[0][0], defs[0][1] + 1):
            r = _g3_if_that_exits(context, h) if _IF_SIMPLE.match(context.code[h]) else None
            if not r or "new Error(" not in " ".join(context.code[h:r[1] + 1]):
                continue
            for d in _disjoint(r[0], "typescript"):
                c, neg = _g3_negation(d)
                e = re.fullmatch(r"[\w$.]+\.every\(\s*\(?\s*(?P<x>[A-Za-z_$][\w$]*)\s*(?::[^)=]*)?\)?\s*=>\s*(?P<p>.+)\)", c, re.S)
                if neg and e and _g3_predicate_ts(context, e.group("p"), e.group("x")):
                    return True
        return False
    return _g3_memo(context, ("c5_ts_lookup", name), calculate)


def _g3_literal_ip_ts(context: _Context, u: str, i: int) -> bool:
    """C5 (TS) rule 3: `u` is a local `new URL(..)` and an exiting `if` dominating line i rejects an IP-literal host
    that fails the predicate (`net.isIP(H) && !pred(H)`, H = u.hostname or a local alias of it)."""
    j = _g3_parsed(context, u, i)
    if j is None:
        return False
    for h, cond in _g3_guards(context, j, i):
        for d in _disjoint(cond, "typescript"):
            parts = _datasets(_without_parentheses_external(d), "typescript")
            if len(parts) != 2:
                continue
            ip = re.fullmatch(r"(?:net\.)?isIP(?:v4|v6)?\(\s*(?P<h>[^()]+?)\s*\)", parts[0].strip())
            c, neg = _g3_negation(parts[1])
            if not ip or not neg or not _g3_predicate_ts(context, c, ip.group("h")):
                continue
            hh = ip.group("h")
            target = hh if re.fullmatch(re.escape(u) + r"\.hostname", hh) else None
            host_alias = _g3_unique(context, hh, h) if target is None and re.fullmatch(r"[A-Za-z_$][\w$]*", hh) else None
            if target or host_alias and re.fullmatch(re.escape(u) + r"\.hostname(?:\.replace\([^()]*\))?", host_alias[1]):
                return True
    return False


def _g3_c5_ts(sinks, context: _Context, i: int) -> bool:
    """C5 at line i (TS/Node): every sink is core `http(s).get/request(U, {lookup: F | agent: A})` with F proven by
    `_g3_lookup_ts` (directly or through `A = new http(s).Agent({lookup: F})`), and U's IP literals rejected first."""
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        call = re.search(r"(?<![\w$.])https?\.(?:get|request)\($", logic[:m.end()])
        if call is None and logic[m.start()] == ".":
            call = re.search(r"(?<![\w$.])https?$", logic[:m.start()])
        if call is None:
            return False
        rest = logic[call.start():]
        args = [a.strip() for a in _arguments(rest)]
        opts = next((a for a in args[1:] if a.startswith("{")), None)
        if not args or opts is None or not re.fullmatch(r"[A-Za-z_$][\w$]*", args[0]):
            return False
        f = re.search(r"(?<![\w$])lookup\s*:\s*(?P<f>[A-Za-z_$][\w$]*)", opts)
        if f is None:
            a = re.search(r"(?<![\w$])agent\s*:\s*(?P<a>[A-Za-z_$][\w$]*)", opts)
            agent_def = _g3_def_agent(context, a.group("a")) if a else None
            f = re.search(r"(?<![\w$])lookup\s*:\s*(?P<f>[A-Za-z_$][\w$]*)", agent_def or "")
        if not f or not _g3_lookup_ts(context, f.group("f")) or not _g3_literal_ip_ts(context, args[0], i):
            return False
    return True


def _g3_def_agent(context: _Context, name: str) -> str | None:
    """Options text of `const nome = new http(s).Agent({..})` bound once in the file."""
    bindings = _g3_bindings(context, name, 0, len(context.code) - 1)
    rhs = _g3_rhs(context, name, bindings[0]) if len(bindings) == 1 else None
    m = re.fullmatch(r"new\s+https?\.Agent\(\s*(?P<o>\{.*\})\s*\)", rhs or "", re.S)
    return m.group("o") if m else None


def _g3_c5_line(sinks, context: _Context, i: int) -> bool:
    """C5 at line i (Go): every sink is a method call on a hooked client, or the `http.NewRequest` binding of a request
    only ever sent through such a client."""
    if context.language == "typescript":
        return _g3_memo(context, ("c5_ts", i), lambda: _g3_c5_ts(sinks, context, i))
    if context.language != "go":
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        call = re.match(r"(?P<k>[A-Za-z_]\w*)\.(?:Get|Post|Head|PostForm|Do)\(", logic[m.start():])
        if call:
            if not _g3_client_go(context, call.group("k")):
                return False
            continue
        req = re.match(r"^\s*(?P<r>[A-Za-z_]\w*)\s*,\s*\w+\s*:?=\s*http\.NewRequest(?:WithContext)?\(", logic)
        if not req:
            return False
        start_index, end, own = _g3_scope(context, i)
        usage = re.compile(r"(?<![\w$.])" + re.escape(req.group("r")) + r"\b")
        sends = [k for k in range(i + 1, end + 1) if usage.search(_without_texts(context.code[k]))]
        if not own or not sends or not all(
                re.search(r"(?<![\w$.])(?P<k>[A-Za-z_]\w*)\.Do\(\s*" + re.escape(req.group("r")) + r"\s*\)", context.code[k])
                and _g3_client_go(context, re.search(r"(?<![\w$.])(?P<k>[A-Za-z_]\w*)\.Do\(", context.code[k]).group("k"))
                or re.match(r"\s*" + re.escape(req.group("r")) + r"\.Header\.(?:Set|Add)\(", context.code[k])
                for k in sends):
            return False
    return True


# ---------------------------------------------------------------- C9: custom XML entity resolver without I/O

_G3_IO = {
    "rust": re.compile(r"\bstd::fs\b|\bfs::|\bFile::open\b|\bread_to_string\b|\binclude_(?:str|bytes)!|\breqwest\b|"
                       r"\bureq\b|\bTcpStream\b|\bUdpSocket\b|\bCommand::|\bstd::process\b|\bhyper::|\bsurf::|\bisahc\b|"
                       r"\battohttpc\b|\bcurl::|\bOpenOptions\b"),
}


def _g3_impl_rust(context: _Context, kind: str) -> str | None:
    """Text of the only `impl EntityResolver for tipo` block in the analysed files (plus the bodies of same-file fns it
    calls, one level), or None. Computed once per selection."""
    return _g3_memo_selection(context, ("impl", kind), lambda: _g3_impl_rust_calc(context, kind))


def _g3_impl_rust_calc(context: _Context, kind: str) -> str | None:
    blocks = []
    for c in sorted(context.index.with_word(kind)):
        if context.index.files[c][0] != "rust":
            continue
        code = context.index.code(c)
        _g3_spend(context, code)
        for j, l in enumerate(code):
            if re.match(r"\s*impl(?:<[^>\n]*>)?\s+(?:quick_xml::de::)?EntityResolver\s+for\s+" + re.escape(kind) + r"\b", l):
                end = _end_keys(code, j)
                text = "\n".join(code[j:end + 1])
                for f in set(re.findall(r"(?:self\.|Self::|(?<![\w.:]))([a-z_]\w*)\s*\(", text)):
                    for n, a, b in context.index.functions(c):
                        if n == f and not (j <= a <= end):
                            text += "\n" + "\n".join(code[a:b + 1])
                blocks.append(text)
    return blocks[0] if len(blocks) == 1 else None


def _g3_c9_line(sinks, context: _Context, i: int) -> bool:
    """C9 at line i (Rust quick-xml): every `from_{str,reader}_with_resolver(.., R)` / `.with_resolver(R)` passes a
    resolver whose type's `impl EntityResolver` (in the analysed files) does no file, network or process I/O."""
    if context.language != "rust":
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    uses = list(re.finditer(r"(?:from_str_with_resolver|from_reader_with_resolver|with_resolver)\(", logic))
    if not findings or not uses or any(not any(u.start() <= m.start() < u.end() or m.start() <= u.start() < m.end()
                                              for u in uses) for m in findings):
        return False
    for u in uses:
        args = [a.strip() for a in _arguments(logic[u.end() - 1:])]
        r = args[-1] if args else ""
        t = re.fullmatch(r"&?(?:mut\s+)?(?P<t>[A-Z]\w*)(?:::(?:default|new)\([^()]*\)|\s*\{[^{}]*\})?", r)
        if not t:
            v = _g3_unique(context, re.sub(r"^&\s*(?:mut\s+)?", "", r), i)
            t = re.fullmatch(r"(?P<t>[A-Z]\w*)(?:::(?:default|new)\([^()]*\)|\s*\{[^{}]*\})?", v[1]) if v else None
        block = _g3_impl_rust(context, t.group("t")) if t else None
        if block is None or _G3_IO["rust"].search(block):
            return False
    return True


# ---------------------------------------------------------------- C7: option-object merge order (TS)

_G3_DANGEROUS = {"noent": "true", "dtdload": "true", "nonet": "false", "dtdvalid": "true"}


def _g3_object_base(context: _Context, code: list[str], name: str, keys: set[str]) -> bool:
    """File-level `const nome = { .. }` literal, bound once, never mutated, setting every key of `keys` safe."""
    bindings = [j for j, l in enumerate(code) if _reassigns(l, name)]
    if len(bindings) != 1 or not re.match(r"\s*(?:export\s+)?const\s+" + re.escape(name) + r"\b", code[bindings[0]]):
        return False
    text, _ = _g3_statement(code, bindings[0])
    m = re.search(r"=\s*(?:Object\.freeze\(\s*)?(?P<o>\{.*\})", text, re.S)
    if not m or re.search(r"\.\.\.", m.group("o")):
        return False
    n = re.escape(name)
    if any(re.search(r"(?<![\w$.])" + n + r"\s*(?:\.\s*\w+|\[[^\]\n]*\])\s*=(?!=)|Object\.assign\(\s*" + n + r"\b", l)
           for l in code):
        return False
    return all(re.search(r"(?<![\w$])" + k + r"\s*:\s*" + ("false" if v == "true" else "true") + r"\b", m.group("o"))
               for k, v in _G3_DANGEROUS.items() if k in keys)


def _g3_merge_safe(context: _Context, code: list[str], k: str, start_index: int, end: int, keys: set[str]) -> bool:
    """Inside G (lines ini..fim) parameter k reaches a libxmljs parse only as `...k` followed in the same options object
    by `...BASE` (safe constant) or explicit safe keys, or `Object.assign({}, k, BASE)`; no other use of k."""
    body = "\n".join(code[start_index + 1:end + 1])
    uses = [u for u in re.finditer(r"(?<![\w$])" + re.escape(k) + r"\b", body)
            if body[max(0, u.start() - 3):u.start()] == "..." or not body[:u.start()].endswith(".")]
    if not uses:
        return False
    ok = 0
    for parse in re.finditer(r"\b(?:libxmljs2?\.)?(?:parseXml|parseXmlString|parseXmlAsync|parseHtml)\(", body):
        args = _arguments(body[parse.end() - 1:])
        if len(args) != 2:
            continue
        o = args[1].strip()
        spread = re.fullmatch(r"\{(?P<i>.*)\}", o, re.S)
        if spread:
            items = [x.strip() for x in _arguments("(" + spread.group("i") + ")") if x.strip()]
        else:
            a = re.fullmatch(r"Object\.assign\((?P<i>.*)\)", o, re.S)
            if not a:
                continue
            items = ["..." + x.strip() for x in _arguments("(" + a.group("i") + ")")]
            if not items or items[0] != "...{}":
                continue
            items = items[1:]
        if ("..." + k) not in items:
            continue
        after = items[items.index("..." + k) + 1:]
        protected = set()
        for x in after:
            b = re.fullmatch(r"\.\.\.(?P<b>[A-Za-z_$][\w$]*)", x)
            if b and _g3_object_base(context, code, b.group("b"), keys):
                protected |= keys
            kv = re.fullmatch(r"(?P<c>\w+)\s*:\s*(?P<v>true|false)", x)
            if kv and kv.group("c") in _G3_DANGEROUS and kv.group("v") != _G3_DANGEROUS[kv.group("c")]:
                protected.add(kv.group("c"))
            if kv and kv.group("c") in _G3_DANGEROUS and kv.group("v") == _G3_DANGEROUS[kv.group("c")]:
                protected.discard(kv.group("c"))
        if not keys <= protected:
            return False
        ok += 1
    return ok > 0 and ok == len(uses)


def _g3_c7_line(sinks, context: _Context, i: int) -> bool:
    """C7 at line i (TS): every sink is a dangerous option literal inside an object passed as argument k to a function
    G of the analysed files (one definition) that merges k under a safe constant (`_g3_merge_safe`)."""
    if context.language != "typescript" or context.index is None:
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    call = re.search(r"(?<![\w$.])(?P<g>[A-Za-z_$][\w$]*)\(", logic)
    if not findings or not call:
        return False
    for call in re.finditer(r"(?<![\w$.])(?P<g>[A-Za-z_$][\w$]*)\(", logic):
        end = call.start() + _call_end(logic[call.start():])
        inside = [m for m in findings if call.end() <= m.start() < end]
        if len(inside) != len(findings):
            continue
        args = _arguments(logic[call.end() - 1:end])
        pos = next((n for n, a in enumerate(args) if all(re.search(re.escape(m.group(0)), a) for m in findings)
                    and re.fullmatch(r"\s*\{[^{}]*\}\s*", a)), None)
        if pos is None:
            return False
        keys = {c for c, v in _G3_DANGEROUS.items() if re.search(r"(?<![\w$])" + c + r"\s*:\s*" + v + r"\b", args[pos])}
        if re.search(r"\.\.\.|\b(?!(?:noent|dtdload|nonet|dtdvalid|noblanks|nocdata|recover|huge|nowarning|noerror|"
                     r"baseUrl|encoding|dtdattr|doctype|implied|nonsclean|nsclean|nobasefix|ignore_enc|xinclude|"
                     r"noxincnode|compact|old10|nodict|oldsax|cdata|pedantic)\s*:)\w+\s*:", args[pos]):
            return False
        g = call.group("g")
        return _g3_memo_selection(context, ("c7", g, pos, frozenset(keys)), lambda: _g3_c7_function(context, g, pos, keys))
    return False


def _g3_c7_function(context: _Context, g: str, pos: int, keys: set[str]) -> bool:
    """The only TS definition of `g` in the analysed files merges its parameter `pos` safely (once per selection)."""
    defs = []
    for c in sorted(context.index.with_word(g)):
        if context.index.files[c][0] != "typescript":
            continue
        code = context.index.code(c)
        _g3_spend(context, code)
        defs += [(code, a, b) for n, a, b in context.index.functions(c) if n == g]
    if len(defs) != 1:
        return False
    code, a, b = defs[0]
    params = _parameters("typescript", code, a, g)
    return len(params) > pos and _g3_merge_safe(context, code, params[pos], a, b, keys)


# ---------------------------------------------------------------- G3 hook

# Trigger tokens per class: every group needs one of its substrings in the file, else the class never runs (no
# whole-file scan, no charge). C7's sink file holds the dangerous option literal; the merge may live in a helper file.
_G3_TRIGGERS = {
    "c1": (("urlsplit(", "urlparse(", "URI(", "URI.create(", "URL(", "url.Parse", "Url::parse("),
           (".hostname", ".getHost(", ".Hostname(", ".host_str(", ".host")),
    "c8": ((".join(", "new URL(", "urljoin(", ".resolve("), ("origin", "netloc", "getHost", "urlsplit(", "urlparse(")),
    "c4": (("getaddrinfo(", "to_socket_addrs(", "lookup_host(", "LookupIP", "LookupNetIP", "LookupHost", "dns.lookup",
            "getAllByName"),),
    "c5": (("Control", "lookup"),),
    "c9": (("esolver",),),
    "c7": (("noent", "dtdload", "nonet", "dtdvalid"),),
}


def _g3_trigger(context: _Context, class_name: str) -> bool:
    """Cheap substring precheck of the class trigger tokens, once per file."""
    return _g3_memo(context, ("gatilho", class_name),
                    lambda: all(any(s in context.text for s in group) for group in _G3_TRIGGERS[class_name]))


def _g3_credit(sinks, context: _Context, i: int) -> bool:
    """G3 entry point (ssrf_xxe_redirect only): C1, C8, C4, C5, C9 or C7 clears the sink line i."""
    if context.lens is None or context.lens.id != "ssrf_xxe_redirect" or not _g3_integer(context):
        return False
    classes = (("c1", _g3_c1_line), ("c8", _g3_c8_line), ("c4", _g3_c4_line), ("c5", _g3_c5_line),
               ("c9", _g3_c9_line), ("c7", _g3_c7_line))
    return any(_g3_trigger(context, c) and f(sinks, context, i) for c, f in classes)
