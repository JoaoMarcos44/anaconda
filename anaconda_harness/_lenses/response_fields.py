"""Recognize annotated fields and response or error text."""
from __future__ import annotations

import re
from functools import lru_cache

from .syntax import _arguments, _call_end, _logic, _without_blocks, _without_texts

# --- C8 segredos (L1, S1, S2, S2c, S3, S4 inbound, S5, S7, S8, X2) -------------------------------------------------
# Structural sinks (`_seg_signals`) are hard: no credit clears them. Credits (`_seg_credit`) erase only a span proven to
# be consumed or redacted (auth header, consumer API option, non-request `r`, redacted nested field, verification
# kwarg) and re-match every sink pattern of the language on what is left; X2 also reads the in-literal password
# pattern on literal contents only. Every whole-file scan is charged `len // 8 + 1`; the cross-file type index is built
# once per selection and cached on the index.

_SEG_STRONG = re.compile(
    r"[a-z]*?(?:password|passwd|passphrase|secret|segredo|credential|credencial)s?|credenciais|[a-z]*token|pwd|"
    r"senha[a-z]*|creds|(?:api|secret|private|priv|signing|hmac|jwt|pgp|gpg|webhook|encryption|master|access|client|"
    r"auth|session)keys?|chave(?:api|secreta|privada|jwt|acesso|mestra)")
_SEG_KEY = frozenset(("key", "keys", "chave", "chaves"))
_SEG_QUALIFIES = frozenset((
    "api", "secret", "secreta", "secreto", "private", "privada", "priv", "signing", "sign", "signature", "assinatura",
    "hmac", "jwt", "pgp", "gpg", "webhook", "encryption", "encrypt", "enc", "cripto", "criptografia", "master",
    "mestra", "access", "acesso", "client", "auth", "session", "sessao", "cookie", "ssh", "rsa", "aes"))
_SEG_EXCLUDES = frozenset((
    "path", "paths", "file", "files", "filename", "dir", "url", "uri", "endpoint", "id", "ids", "name", "names",
    "prefix", "suffix", "header", "headers", "type", "types", "kind", "ttl", "expiry", "expires", "expiration", "expira",
    "lifetime", "len", "length", "size", "count", "limit", "max", "min", "public", "pub", "publica", "publico",
    "primary", "primaria", "foreign", "estrangeira", "sort", "partition", "cache", "idempotency", "page", "next",
    "continuation", "sync", "field", "policy", "hash", "hashed", "hint", "rule", "rules", "regex", "pattern", "label",
    "placeholder", "version", "algorithm", "alg", "issuer", "audience", "arn", "ref", "location", "caminho", "arquivo",
    "nome", "tamanho", "tipo", "is", "has", "should", "can", "use", "needs", "requires", "required", "valid", "invalid",
    "expired", "enabled", "missing", "timeout", "duration", "format", "encoding", "mask", "masked", "redacted",
    "strength", "expire", "minutes", "seconds", "hours", "days", "interval", "rotation", "complexity", "rounds",
    "algo"))
_SEG_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


@lru_cache(maxsize=8192)
def _seg_secret(name: str) -> bool:
    """L1: a name (identifier, field, env var or key) that denotes a secret, judged on its camelCase/snake_case words:
    a strong word (password, secret, token, senha, credential...), or key/chave with a secret qualifier (api, signing,
    hmac, jwt, pgp, webhook...), and no word that makes it metadata (path, id, name, url, ttl, public, primary...)."""
    parts = [p.lower() for p in _SEG_PARTS.findall(name or "")]
    if not parts or any(p in _SEG_EXCLUDES for p in parts):
        return False
    if any(_SEG_STRONG.fullmatch(p) for p in parts):
        return True
    return any(p in _SEG_KEY for p in parts) and any(p in _SEG_QUALIFIES for p in parts)


def _seg_cache(index) -> dict:
    return index.__dict__.setdefault("_seg8", {}) if index is not None else {}


def _seg_code(index, path: str, language: str, lines: list[str]) -> list[str]:
    return index.code(path) if index is not None else _without_blocks(language, lines)


def _seg_caller(text: str, pos: int) -> str:
    """Callee text (`a.b.c` / `m!`) of the innermost call whose parenthesis encloses position `pos`."""
    level = 0
    for k in range(pos - 1, -1, -1):
        c = text[k]
        if c in ")]}":
            level += 1
        elif c in "([{":
            if level == 0:
                if c != "(":
                    return ""
                m = re.search(r"([\w$.:]+!?)\s*$", text[:k])
                return m.group(1) if m else ""
            level -= 1
    return ""


def _seg_span(text: str, opens: int) -> str:
    """Text of the call/tuple whose opening parenthesis is at `opens` (to its balanced close, or the end)."""
    return text[opens:opens + _call_end(text[opens:])]


_SEG_LITERALS = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|\x60[^\x60]*\x60")
_SEG_PWD_LITERAL = re.compile(r"(?i)\b(?:password|pwd)\s*=\s*(?![$%{<])[^\s;\"'\x60]{3,}")


def _seg_matches(p: re.Pattern, text: str) -> bool:
    """X2b: the in-literal password pattern is read on literal contents only (it could start at a closing quote)."""
    if p.pattern.startswith("(?i)[\\\"'\\x60][^\\\"'\\x60\\n]{0,200}\\b(?:password|pwd)"):
        return any(_SEG_PWD_LITERAL.search(m.group(0)[1:-1]) for m in _SEG_LITERALS.finditer(text))
    return p.search(text) is not None


def _seg_delete(text: str, start_index: int, end: int) -> str:
    return text[:start_index] + " " * (end - start_index) + text[end:]


# S1: env/config read with a non-empty literal fallback, for a secret-named key or receiving name (P4)
_SEG_S1_TRIGGER = re.compile(r"getenv|environ|Getenv|LookupEnv|getProperty|process\.env|env::var|getOrDefault")
_SEG_S1 = {
    "python": (
        re.compile(r"\b(?:os\.environ\.(?:get|setdefault)|os\.getenv|environ\.get|getenv)\(\s*[rbuRBU]?(?P<q>[\"'])"
                   r"(?P<n>[^\"'\n]{1,120})(?P=q)\s*,\s*(?:default\s*=\s*)?[rbuRBU]?(?P<q2>[\"'])(?P<lit>[^\"'\n]*)(?P=q2)"),
        re.compile(r"\b(?:os\.environ\.get|os\.getenv|environ\.get|getenv)\(\s*[rbuRBU]?(?P<q>[\"'])(?P<n>[^\"'\n]{1,120})"
                   r"(?P=q)\s*\)\s*or\s+[rbuRBU]?(?P<q2>[\"'])(?P<lit>[^\"'\n]*)(?P=q2)"),
    ),
    "java": (
        re.compile(r"\b(?:getProperty|getOrDefault)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*,\s*\"(?P<lit>[^\"\n]*)\""),
        re.compile(r"\bOptional\.ofNullable\(\s*System\.(?:getenv|getProperty)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)\s*\)"
                   r"\s*\.orElse\(\s*\"(?P<lit>[^\"\n]*)\""),
        re.compile(r"\brequireNonNullElse\(\s*System\.(?:getenv|getProperty)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)\s*,\s*"
                   r"\"(?P<lit>[^\"\n]*)\""),
    ),
    "go": (re.compile(r"\bcmp\.Or\(\s*os\.Getenv\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)\s*,\s*\"(?P<lit>[^\"\n]*)\""),),
    "typescript": (
        re.compile(r"\bprocess\.env(?:\.(?P<n>[\w$]+)|\[\s*(?P<q>[\"'\x60])(?P<n2>[\w$]+)(?P=q)\s*\])\s*(?:\?\?|\|\|)\s*"
                   r"(?P<q2>[\"'\x60])(?P<lit>(?:(?!(?P=q2))[^\n\\])*)(?P=q2)"),
    ),
    "rust": (
        re.compile(r"\benv::var(?:_os)?\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)(?:\s*\.\s*ok\(\))?\s*\.\s*unwrap_or(?:_else)?\("
                   r"\s*(?:\|[^|\n]{0,20}\|\s*)?(?:String::from\(\s*|format!\(\s*)?\"(?P<lit>(?:[^\"\\\n]|\\.)*)\""),
    ),
}
_SEG_GO_ENV = re.compile(r"^\s*(?P<v>\w+)\s*(?:,\s*(?P<ok>\w+)\s*)?:?=\s*os\.(?:Getenv|LookupEnv)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)")
_SEG_TS_ENV_OBJ = re.compile(r"\{(?P<corpo>[^{}\n]{1,400})\}\s*=\s*process\.env\b")
_SEG_TARGET = re.compile(r"(?P<a>[\w$]+)[\"'\]\s]*(?::[^=:\n]{0,60})?\s*(?::=|=|:)\s*(?:await\s+)?$")


def _seg_go_fallback(code: list[str], i: int, v: str, ok: str | None) -> bool:
    """Go: `v := os.Getenv(N)` then, within the next lines of the function, `if v == "" {` / `if !ok {` assigning
    `v = "<non-empty literal>"`."""
    empty = re.compile(r"\bif\b.*(?:(?<![\w.])" + re.escape(v) + r"\s*==\s*\"\"|len\(\s*" + re.escape(v) + r"\s*\)\s*==\s*0"
                       + (r"|!\s*" + re.escape(ok) + r"\b" if ok else "") + ")")
    assigns = re.compile(r"(?<![\w.])" + re.escape(v) + r"\s*=\s*\"(?!(?i:\d+(?:\.\d+)?[smhd]?|true|false)\")[^\"\n]*[^\"\s]"
                         r"[^\"\n]*\"")
    condition = False
    for k in range(i + 1, min(len(code), i + 9)):
        if re.match(r"\s*func\b", code[k]):
            break
        condition = condition or bool(empty.search(code[k]))
        if condition and assigns.search(code[k]):
            return True
    return False


_SEG_NOT_SECRET = re.compile(r"(?i)\d+(?:\.\d+)?[smhd]?|true|false|none|null|yes|no|on|off")  # F4


def _seg_s1(language: str, code: list[str]) -> set[int]:
    output = set()
    patterns = _SEG_S1.get(language, ())
    for i, line in enumerate(code):
        if not _SEG_S1_TRIGGER.search(line):
            continue
        t = _logic(code, i)[0]
        for p in patterns:
            for m in p.finditer(t):
                name, lit = m.group("n") or m.groupdict().get("n2") or "", m.group("lit")
                if not lit.strip() or "${" in lit or _SEG_NOT_SECRET.fullmatch(lit.strip()):
                    continue
                target = _SEG_TARGET.search(t[:m.start()])
                if _seg_secret(name) or (target is not None and _seg_secret(target.group("a"))):
                    output.add(i)
        if language == "go":
            m = _SEG_GO_ENV.match(line)
            if m and (_seg_secret(m.group("n")) or _seg_secret(m.group("v"))) \
                    and _seg_go_fallback(code, i, m.group("v"), m.group("ok")):
                output.add(i)
        elif language == "typescript":
            m = _SEG_TS_ENV_OBJ.search(t)
            if m and any(x.group("lit").strip() and _seg_secret(x.group("n")) for x in re.finditer(
                    r"(?P<n>[\w$]+)\s*=\s*(?P<q>[\"'\x60])(?P<lit>[^\"'\x60\n]*)(?P=q)", m.group("corpo"))):
                output.add(i)
    return output


# S4 (inbound part): a credential read from the URL query (CWE-598)
_SEG_QUERY_NAMES = frozenset(("access_token", "api_key", "apikey", "secret", "password", "passwd", "senha", "jwt",
                              "auth_token", "id_token", "refresh_token", "client_secret", "accesstoken", "authtoken"))

# F1: bare key/session/auth/token in a query are usually lookup keys or one-time confirmation/reset/CSRF tokens
_SEG_QUERY_OUTSIDE = frozenset(("page_token", "pagetoken", "next_token", "nexttoken", "continuation_token", "sync_token",
                             "sig", "signature", "expires", "code", "state", "key", "session", "auth", "token"))
_SEG_S4 = {
    "typescript": (re.compile(r"(?<![\w$.])(?:req|request)\.query(?:\.(?P<n>[\w$]+)|\[\s*[\"'\x60](?P<n2>[\w$]+)[\"'\x60]\s*\])"),
                   re.compile(r"@Query\(\s*[\"'](?P<n>[\w$]+)[\"']")),
    "python": (re.compile(r"(?<![\w.])request\.(?:args|GET|query_params)(?:\.get\(\s*[\"'](?P<n>\w+)[\"']|"
                          r"\[\s*[\"'](?P<n2>\w+)[\"']\s*\])"),),
    "go": (re.compile(r"\.URL\.Query\(\)\.Get\(\s*\"(?P<n>\w+)\""),
           re.compile(r"(?<![\w.])c\.(?:Query|DefaultQuery|QueryParam)\(\s*\"(?P<n>\w+)\"")),
    "java": (re.compile(r"@RequestParam\(\s*(?:(?:name|value)\s*=\s*)?\"(?P<n>\w+)\""),
             re.compile(r"@RequestParam\s+(?:final\s+)?[\w<>]+\s+(?P<n>\w+)")),
}
_SEG_TS_QUERY_OBJ = re.compile(r"\{(?P<corpo>[^{}\n]{1,300})\}\s*=\s*(?:req|request)\.query\b")


def _seg_name_query(name: str) -> bool:
    low = name.lower()
    return low not in _SEG_QUERY_OUTSIDE and (low in _SEG_QUERY_NAMES or _seg_secret(name))


def _seg_java_get(code: list[str], i: int) -> bool:
    """The handler owning line i is mapped for GET (its nearest mapping annotation above)."""
    for k in range(i, max(-1, i - 16), -1):
        if re.search(r"@(?:Post|Put|Patch|Delete)Mapping\b", code[k]):
            return False
        if re.search(r"@GetMapping\b", code[k]):
            return True
        if re.search(r"@RequestMapping\b", code[k]):
            return "RequestMethod." not in code[k] or "RequestMethod.GET" in code[k]
    return False


def _seg_s4(language: str, code: list[str], types) -> set[int]:
    output = set()
    for i, line in enumerate(code):
        for p in _SEG_S4.get(language, ()):
            for m in p.finditer(line):
                name = m.group("n") or m.groupdict().get("n2") or ""
                if _seg_name_query(name) and (language != "java" or _seg_java_get(code, i)):
                    output.add(i)
        if language == "typescript":
            m = _SEG_TS_QUERY_OBJ.search(line)
            if m and any(_seg_name_query(x) for x in re.findall(r"(?<![\w$:])([\w$]+)\s*(?=[,}=:]|$)", m.group("corpo"))):
                output.add(i)
        elif language == "rust":
            for m in re.finditer(r"\bQuery<\s*(?P<t>\w+)\s*>", line):
                if any(_seg_name_query(c[0]) for info in types.get(m.group("t"), ()) for c in info.fields):
                    output.add(i)
    return output


# S5: exception/error text flowing into an HTTP response body (CWE-209); logging is never a sink
_SEG_S5_RESPONSE = {
    "java": re.compile(r"ProblemDetail\.forStatus(?:AndDetail)?\(|\.setDetail\(|(?<!System)\.setProperty\(|"
                       r"\bResponseEntity\b[^;]*?\.body\(|\.sendError\(|getWriter\(\)\s*\.\s*(?:write|print\w*|append)\("),
    "go": re.compile(r"\bhttp\.Error\(|(?<![\w.])w\.Write\(|\bfmt\.Fprint\w*\(\s*w\s*,|(?<![\w.])c\.(?:JSON|String|"
                     r"AbortWithStatusJSON|IndentedJSON|PureJSON|SecureJSON|JSONP|XML|YAML|SendString|Send)\(|"
                     r"(?<![\w.])(?:c|ctx)\.Status\([^()]*\)\.(?:JSON|SendString|Send)\(|\bjson\.NewEncoder\(\s*w\s*\)\.Encode\("),
    "typescript": re.compile(r"(?<![\w$.])(?:res|resp|response|reply|ctx|c)\s*(?:\.\s*(?:status|code)\([^()]*\)\s*)?\."
                             r"\s*(?:json|send|end|write)\(|\b(?:NextResponse|Response)\.json\(|\bnew\s+Response\(|"
                             r"(?<![\w$.])ctx\.body\s*="),
    "rust": re.compile(r"\bjson!\(|(?<![\w:])Json\(|\bHttpResponse::\w+\(\)|\bResponse::builder\(\)|\(\s*StatusCode::\w+\s*,"),
}
_SEG_S5_TEXT = {
    "java": re.compile(r"(?<![\w.])(?P<e>\w+)\.(?:getMessage|getLocalizedMessage|toString|getCause|getStackTrace)\(\)|"
                       r"\bString\.valueOf\(\s*(?P<e2>\w+)\s*\)|\+\s*(?P<e3>\w+)\s*(?=[+),;]|$)"),
    "go": re.compile(r"(?<![\w.])(?P<e>\w+)\.Error\(\)"),
    "typescript": re.compile(r"(?<![\w$.])(?P<e>[\w$]+)\s*\??\.\s*(?:message|stack)\b|\bString\(\s*(?P<e2>[\w$]+)\s*\)|"
                             r"\$\{\s*(?P<e3>[\w$]+)\s*\}|(?<![\w$.])(?P<e4>[\w$]+)\.toString\(\)"),
    "rust": re.compile(r"\bformat!\(\s*\"[^\"\n]*\{(?P<e>\w+)(?::#?\?)?\}|\bformat!\(\s*\"[^\"\n]*\{(?::#?\?)?\}[^\"\n]*\"\s*,"
                       r"\s*&?(?P<e2>\w+)\s*\)|(?<![\w.])(?P<e3>\w+)\.to_string\(\)"),
}
_SEG_S5_VARS = {
    "java": (re.compile(r"\bcatch\s*\(\s*(?:final\s+)?[\w.|\s]+?\s+(\w+)\s*\)"),
             re.compile(r"\b[\w.]*(?:Exception|Error|Throwable)\s+(\w+)\s*[,)]")),
    "go": (re.compile(r"\b(\w+)\s+error\b"),  # a declared `error`; `x, err := call()` / `err := call()` below
           re.compile(r"(?:^|[\s;])(?:\w+\s*,\s*)*(\w+)\s*:?=\s*[\w.]+\(", re.M)),
    "typescript": (re.compile(r"\bcatch\s*\(\s*([\w$]+)"), re.compile(r"\.catch\(\s*(?:async\s*)?\(?\s*([\w$]+)"),
                   re.compile(r"setErrorHandler\(\s*(?:async\s*)?(?:function\s*)?\(\s*([\w$]+)"),
                   re.compile(r"\(\s*([\w$]+)\s*(?::\s*[\w$.]+)?\s*,\s*req\w*\s*(?::\s*[\w$.]+)?\s*,\s*res\w*\s*(?::\s*[\w$.]+)?"
                              r"\s*,\s*next\b")),
    "rust": (re.compile(r"\bErr\(\s*(\w+)\s*\)"), re.compile(r"\b(?:map_err|or_else|unwrap_or_else)\(\s*\|\s*(\w+)\s*\|"),
             re.compile(r"[(,]\s*(\w+)\s*:\s*&?(?:[\w:]+::)?\w*Error\b")),
}


def _seg_vars_error(language: str, text: str) -> frozenset[str]:
    """F3: names BOUND to an exception/error: `catch (x)`, `.catch(x =>`, an error-handler parameter, a parameter
    typed Exception/Error, `Err(x)`, `map_err(|x|`, a match arm of an enum variant carrying an `..Error` payload,
    Go `error` results (a later target of a multi-target `:=` from a call, or an err-named single target)."""
    names = set()
    for p in _SEG_S5_VARS.get(language, ()):
        if language == "go" and p.pattern.startswith("(?:^"):
            for m in p.finditer(text):
                target = m.group(0)
                if "," in target.split("=")[0] or re.match(r"(?i)err|erro|falha", m.group(1)):
                    names.add(m.group(1))
            continue
        names |= {m for m in p.findall(text) if m != "_"}
    if language == "rust":
        variants = set(re.findall(r"\b([A-Z]\w*)\s*\(\s*[\w:]*(?:Error|Erro)\w*\s*\)\s*,", text))
        for v in variants:
            names |= set(re.findall(r"::" + v + r"\(\s*(\w+)\s*\)\s*=>", text))
    if language == "typescript" and re.search(r"\{[^{}\n]*\berror\b[^{}\n]*\}\s*=\s*(?:await\s+)?[\w$.]+\.(?:validate|"
                                               r"safeParse|validateAsync|safeParseAsync|parseAsync)\(", text):
        names.discard("error")  # a schema-validation result, not an exception
    return frozenset(names)


def _seg_handler_java(code: list[str], i: int) -> bool:
    for k in range(i, max(-1, i - 60), -1):
        if re.match(r"\s*(?:public|protected|private)\b[^;=]*\(", code[k]):
            return any("@ExceptionHandler" in code[a] for a in range(max(0, k - 6), k))
    return False


_SEG_STACK = {
    "java": re.compile(r"\.getStackTrace\(\)|\bExceptionUtils\.getStackTrace\("),
    "go": re.compile(r"\bdebug\.Stack\(\)|\bruntime\.Stack\("),
    "typescript": re.compile(r"(?<![\w$])[\w$]+\s*\??\.\s*stack\b"),
    "rust": re.compile(r"\bBacktrace::(?:capture|force_capture)\(|\.backtrace\(\)"),
}


def _seg_text_error(language: str, snippet: str, errors: frozenset[str], allow_plain_text: bool = False) -> bool:
    """Error text in a response: a stack trace always; otherwise the message of a bound error. Go (precision
    decision): `%+v` of a bound error (pkg/errors stack) always; a plain `err.Error()` / `%v` / `%s` only when
    `allow_plain_text` (the response is a 5xx)."""
    if _SEG_STACK[language].search(snippet):
        return True
    if language == "go":
        for m in re.finditer(r"\bfmt\.(?:Sprint\w*|Errorf|Fprint\w*)\(", snippet):
            args = [a.strip() for a in _arguments(snippet[m.start():])]
            output_format = next((a for a in args if a.startswith(('"', "\x60"))), "")
            if not any(a.lstrip("&") in errors for a in args):
                continue
            if "%+v" in output_format or (allow_plain_text and (re.search(r"%[-# 0-9.]*[vsq]", output_format) or not output_format)):
                return True
        return allow_plain_text and any(m.group("e") in errors for m in _SEG_S5_TEXT["go"].finditer(snippet))
    for m in _SEG_S5_TEXT[language].finditer(snippet):
        name = next((g for g in m.groups() if g), "")
        if name in errors:
            return True
    return False


def _seg_bodies_response(language: str, t: str) -> list[str]:
    bodies = []
    for m in _SEG_S5_RESPONSE[language].finditer(t):
        if m.group(0).startswith("("):
            bodies.append(_seg_span(t, m.start()))
        elif m.group(0).endswith("("):
            bodies.append(_seg_span(t, m.end() - 1))
        else:
            end = t.find(";", m.end())
            bodies.append(t[m.end():end if end >= 0 else len(t)])
    return bodies


_SEG_5XX = re.compile(r"\b5\d\d\b|\b(?:http|fiber)\.Status(?:InternalServerError|NotImplemented|BadGateway|"
                      r"ServiceUnavailable|GatewayTimeout|HTTPVersionNotSupported|VariantAlsoNegotiates|"
                      r"InsufficientStorage|LoopDetected|NotExtended|NetworkAuthenticationRequired)\b")
_SEG_GO_STATUS_BEFORE = re.compile(r"\.WriteHeader\(\s*(?P<s>[^()\n]{1,60})\)")


def _seg_s5_go(code: list[str], i: int, t: str, errors: frozenset[str]) -> bool:
    """Go S5 on one statement: per response call, stack forms always; plain error text only when the same call
    carries a 5xx status (`http.Error(w, .., 500)`, `c.JSON(http.StatusInternalServerError, ..)`,
    `ctx.Status(500).SendString(..)`) or, for a raw writer, `w.WriteHeader(5xx)` is on one of the 3 lines before."""
    for m in _SEG_S5_RESPONSE["go"].finditer(t):
        opens = m.end() - 1 if m.group(0).endswith("(") else m.start()
        body = _seg_span(t, opens)
        call = _without_texts(t[m.start():opens] + body)
        five = _SEG_5XX.search(call) is not None
        if not five and re.match(r"(?:w\.Write|fmt\.Fprint|json\.NewEncoder)", m.group(0)):
            five = any(_SEG_5XX.search(x.group("s")) for k in range(max(0, i - 3), i)
                        for x in _SEG_GO_STATUS_BEFORE.finditer(code[k]))
        if _seg_text_error("go", body, errors, five):
            return True
    return False


def _seg_s5(language: str, code: list[str]) -> set[int]:
    if language not in _SEG_S5_RESPONSE:
        return set()
    errors = _seg_vars_error(language, "\n".join(code))
    output = set()
    for i, line in enumerate(code):
        t = _logic(code, i)[0]
        if language == "go":
            if _SEG_S5_RESPONSE["go"].search(t) and _seg_s5_go(code, i, t, errors):
                output.add(i)
        elif _SEG_S5_RESPONSE[language].search(t):
            if any(_seg_text_error(language, c, errors) for c in _seg_bodies_response(language, t)):
                output.add(i)
        if language == "java" and re.match(r"\s*return\s+(?:Map\.of\(|new\s+[A-Z]\w*\()", t) \
                and _seg_text_error("java", t, errors) and _seg_handler_java(code, i):
            output.add(i)
        if language == "rust":
            m = re.match(r"\s*let\s+(?:mut\s+)?(?P<v>\w+)\s*(?::[^=\n]{1,60})?=(?!=)", t)
            if m and _seg_text_error("rust", t[m.end():], errors):
                usage = re.compile(r"(?<![\w.])" + re.escape(m.group("v")) + r"\b")
                for k in range(i + 1, min(len(code), i + 16)):
                    if re.match(r"\s*(?:pub\s+)?(?:async\s+)?fn\b", code[k]):
                        break
                    tk = _logic(code, k)[0]
                    if any(usage.search(c) for c in _seg_bodies_response("rust", tk)):
                        output.add(i)
                        break
    return output
