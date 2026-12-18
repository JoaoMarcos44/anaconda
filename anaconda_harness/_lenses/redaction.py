"""Combine field observations and account for redaction."""
from __future__ import annotations

import re

from .catalog import Lens, Signal
from .field_types import _SEG_TRIGGER, _seg_base, _seg_leaks, _seg_s2, _seg_types
from .response_fields import (
    _seg_cache, _seg_caller, _seg_code, _seg_delete, _seg_matches, _seg_s1, _seg_s4, _seg_s5,
)
from .scopes import _Context
from .syntax import _call_end, _ordered, _without_texts


def _seg_signals(lens_: Lens, language: str, path: str, lines: list[str], index) -> list[Signal]:
    """C8 segredos structural sinks of one file (S1, S2, S4 inbound, S5): hard sink lines."""
    if lens_.id != "segredos" or language not in _SEG_TRIGGER:
        return []
    if index is not None:
        index.spend(len(lines) // 8 + 1)
    if not _SEG_TRIGGER[language].search("\n".join(lines)):
        return []
    code = _seg_code(index, path, language, lines)
    if index is not None:
        index.spend(4 * (len(code) // 8 + 1))  # four whole-file passes
    types, funcs = _seg_types(index, language, path, lines) if language in ("java", "go", "python", "rust") \
        else ({}, {})
    cache = _seg_cache(index)
    if ("vazantes", language) not in cache:  # some analysed type can print a plain secret at all
        cache[("vazantes", language)] = any(_seg_leaks(language, types, n, f, p) for n in types
                                             for f in ("repr", "dump") for p in (False, True))
    lines_sink = _seg_s1(language, code) | _seg_s4(language, code, types) | _seg_s5(language, code)
    if cache[("vazantes", language)]:
        lines_sink |= _seg_s2(language, code, types, funcs, index)
    return [Signal(path, k + 1, "sink") for k in sorted(lines_sink)]


def _seg_merge(findings: list[Signal], hard: set[int], new: list[Signal]) -> tuple[list[Signal], set[int]]:
    known_lines = {s.line for s in findings if s.role == "sink"}
    return _ordered(findings + [s for s in new if s.line not in known_lines]), hard | {s.line for s in new}


# Credits
_SEG_AUTH = r"(?:(?:proxy-)?authorization|x-api-key|api-key|x-[\w-]{1,40}-token)"
_SEG_PY_HEADERS = re.compile(r"\bheaders\s*=\s*\{|\.headers\.update\(\s*\{|\bheaders\s*=\s*dict\(")
_SEG_PY_AUTH_ITEM = re.compile(
    r"(?i)[\"']" + _SEG_AUTH + r"[\"']\s*:\s*(?:[fF][\"'](?:bearer|basic|token)\s+\{[^{}\"'\n]{1,120}\}[\"']|"
    r"[\"'](?:bearer|basic|token) ?[\"']\s*\+\s*[\w.\[\]\"'()]{1,120}?(?=\s*[,}])|[\w.\[\]()]{1,120}?(?=\s*[,}]))")
_SEG_PY_AUTH_OTHERS = re.compile(
    r"(?i)\.headers\[\s*[\"']" + _SEG_AUTH + r"[\"']\s*\]\s*=\s*(?:[fF][\"'](?:bearer|basic|token)\s+\{[^{}\"'\n]{1,120}\}"
    r"[\"']|[\"'](?:bearer|basic|token) ?[\"']\s*\+\s*[\w.\[\]()]{1,120}|[\w.\[\]()]{1,120})|\bauth\s*=\s*\(\s*[\w.\"']+\s*,"
    r"\s*[\w.\[\]()]+\s*\)|\bHTTP(?:Basic|Digest)Auth\(\s*[\w.\"']+\s*,\s*[\w.\[\]()]+\s*\)")
_SEG_GO_AUTH = re.compile(r"(?i)\.Header\.(?:Set|Add)\(\s*\"" + _SEG_AUTH + r"\"\s*,\s*(?:\"(?:bearer|basic|token) ?\"\s*\+\s*)?"
                          r"[\w.()]{1,120}\s*\)|\.SetBasicAuth\(\s*[\w.()\"]+\s*,\s*[\w.()]+\s*\)")
_SEG_RS_AUTH = re.compile(
    r"\.bearer_auth\(\s*&?[\w.]+(?:\(\))?\s*\)|\.basic_auth\(\s*&?[\w.\"]+\s*,\s*(?:Some\(\s*&?[\w.]+(?:\(\))?\s*\)|None)\s*\)|"
    r"\.header\(\s*(?:(?:(?:reqwest::|http::)?header::)?AUTHORIZATION|\"(?i:authorization)\")\s*,\s*(?:format!\(\s*"
    r"\"(?i:bearer|basic|token) \{\w*\}\"\s*(?:,\s*&?[\w.]+(?:\(\))?\s*)?\)|&?[\w.]+(?:\(\))?)\s*\)")
_SEG_CONSUMERS = {
    "typescript": r"(?:(?<![\w$.])(?:session|cookieSession|cookieParser|expressjwt|expressJwt|createTransport|"
                  r"createConnection|createPool|createClient)|\bjwt\.(?:sign|verify)|\bmongoose\.connect|\bnew\s+"
                  r"(?:\w*Pool|\w*Client|Sequelize|Redis|\w*Strategy))\s*\(",
    "python": r"(?:\bcreate_engine|\bredis\.(?:Strict)?Redis|\bboto3\.(?:client|resource)|\bjwt\.(?:encode|decode)|"
              r"\bpsycopg2?\.connect|\bpymysql\.connect|\.login)\s*\(",
}
_SEG_CONSUMER = {k: re.compile(v + r"\s*$") for k, v in _SEG_CONSUMERS.items()}
_SEG_CONSUMER_IN = {k: re.compile(v) for k, v in _SEG_CONSUMERS.items()}
_SEG_PAR = re.compile(r"(?<![\w$.])(?P<k>[\w$]+|[\"'][\w$-]+[\"'])\s*[:=]\s*(?P<v>(?:this\.|self\.|[\w$]+\.)*[\w$]+"
                      r"(?:\(\s*\))?(?:\[[^\[\]\n]{1,60}\])?)(?=\s*(?:[,})]|$))")
_SEG_CHECKS = re.compile(r"(?i)(?:^|\.)(?:authenticate\w*|login|log_in|sign_?in|check_password|verify_password|"
                           r"check_credentials|verify_credentials|verify)$")
_SEG_GO_REQ = re.compile(r",\s*&?(?P<r>r|req|request)(?:\.(?:Header|Form|PostForm))?\s*\)")

_SEG_OPTIONS_CREDENTIAL = frozenset(("secret", "password", "pass", "passwd", "key", "privatekey", "passphrase",
                                    "clientsecret", "apikey", "awssecretaccesskey", "awssessiontoken", "senha", "segredo"))


def _seg_option_credential(key: str) -> bool:
    """R2: a known credential option of a consuming API (`secret`, `password`, `privateKey`, `apiKey`...)."""
    return re.sub(r"[_$-]", "", key).lower() in _SEG_OPTIONS_CREDENTIAL


def _seg_args_jwt(text: str, opens: int) -> int:
    """For `jwt.sign/verify/encode/decode(`: offset where argument index 2 starts (pairs before it are the payload
    or the key itself, never credited); the call end when there is no third argument."""
    end = opens + _call_end(text[opens:])
    level, commas = 0, 0
    for k in range(opens + 1, end):
        c = text[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif c == "," and level == 0:
            commas += 1
            if commas == 2:
                return k + 1
    return end


def _seg_deletes_pairs(text: str, start_index: int, end: int) -> str:
    """Erase the credential-option `key: value` pairs (non-literal value) at the top object level of texto[ini:fim]."""
    level, positions = 0, []
    for k in range(start_index, end):
        c = text[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        positions.append(level)
    for m in reversed(list(_SEG_PAR.finditer(text, start_index, end))):
        key = m.group("k").strip("\"'")
        if positions[m.start() - start_index] <= 1 and _seg_option_credential(key):
            text = _seg_delete(text, m.start(), m.end())
    return text


def _seg_consumer(context: _Context, i: int, t: str) -> str:
    """S8: an options object that is the direct argument of a secret-consuming API (session, jwt, pools, clients)."""
    pattern = _SEG_CONSUMER.get(context.language)
    if pattern is None:
        return t
    for m in list(_SEG_CONSUMER_IN[context.language].finditer(t)):
        opens = m.end() - 1
        start_index = _seg_args_jwt(t, opens) if "jwt." in m.group(0) else opens + 1
        t = _seg_deletes_pairs(t, start_index, opens + _call_end(t[opens:]))
    # the pair sits on its own line inside an object opened on an earlier line
    code, level = context.code, 0
    for k in range(i - 1, max(-1, i - 30), -1):
        stripped = _without_texts(code[k])
        for col in range(len(stripped) - 1, -1, -1):
            if stripped[col] in "}":
                level += 1
            elif stripped[col] == "{":
                if level == 0:
                    before = "\n".join(code[max(0, k - 1):k] + [stripped[:col]]).rstrip()
                    if pattern.search(before) and "jwt." not in pattern.search(before).group(0) \
                            and not re.search(r"[{}]", _without_texts(t)):
                        return _seg_deletes_pairs(t, 0, len(t))
                    return t
                level -= 1
    return t


def _seg_tostring_redacted(context: _Context, i: int, t: str) -> str:
    """S2c: inside a type's own toString(), `+ field` where the field's declared type is an analysed type whose
    rendering never prints a plain secret."""
    if context.language != "java" or context.index is None:
        return t
    types, _ = _seg_types(context.index, "java", context.path, context.lines)
    for infos in types.values():
        for info in infos:
            if info.path != context.path or info.render != "proprio" or not info.start_index <= i <= info.end:
                continue
            for field, kind, _, _ in info.fields:
                base = _seg_base(kind)
                if base in types and not _seg_leaks("java", types, base, "repr"):
                    for m in reversed(list(re.finditer(r"\+\s*(?:this\.)?" + re.escape(field) + r"\b(?:\(\s*\))?", t))):
                        t = _seg_delete(t, m.start() + 1, m.end())
    return t


_SEG_NOT_REQUEST = re.compile(r"\s*(?:chi\.NewRouter|chi\.NewMux|mux\.NewRouter|gin\.New|gin\.Default|http\.NewServeMux|"
                                 r"echo\.New|fiber\.New|httprouter\.New)\(")


def _seg_request_go(context: _Context, i: int, t: str) -> str:
    """S7: GO sink 4 counts `r` only as a top-level argument of the log call, and not when the closest visible
    binding of the name before the line is a known non-request constructor (`r := chi.NewRouter()`) or a declared
    non-request type (`r *mux.Router`). Any other `:=` (`http.NewRequest`, `.WithContext`, unknown) or no visible
    binding: kept."""
    for m in reversed(list(_SEG_GO_REQ.finditer(t))):
        name = re.escape(m.group("r"))
        top = re.fullmatch(r"(?:log|fmt|logger|slog)\.\w+", _seg_caller(t, m.start("r"))) is not None
        other = False
        if top:
            binds = re.compile(r"(?<![\w.])" + name + r"\s*(?:,\s*\w+\s*)?:?=\s*(?P<rhs>[^\n]*)|\bvar\s+" + name
                              + r"\s+(?P<tv>[*\w.\[\]]+)|[(,]\s*" + name + r"\s+(?P<t>[*\w.\[\]]+)")
            for k in range(i - 1, max(-1, i - 300), -1):
                b = binds.search(context.code[k])
                if b:
                    kind = b.group("t") or b.group("tv")
                    other = (_SEG_NOT_REQUEST.match(b.group("rhs")) is not None) if b.group("rhs") is not None \
                        else kind != "*http.Request"
                    break
        if not top or other:
            t = _seg_delete(t, m.start("r"), m.end("r"))
    return t


def _seg_field_redacted(context: _Context, i: int, t: str) -> str:
    """S2 credit on the Go/Rust field-declaration composites (secret-named field + `%+v` / derived Debug + `{:?}` in
    the file): the field's type redacts its own rendering (a local type whose String()/Debug prints only literals,
    exported in Go; `secrecy` types in Rust). Not when the file also serializes (JSON) or uses `%#v`."""
    types, _ = _seg_types(context.index, context.language, context.path, context.lines)
    if context.language == "go":
        m = re.match(r"\s*(?P<n>[A-Z]\w*)\s+(?P<t>\*?[\w.]+)\s*(?:\x60[^\x60]*\x60)?\s*$", t)
        if m and not re.search(r"%#v|json\.Marshal|json\.NewEncoder|\.(?:JSON|IndentedJSON)\(", context.text) \
                and any(x.redacts for x in types.get(_seg_base(m.group("t")), ())):
            return " " * len(t)
    elif context.language == "rust":
        m = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?\w+\s*:\s*(?P<t>[^,\n]+?)\s*,\s*$", t)
        serializes = re.search(r"#\[derive\([^)]*\bSerialize\b", context.text) \
            and re.search(r"serde_json::to_|serde_yaml::to_|\bJson\(|json!\(", context.text)
        if m and not serializes and (re.search(r"\bSecret(?:String|Box|Vec|Slice)?\b|\bsecrecy::", m.group("t"))
                                    or any(x.redacts for x in types.get(_seg_base(m.group("t")), ()))):
            return " " * len(t)
    return t


def _seg_verification_py(t: str) -> str:
    """X2a: a `password=<name|attribute|call>` keyword argument of a credential-verification call is consumption, not
    storage. A quoted literal value is never credited (R1)."""
    for m in reversed(list(re.finditer(r"(?<=[(,])\s*(?P<k>password|passwd|senha|pwd)\s*=(?!=)\s*(?![rbuRBUfF]{0,2}[\"'])"
                                       r"(?=[A-Za-z_])", t, re.I))):
        if _SEG_CHECKS.search(_seg_caller(t, m.start("k"))):
            t = _seg_delete(t, m.start("k"), m.end("k"))
    return t


def _seg_closes(text: str, opens: int) -> int:
    """Index after the bracket that closes the one at `opens` (any of `([{`; the end when unbalanced)."""
    level = 0
    for k in range(opens, len(text)):
        if text[k] in "([{":
            level += 1
        elif text[k] in ")]}":
            level -= 1
            if level == 0:
                return k + 1
    return len(text)


def _seg_auth_py(t: str) -> str:
    """S3 (python): an auth-header entry of `headers=`/`headers.update(`, `headers[...] =`, `auth=(u, X)`."""
    for m in _SEG_PY_HEADERS.finditer(t):
        opens = m.end() - 1
        end = _seg_closes(t, opens)
        for x in reversed(list(_SEG_PY_AUTH_ITEM.finditer(t, opens, end))):
            t = _seg_delete(t, x.start(), x.end())
    for x in reversed(list(_SEG_PY_AUTH_OTHERS.finditer(t))):
        t = _seg_delete(t, x.start(), x.end())
    return t


def _seg_credit(sinks, context: _Context, i: int) -> bool:
    """C8 segredos credits: erase consumed/redacted spans of the sink statement, then no sink may match what is left."""
    t = context.logical[i][0]
    if not any(p.search(t) for p in sinks):
        return False  # the line was flagged on another form of its text: not judged here
    if context.index is not None:
        context.index.spend(len(sinks) // 4 + 1)
    lang = context.language
    if lang == "python":
        t = _seg_verification_py(_seg_auth_py(t))
    elif lang == "go":
        t = _SEG_GO_AUTH.sub(lambda m: " " * len(m.group(0)), t)
        if _SEG_GO_REQ.search(t):
            t = _seg_request_go(context, i, t)
    elif lang == "rust":
        t = _SEG_RS_AUTH.sub(lambda m: " " * len(m.group(0)), t)
    if lang in ("go", "rust") and "(" not in t:
        t = _seg_field_redacted(context, i, t)
    if lang in _SEG_CONSUMER:
        t = _seg_consumer(context, i, t)
    if lang == "java" and "+" in t:
        t = _seg_tostring_redacted(context, i, t)
    return not any(_seg_matches(p, t) for p in sinks)
