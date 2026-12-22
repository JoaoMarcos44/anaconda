"""Inspect request, logger and cookie expressions."""
from __future__ import annotations

import re

from .call_sites import (
    LINE_COST_7B, _r7b_calls, _r7b_context, _r7b_function, _r7b_scope, _r7b_starts, _r7b_targets,
    _r7b_typeof_guarded, _without_masks,
)
from .scopes import _Context, _reassigns, _returns
from .syntax import (
    _LITERAL_PURE, _arguments, _blind, _call_end, _end_keys, _first_argument, _parameters, _without_texts,
)
from .value_flow import _protected

# --- R3: whole request headers / body / cookies passed to a logger (segredos, CWE-532) ---
_R3_LOG = {
    "typescript": re.compile(r"\b(?:console|logger|log|\w*[lL]ogger|pino|winston)\.(?:log|info|warn|error|debug|trace|fatal)\("),
    "python": re.compile(r"\b(?:logging|logger|log|_log|LOG|LOGGER|\w*_logger|(?:current_)?app\.logger)\."
                         r"(?:debug|info|warning|warn|error|exception|critical|log)\("),
    "go": re.compile(r"\b(?:log|logger|slog|logrus|zap|\w*[lL]og(?:ger)?)\.\w+\("),
    "java": re.compile(r"\b(?:log|logger|LOG|LOGGER)\.(?:trace|debug|info|warn|error)\("),
}
_R3_INTEGER = {  # the whole map/body; a single named pick (`req.headers["user-agent"]`, `.Get(..)`) is not
    "typescript": re.compile(r"(?<![\w$.])(?:req|request|ctx\.request|ctx)\.(?:headers|body|cookies)\b(?!\s*(?:\[|\.|\?\.))"),
    "python": re.compile(r"(?<![\w.])request\.(?:(?:headers|json|form|cookies)\b(?!\s*(?:\[|\.|\())"
                         r"|get_json\([^()\n]*\)(?!\s*(?:\[|\.)))"),
    "go": re.compile(r"(?<![\w.])\w+(?:\.Request)?\.Header\b(?!\s*[.\[{(])|\.Cookies\(\)"),
    "java": re.compile(r"\.getCookies\(\)|\.getParameterMap\(\)"),  # getHeaderNames() alone logs names only
}
_R3_HEADER_JAVA = re.compile(r"\.getHeader\(\s*[a-z]\w*\s*\)")


def _r3_log_integer(context: _Context) -> dict:
    lang, output = context.language, {}
    log, integer = _R3_LOG[lang], _R3_INTEGER[lang]
    for i in _r7b_starts(context):
        if not log.search(context.code[i]):
            continue
        logic = context.logical[i][0]
        opened = bool(integer.search(logic))
        if not opened and lang == "java" and _R3_HEADER_JAVA.search(logic):
            start_index, end, _ = _r7b_scope(context, i)  # a header VALUE read by a variable name inside a getHeaderNames() walk
            context.index.spend((end - start_index) // 8 + 1)
            opened = any(".getHeaderNames()" in context.code[k] for k in range(start_index, end + 1))
        if not opened:
            continue
        # K12 helper lookup walks the file's function list once per call
        context.index.spend(LINE_COST_7B)
        stripped = _without_masks(context, logic)  # K12: a body-proved masking helper applied first
        output[i + 1] = not (stripped is not None and not integer.search(stripped))
    return output


# --- R8: a cookie value (no signed/private jar) decoded into a struct (desserializacao, CWE-565) ---
_R8_SOURCE = {
    "python": re.compile(r"\brequest\.(?:cookies|COOKIES)\s*(?:\.get\(|\[)"),
    "typescript": re.compile(r"(?<![\w$.])(?:req|request|ctx\.request|ctx)\.cookies\b\s*(?:\?\.|\.|\[)(?![^\n]*\bsigned\s*:\s*true)"
                             r"|\bcookies\(\)\s*\.get\(|\bcookie\.parse\(|\bdocument\.cookie\b"),
    "go": re.compile(r"\.Cookie\(\s*\"[^\"\n]*\"\s*\)"),
    "rust": re.compile(r"\.cookie\(\s*\""),  # actix HttpRequest::cookie; CookieJar receivers are added per function
}
_R8_DECODE = {
    "python": re.compile(r"\bjson\.loads\("),
    "typescript": re.compile(r"\bJSON\.parse\("),
    "go": re.compile(r"\bjson\.Unmarshal\("),
    "rust": re.compile(r"\bserde_json::from_(?:str|slice|reader|value)\("),
}
_R8_JAR_RUST = re.compile(r"(?<![\w.])(?P<j>[a-z_]\w*)\s*:\s*&?\s*(?:mut\s+)?(?:[\w:]+::)?(?<!\w)CookieJar\b")

# JSON is data-only: a decoded cookie matters (CWE-565) when it is session-like or drives an identity/authz decision
_R8_NAME_SESSION = re.compile(r"(?i)sess|auth|\bsid\b|_sid\b|token|ident|user|login|jwt|claim")
_R8_NAME_COOKIE = re.compile(r"(?:\.get\(|\[|\.Cookie\(|\.cookie\()\s*[\"'\x60](?P<n>[^\"'\x60\n]{1,80})[\"'\x60]"
                             r"|\bcookies\s*(?:\?\.|\.)\s*(?!get\b)(?P<p>[A-Za-z_$][\w$]*)")
_R8_FIELD = (r"(?:(?i:is_?admin|admin|role|roles|user_?id|uid|perm\w*|scopes?|tenant\w*|account_?id|sub|claims?|"
             r"groups?|privileges?)|is_\w+|[iI]s[A-Z]\w*)")
_R8_TYPE_SESSION = re.compile(r"(?i)session|auth|claims?|identity|principal|user")


def _r8_header(code: list[str], start_index: int, i: int) -> str:
    """The function header (parameter list) starting at line ini, joined until its parentheses balance."""
    text, balance = "", 0
    for k in range(start_index, min(i + 1, start_index + 40)):
        text += " " + _without_texts(code[k])
        balance = text.count("(") - text.count(")")
        if "(" in text and balance <= 0:
            break
    return text


def _r8_relevant(context: _Context, i: int, start_index: int, end: int, source: re.Pattern, names: set[str]) -> bool:
    """The cookie decoded at line i is session-like, or a decoded field drives an identity/authz decision."""
    code, logic = context.code, context.logical[i][0]
    for k in range(start_index, i + 1):
        line = context.lines[k]
        if source.search(line) or (k == i):
            for m in _R8_NAME_COOKIE.finditer(line):
                if _R8_NAME_SESSION.search(m.group("n") or m.group("p") or ""):
                    return True
    m = _R8_DECODE[context.language].search(logic)
    rest = logic[m.start() + _call_end(logic[m.start():]):] if m else ""
    if re.match(r"\s*(?:\?\.|\.|\[\s*[\"']|\.get\(\s*[\"'])\s*" + _R8_FIELD + r"\b", rest):
        return True
    targets = _r7b_targets(code[i])
    if context.language in ("go", "rust"):
        args = _arguments(logic[m.start():]) if m else []
        targets += re.findall(r"&\s*(?:mut\s+)?([a-z_]\w*)", args[1]) if len(args) > 1 else []
        kind = re.search(r":\s*(?P<t>[A-Z]\w*)\s*=", code[i])
        if kind and _R8_TYPE_SESSION.search(kind.group("t")):
            return True
        for a in targets:
            for k in range(start_index, i):
                d = re.search(r"\bvar\s+" + re.escape(a) + r"\s+\*?(?:\w+\.)?(?P<t>[A-Z]\w*)", code[k])
                if d and _R8_TYPE_SESSION.search(d.group("t")):
                    return True
    for a in targets:
        usage = re.compile(r"(?<![\w$.])" + re.escape(a) + r"\s*(?:\?\.|\.|\[\s*[\"']|\.get\(\s*[\"'])\s*" + _R8_FIELD + r"\b")
        if any(usage.search(code[k]) for k in range(i, end + 1)):
            return True
    return False


def _r8_cookie(context: _Context) -> dict:
    lang, output, code = context.language, {}, context.code
    decode, completed_items = _R8_DECODE[lang], {}
    for i in _r7b_starts(context):
        if not decode.search(code[i]):
            continue
        start_index, end, _ = _r7b_scope(context, i)
        done, names = completed_items.get(start_index, (start_index, set()))
        context.index.spend(LINE_COST_7B + max(0, i - done) // 8)
        source = _R8_SOURCE[lang]
        if lang == "rust":  # an unsigned axum/rocket `CookieJar` parameter (Signed/PrivateCookieJar never match)
            jars = _R8_JAR_RUST.findall(_r8_header(code, start_index, i))
            if jars:
                source = re.compile(source.pattern + r"|(?<![\w.])(?:" + "|".join(map(re.escape, jars)) + r")\.get\(\s*\"")
        for k in range(done, i):  # cookie-derived names, extended incrementally per function
            targets = _r7b_targets(code[k])
            if not targets:
                continue
            rest = code[k][code[k].find("=") + 1:]
            if source.search(rest) or (names and re.search(r"(?<![\w$.])(?:" + "|".join(map(re.escape, names)) + r")\b", rest)):
                names.update(targets)
        completed_items[start_index] = (max(done, i), names)
        logic = context.logical[i][0]
        m = decode.search(logic)
        argument = _first_argument(logic[m.start():]) if m else ""
        used = [n for n in names if re.search(r"(?<![\w$.])" + re.escape(n) + r"\b", argument)]
        if not (source.search(argument) or used):
            continue
        context.index.spend((end - i) // 8 + 1)
        if not _r8_relevant(context, i, start_index, end, source, names):
            continue  # a preferences-only JSON cookie: data, not client-held state that grants anything
        if source.search(argument):
            output[i + 1] = True
        else:  # K8/P13 MAC verification (or any other existing credit) of every cookie-derived buffer
            output[i + 1] = not all(_protected(context, n, i) for n in used)
    return output


# --- R2: request data reaching a Mongo filter (injecao, CWE-943) ---
_R2_VERBS = (r"find|findOne|findOneAndUpdate|findOneAndDelete|findOneAndReplace|updateOne|updateMany|deleteOne|deleteMany|"
              r"replaceOne|countDocuments|exists|find_one|find_one_and_update|find_one_and_delete|find_one_and_replace|"
              r"update_one|update_many|delete_one|delete_many|replace_one|count_documents")
_R2_CALL = re.compile(r"\.(?:" + _R2_VERBS + r")\(")
_R2_REQ = {
    "typescript": r"(?:req|request|ctx\.request)\.(?:body|query)",
    "python": r"(?:request\.(?:json|get_json\([^()\n]*\))|json\.loads\(\s*request\.(?:body|data)\s*\))",
}
_R2_REQ_INTEGER = {  # whole request objects (keys are attacker-chosen even where values are strings)
    "typescript": _R2_REQ["typescript"],
    "python": _R2_REQ["python"] + r"|(?:dict\(\s*)?request\.(?:args|form|values)(?:\.to_dict\(\s*\))?\s*\)?",
}

# any request-derived text (a parser turns it into an object)
_R2_REQ_TEXT = {
    "typescript": re.compile(r"^(?:req|request|ctx\.request|ctx)\.(?:body|query|params|headers|cookies)\b"),
    "python": re.compile(r"^request\.(?:json|args|form|values|data|body|get_json|get_data|cookies|headers)\b"),
}
_R2_SEL = {"typescript": r"(?:\??\.[\w$]+|\[[^\]\n]{1,80}\])", "python": r"(?:\[[^\]\n]{1,80}\]|\.get\([^()\n]{1,80}\))"}

# coercions: the result is a string/number/ObjectId, never an operator object
_R2_COERCION = re.compile(
    r"^(?:new\s+)?(?:String|Number|parseInt|parseFloat|Boolean|BigInt|str|int|float|bool|ObjectId|"
    r"(?:mongoose\.)?Types\.ObjectId|(?:bson\.)?ObjectId|escape|escapeRegExp|sanitize)\s*\(")
_R2_COERCION_END = re.compile(r"\.(?:toString|toLowerCase|toUpperCase|trim|lower|upper|strip|toFixed)\(\s*\)\s*$")

# parsers return data (objects included): they propagate, never coerce
_R2_PARSER = re.compile(r"^(?:JSON|EJSON|JSON5|qs|querystring|bson|BSON|json|ujson|orjson)\.(?:parse|loads|deserialize)\s*\(")

# merging request data into an object keeps the whole request object (R2a, one assignment hop)
_R2_MERGE = {
    "typescript": re.compile(r"^(?:await\s+)?(?:Object\.assign\(|(?:_|lodash)\.(?:merge|assign|extend|defaults)\(|"
                             r"\{[^{}\n]{0,300}\.\.\.\s*)"),
    "python": re.compile(r"^(?:dict\(|\{[^{}\n]{0,300}\*\*\s*)"),
}


def _r2_origins(context: _Context, start_index: int, i: int) -> tuple[set[str], set[str]]:
    """(values, containers) bound from the request body/query in lines [ini, i) of the function. A container is a
    whole request object (also merged into another object, or parsed from a request value)."""
    lang = context.language
    req, sel = _R2_REQ[lang], _R2_SEL[lang]
    values, containers = set(), set()
    for k in range(start_index, i):
        line = context.code[k]
        if lang == "typescript":
            d = re.match(r"^\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*(?::[^=\n]{1,80})?=\s*(?:await\s+)?" + req
                         + r"\s*;?\s*$", line)
            if d:
                for part in d.group("n").split(","):
                    part = part.split("=")[0]
                    name = re.findall(r"[\w$]+", part.split(":")[-1])
                    if name:
                        (containers if part.strip().startswith("...") else values).add(name[0])
                continue
        m = re.match(r"^\s*(?:(?:const|let|var)\s+)?(?P<n>[A-Za-z_$][\w$]*)\s*(?::[^=\n]{1,80})?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                     context.logical[k][0] if context.logical[k][1] > k else line)
        if not m:
            continue
        r = m.group("r")
        sources = req + (r"|(?:" + "|".join(map(re.escape, containers)) + ")" if containers else "")
        direct = re.fullmatch(r"(?:await\s+)?(?:" + sources + r")(?P<s>" + sel + r"*)", r)
        if not direct and re.fullmatch(r"(?:await\s+)?(?:" + _R2_REQ_INTEGER[lang] + r")", r):
            containers.add(m.group("n"))
            continue
        if direct:
            (values if direct.group("s") else containers).add(m.group("n"))
        elif _R2_MERGE[lang].match(r) and re.search(
                r"(?<![\w$])(?<![\w$]\.)(?:" + _R2_REQ_INTEGER[lang] + (r"|" + "|".join(map(re.escape, containers))
                                                                     if containers else "")
                + r")(?![\w$])(?!\s*(?:\??\.[\w$]|\[))", r):
            containers.add(m.group("n"))
        elif _R2_PARSER.match(r.removeprefix("await ")) and _r2_value(context, r, values, containers, 0):
            containers.add(m.group("n"))
    return values, containers


def _r2_from_request(context: _Context, expression: str, values: set[str], containers: set[str]) -> bool:
    """The (uncoerced) expression is a request body/query value: `req.body.x`, a bound value, `container.x`."""
    lang, e = context.language, expression.strip()
    roots = _R2_REQ[lang] + (r"|(?:" + "|".join(map(re.escape, containers)) + ")" if containers else "")
    return e in values or re.fullmatch(r"(?:" + roots + r")" + _R2_SEL[lang] + "+", e) is not None


def _r2_integer(context: _Context, expression: str, containers: set[str]) -> bool:
    """The expression is a whole request object (`req.query`, `request.json`, a container name)."""
    lang, e = context.language, expression.strip()
    roots = _R2_REQ_INTEGER[lang] + (r"|(?:" + "|".join(map(re.escape, containers)) + ")" if containers else "")
    return re.fullmatch(r"(?:" + roots + r")", e) is not None


def _r2_coercive(context: _Context, name: str) -> bool:
    """A same-file helper whose every return is a coercion (or a literal): its result is never an operator object."""
    key = ("recall7b_coercivo", context.path, name)
    memo = context.index._summaries
    if key not in memo:
        memo[key] = False
        definitions = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        if len(definitions) == 1:
            start_index, end = definitions[0]
            context.index.spend((end - start_index) // 8 + 1)
            returns = _returns(context.language, context.code[start_index:end + 1])
            memo[key] = bool(returns) and all(
                _R2_COERCION.match(e.strip().rstrip(";").strip()) or _R2_COERCION_END.search(e.strip().rstrip(";").strip())
                or _LITERAL_PURE.match(e.strip().rstrip(";")) or re.fullmatch(r"\s*\x60[^\x60]*\x60\s*;?\s*", e)
                for _, e, _ in returns)
    return memo[key]


def _r2_value(context: _Context, expression: str, values: set[str], containers: set[str], level: int) -> bool:
    """The value expression carries an uncoerced request body/query value (or a whole request object)."""
    e = re.sub(r"^\s*await\s+", "", expression.strip())
    if level > 4 or not e:
        return False
    if _r2_from_request(context, e, values, containers) or _r2_integer(context, e, containers):
        return True
    if _R2_COERCION.match(e) or _R2_COERCION_END.search(e) or e[0] in "\"'\x60" or re.fullmatch(r"-?\d[\w.]*", e):
        return False
    if _R2_PARSER.match(e):
        args = _arguments(e)
        return bool(args) and any(_R2_REQ_TEXT[context.language].match(t) is not None
                                  or _r2_value(context, t, values, containers, level + 1)
                                  for t in _r2_text_of(args[0]))
    call = re.match(r"^(?:(?P<q>[\w$.]+)\.)?(?P<f>[A-Za-z_$][\w$]*)\s*\(", e)
    if call and _call_end(e) == len(e):
        if not call.group("q") and _r2_coercive(context, call.group("f")):
            return False
        # an unknown (or pass-through) call keeps its arguments' data
        return any(_r2_value(context, a, values, containers, level + 1) for a in _arguments(e))
    return False


def _r2_text_of(expression: str) -> list[str]:
    """L1: the expressions whose text a parser argument carries: a string coercion (`String(x)`, `str(x)`,
    `x.toString()`, `"" + x`) or a template (`${x}`) only re-texts its data, and the parser rebuilds objects."""
    e = expression.strip()
    m = re.fullmatch(r"(?:String|str)\(\s*(?P<x>.+)\s*\)", e)
    if m and _call_end(e) == len(e):
        return [e] + _r2_text_of(m.group("x"))
    m = re.fullmatch(r"(?P<x>.+?)\s*\.\s*toString\(\s*\)", e)
    if m:
        return [e] + _r2_text_of(m.group("x"))
    if e[:1] == "\x60":
        return [e] + [x for t in re.findall(r"\$\{([^{}]*)\}", e) for x in _r2_text_of(t)]
    parts = [p for p in re.split(r"\s\+\s", e) if p.strip()]
    if len(parts) > 1:
        return [e] + [x for p in parts for x in _r2_text_of(p)]
    return [e]


def _r2_filter(text: str) -> list[str] | None:
    """Top-level value expressions of the object literal starting at texto[0] == '{' (shorthand keys included);
    nested object/array values are skipped."""
    level, parts, marker = 0, [], 1
    blind = _blind(text)
    for k, c in enumerate(blind):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
            if level == 0:
                parts.append(text[marker:k])
                break
        elif c == "," and level == 1:
            parts.append(text[marker:k])
            marker = k + 1
    else:
        return None
    values = []
    for part in parts:
        p = part.strip()
        if not p or p.startswith("..."):
            continue
        two = _blind(p).find(":")
        value = p[two + 1:].strip() if two >= 0 else p
        if not value.startswith(("{", "[")):
            values.append(value)
    return values


def _r2_nosql(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        if not _R2_CALL.search(code[i]):
            continue
        logic = context.logical[i][0]
        m = _R2_CALL.search(logic)
        if not m:
            continue
        args = _arguments(logic[m.end() - 1:])
        first = args[0].strip() if args else ""
        if not first or re.match(r"(?:async\s+)?(?:\(|function\b|[\w$]+\s*=>)", first) or "=>" in first:
            continue  # Array.prototype.find(callback) and friends
        start_index, _, own = _r7b_scope(context, i)
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        values, containers = _r2_origins(context, start_index, i) if own else (set(), set())
        if not first.startswith("{"):  # R2a: the whole filter is (parsed / merged) request data
            if _r2_value(context, first, values, containers, 0):
                output[i + 1] = True
            continue
        values_filter = _r2_filter(logic[m.end():].lstrip())
        if not values_filter:
            continue
        open_items = []
        for v in values_filter:
            if _r2_value(context, v, values, containers, 0):
                bare = re.fullmatch(r"[A-Za-z_$][\w$]*", v)
                open_items.append(not ((bare and (_r7b_typeof_guarded(context, v, start_index, i) or _protected(context, v, i)))
                                    or _r2_typed_in_route(context, v, start_index, i)))
            elif own and re.fullmatch(r"[A-Za-z_$][\w$]*", v) and not _r7b_typeof_guarded(context, v, start_index, i):
                callers = _r2_callers(context, v, i)  # R2b one level: a repository parameter
                if callers is not None:
                    open_items.append(callers)
        if open_items:
            output[i + 1] = any(open_items)
    return output


_R2_SCALAR = re.compile(r"\btype\s*:\s*(?:[\"'](?:string|integer|number|boolean)[\"']|\[(?P<l>[^\]\n]*)\])|\benum\s*:")
_R2_PART_FASTIFY = {"body": r"body", "query": r"(?:querystring|query)", "params": r"params"}
_R2_EV_SCALAR = r"\.(?:isString|isInt|isNumeric|isFloat|isBoolean|isEmail|isUUID|isMongoId|isAlphanumeric|isAlpha|isISO8601|toInt|toFloat|toBoolean)\("


def _r2_block(text: str, head: str) -> str | None:
    """Body of the first `cabeca {...}` object in texto (balanced braces, strings blanked), or None."""
    m = re.search(head + r"\s*\{", text)
    if not m:
        return None
    blind, level = _blind(text), 0
    for k in range(m.end() - 1, len(text)):
        if blind[k] == "{":
            level += 1
        elif blind[k] == "}":
            level -= 1
            if level == 0:
                return text[m.end():k]
    return None


def _r2_request_field(context: _Context, v: str, start_index: int, i: int) -> tuple[str, str] | None:
    """(request part, field) of a TS operand `req.body.f` / `request.query.f`, or of a name destructured from one."""
    m = re.fullmatch(r"\s*(?:req|request)\.(?P<p>body|query|params)(?:\?\.|\.)(?P<f>[\w$]+)\s*", v)
    if m:
        return m.group("p"), m.group("f")
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", v.strip()):
        return None
    for k in range(i - 1, start_index - 1, -1):
        d = re.match(r"\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*(?::[^=\n]{1,80})?=\s*(?:req|request)\.(?P<p>body|query|params)\b",
                     context.code[k])
        if d:
            for part in d.group("n").split(","):
                key, _, alias = part.split("=")[0].partition(":")
                if (alias or key).strip() == v.strip():
                    return d.group("p"), key.strip()
    return None


def _r2_typed_in_route(context: _Context, v: str, start_index: int, i: int) -> bool:
    """F-027: the same route validates the field as a scalar and rejects on failure: a Fastify route `schema`
    (`properties.f.type` string/integer/number/boolean or `enum`; a type list with 'object'/'array' does not count),
    or express-validator `body('f').isString()`-style chains with a `validationResult` abort in the handler. zod/Joi
    results and class-validator DTOs are not request roots for R2 (never tracked as request data)."""
    if context.language != "typescript":
        return False
    field = _r2_request_field(context, v, start_index, i)
    if field is None:
        return False
    part, f = field
    context.index.spend(LINE_COST_7B)
    route = _r2_function_route(context, start_index)
    if route is None:
        return False
    schema = _r2_block(route, r"\bschema\s*:")
    if schema is not None:
        section = _r2_block(schema, r"\b" + _R2_PART_FASTIFY[part] + r"\s*:")
        props = _r2_block(section, r"\bproperties\s*:") if section is not None else None
        definition = _r2_block(props, r"(?<![\w$])[\"']?" + re.escape(f) + r"[\"']?\s*:") if props is not None else None
        if definition is not None and _r2_def_scalar(definition):
            return True
    body = "\n".join(context.code[start_index:i + 1])
    chain = re.search(r"(?<![\w$.])" + _R2_EV_PART[part] + r"\(\s*[\"']" + re.escape(f) + r"[\"']\s*\)[^\n]*?" + _R2_EV_SCALAR,
                       route)
    aborts = re.search(r"\bvalidationResult\(", body) and re.search(
        r"if\s*\(\s*!\s*[\w$]+\.isEmpty\(\)\s*\)\s*\{?\s*(?:return|throw)\b|\.throw\(\s*\)", body)
    return bool(chain and aborts)


# express-validator location helpers: `body('f')` validates req.body.f only (`check` covers every location)
_R2_EV_PART = {"body": r"(?:body|check)", "query": r"(?:query|check)", "params": r"(?:param|check)"}
_R2_ROUTE = re.compile(r"(?<![\w$.])(?:app|fastify|server|router|instance|api)\.(?:get|post|put|patch|delete|route|all)"
                      r"\s*(?:<[^>\n]*>)?\s*\(")


def _r2_def_scalar(definition: str) -> bool:
    """Every `type:` in the field schema (anyOf/oneOf branches included) is scalar, or the field is an `enum`."""
    types = re.findall(r"\btype\s*:\s*(\[[^\]\n]*\]|[\"'][\w-]*[\"'])", definition)
    if not types:
        return re.search(r"\benum\s*:", definition) is not None and not re.search(r"\b(?:anyOf|oneOf)\s*:", definition)
    return all(re.fullmatch(r"\[?\s*(?:[\"'](?:string|integer|number|boolean|null)[\"']\s*,?\s*)+\]?", t) for t in types)


def _r2_function_route(context: _Context, start_index: int) -> str | None:
    """L1: text of the route call that owns the handler starting at line ini: the call it is an inline argument of,
    or, for a named handler, its only reference in the file when that is an argument of a route call."""
    code = context.code
    before = "\n".join(code[max(0, start_index - 80):start_index + 1])
    cutoff = max((m.end() for m in _R2_ROUTE.finditer(before)), default=None)
    if cutoff is not None:
        route = before[cutoff:]
        blind = _blind(route)
        if 1 + blind.count("(") - blind.count(")") >= 1:  # the route call is still open at the handler: inline
            return route
    function = _r7b_function(context.index, context.path, start_index)
    if function is None or function[1] != start_index:
        return None
    name = re.compile(r"(?<![\w$.])" + re.escape(function[0]) + r"(?![\w$])")
    uses = [(k, m) for k in range(len(code)) if not function[1] <= k <= function[2] for m in name.finditer(code[k])]
    context.index.spend(len(code) // 8 + 1)
    if len(uses) != 1:
        return None
    k, m = uses[0]
    if not re.match(r"\s*\)", code[k][m.end():]):
        return None
    text = "\n".join(code[max(0, k - 40):k] + [code[k][:m.start()]])
    cutoff = max((r.end() for r in _R2_ROUTE.finditer(text)), default=None)
    if cutoff is None:
        return None
    route = text[cutoff:]
    blind = _blind(route)
    return route if blind.count("(") - blind.count(")") == 0 else None


def _r2_callers(context: _Context, parameter: str, i: int) -> bool | None:
    """`parameter` is a parameter of the named function enclosing line i: whether some call of that function in the
    analysed files (same language) passes an uncoerced, unguarded request body/query value in that position; None
    when it is not a parameter. Memoized per (file, function, parameter)."""
    index = context.index
    function = _r7b_function(index, context.path, i)
    if function is None:
        return None
    name, start_index, _ = function
    memo = ("recall7b_parametro", context.path, start_index, parameter)
    if memo in index._summaries:
        return index._summaries[memo]
    index._summaries[memo] = None
    index.spend((i - start_index) // 8 + 1)
    params = _parameters(context.language, context.code, start_index, name)
    if parameter not in params or any(_reassigns(context.code[k], parameter) for k in range(start_index + 1, i)):
        return None
    position = params.index(parameter)
    key = ("recall7b_chamadores", context.lens.id, context.language, name, position)
    if key not in index._summaries:
        index._summaries[key] = False
        sites = _r7b_calls(index, context.language).get(name, ())
        call = None  # compiled on the first real call site (most helpers have none)
        for c, j in sites:
            if _r7b_function(index, c, j) is not None and _r7b_function(index, c, j)[1] == j \
                    and _r7b_function(index, c, j)[0] == name:
                continue  # the definition line itself
            index.spend(LINE_COST_7B)
            other = _r7b_context(index, context.lens, c)
            logic = other.logical[j][0]
            call = call or re.compile(r"(?<![\w$])" + re.escape(name) + r"\s*\(")
            k = call.search(logic)
            args = _arguments(logic[k.start():]) if k else []
            if len(args) <= position:
                continue
            a = args[position].strip()
            caller_start, _, own_c = _r7b_scope(other, j)
            index.spend((j - caller_start) // 8 + 1)
            values, containers = _r2_origins(other, caller_start, j) if own_c else (set(), set())
            if _r2_value(other, a, values, containers, 0) and not (
                    re.fullmatch(r"[A-Za-z_$][\w$]*", a) and (_r7b_typeof_guarded(other, a, caller_start, j)
                                                              or _protected(other, a, j))):
                index._summaries[key] = True
                break
    index._summaries[memo] = index._summaries[key]
    return index._summaries[memo]


_R2_GO_REQUEST = re.compile(r"\.(?:Query|QueryMap|PostFormMap|PostForm|Param|FormValue|QueryParam|QueryParams|FormParams|"
                           r"PostFormValue|DefaultQuery|GetQuery)\(|\b\w+\.(?:Form|PostForm|URL)\b|\.Request\.(?:Form|URL)\b")


def _r2_go_maps_decoded(code: list[str], start_index: int, i: int) -> set[str]:
    """Names of untyped maps (`map[string]interface{}`/`any`, `bson.M`) filled from the request body in [ini, i)."""
    declares = re.compile(r"\bvar\s+(?P<a>\w+)\s+(?:map\[string\](?:interface\{\}|any)|bson\.M)(?!\w)"
                         r"|(?<![\w.])(?P<b>\w+)\s*:=\s*(?:map\[string\](?:interface\{\}|any)|bson\.M)\{\}")
    maps = {m.group("a") or m.group("b") for k in range(start_index, i) for m in declares.finditer(code[k])}
    return {n for n in maps if any(re.search(r"(?:Bind\w*|Decode|Unmarshal)\([^()\n]*&" + re.escape(n) + r"\b", code[k])
                                    for k in range(start_index, i))}


def _r2_go_from_mapping(line: str, raw_value: re.Pattern | None) -> str | None:
    """`code, ok := body["code"]` / `code := body["code"]` (no type assertion to a scalar): the bound name."""
    if raw_value is None:
        return None
    m = re.match(r"\s*(?P<n>[A-Za-z_]\w*)\s*(?:,\s*\w+\s*)?:?=\s*(?P<r>[^\n]*)$", line)
    if not m or not raw_value.match(m.group("r")) or re.search(r"\]\s*\.\(\s*(?:string|int\d*|float\d*|bool)\s*\)", m.group("r")):
        return None
    return m.group("n")


_R2_GO_MAPPING_REQUEST = re.compile(r"\.(?:QueryMap|PostFormMap)\(|\.(?:Request\.)?(?:Form|PostForm)\s*[,}]|\.URL\.Query\(\)\s*[,}]")


def _r2_go_request_literal(rest: str) -> bool:
    """L1: a `bson.M{..}` literal whose KEY is a request accessor read (`bson.M{c.Query("f"): v}`: the client picks
    the field or a `$` operator), or whose value is a whole request map (`c.QueryMap(..)`, `r.Form`). A scalar
    request string as a value (`bson.M{"name": c.Query("name")}`) is not an operator object: not this sink."""
    blind = _blind(rest)
    level, start = 1, 0
    for k, c in enumerate(blind):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
            if level == 0:
                break
        elif c == ":" and level == 1 and _R2_GO_REQUEST.search(rest[start:k]):
            return True
        elif c == "," and level == 1:
            start = k + 1
    return _R2_GO_MAPPING_REQUEST.search(rest[:k + 1]) is not None


def _r2_go_mapping(context: _Context) -> dict:
    """R2a Go: `filter[k] = v` on a bson.M/bson.D of the function whose key comes from request data (directly, as a
    name bound from a request accessor, or as a range variable over request data bound by Bind/Decode/Query), or
    whose value is taken from an untyped map decoded from the request body (`body["user"]`, also inside `bson.M{..}`)."""
    output, code = {}, context.code
    for i, line in enumerate(code):
        m = re.match(r"^\s*(?P<m>[A-Za-z_]\w*)\[\s*(?P<k>[^\]\n]+?)\s*\]\s*=(?!=)\s*(?P<v>[^\n]*)", line)
        literal = re.search(r"\bbson\.M\s*\{", line) if not m else None
        if not m and not literal:
            continue
        start_index, _, own = _r7b_scope(context, i)
        if not own:
            continue
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        decoded = _r2_go_maps_decoded(code, start_index, i)
        raw_value = re.compile(r"(?<![\w.])(?:" + "|".join(map(re.escape, decoded)) + r")\s*\[") if decoded else None
        if literal:
            rest = line[literal.end():]
            derived = {n for k in range(start_index, i) for n in [_r2_go_from_mapping(code[k], raw_value)] if n}
            uses = re.compile(r":\s*(?:" + "|".join(map(re.escape, derived)) + r")\s*[,}]") if derived else None
            if raw_value is not None and (raw_value.search(rest) or (uses is not None and uses.search(rest))):
                output[i + 1] = True
            elif _r2_go_request_literal(rest):
                output[i + 1] = True
            continue
        mapping = re.escape(m.group("m"))
        if not any(re.search(r"(?<![\w.])" + mapping + r"\s*:?=\s*(?:bson\.(?:M|D)\s*\{|make\(\s*bson\.M\b)|\bvar\s+"
                             + mapping + r"\s*=?\s*bson\.(?:M|D)\b", code[k]) for k in range(start_index, i)):
            continue
        key = m.group("k")
        if _R2_GO_REQUEST.search(key) or (raw_value is not None and raw_value.search(m.group("v"))):
            output[i + 1] = True
            continue
        if not re.fullmatch(r"[a-z_]\w*", key):
            continue
        last_write = next((k for k in range(i - 1, start_index - 1, -1) if _reassigns(code[k], key)), None)
        if last_write is not None and not re.match(r"^\s*for\b", code[last_write]):
            if _R2_GO_REQUEST.search(code[last_write][code[last_write].find("=") + 1:]):  # `field := c.Query("field")`
                output[i + 1] = not _protected(context, key, i)
            continue
        for h in range(i - 1, start_index - 1, -1):
            loop = re.match(r"^\s*for\s+(?P<a>\w+)\s*(?:,\s*(?P<b>\w+)\s*)?:=\s*range\s+(?P<e>[^{\n]+?)\s*\{", code[h])
            if not loop or key not in (loop.group("a"), loop.group("b")) or _end_keys(code, h) < i:
                continue
            expr, root = loop.group("e"), re.match(r"\s*([A-Za-z_]\w*)", loop.group("e"))
            r = re.escape(root.group(1)) if root else None
            of_request = bool(_R2_GO_REQUEST.search(expr)) or bool(r and any(
                re.search(r"(?:Bind\w*|Decode|Unmarshal)\([^()\n]*&" + r + r"\b|(?<![\w.])" + r + r"\s*:?=\s*[^\n]*"
                          + _R2_GO_REQUEST.pattern, code[k]) for k in range(start_index, h)))
            if of_request:
                output[i + 1] = not _protected(context, key, i)
            break
    return output
