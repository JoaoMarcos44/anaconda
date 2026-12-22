"""Classify values using bindings, caller evidence and helper summaries."""
from __future__ import annotations

import re

from .constants import (
    _EXPR_CONFIG, _LENSES_P4, _READ_CONFIG, _config_field, _constant_literal, _ctx_file, _definition_literal,
    _lists_visible, _local_constant, _request_value, _shadowed_until, _structural_config_field, _without_config,
)
from .containment import _ROOTED, _rooted
from .guards import _allowlist, _from_helper
from .helpers import _ga_helper
from .host_checks import _host_guard
from .operands import _CONSTRUCTORS, _NEUTRAL, _call_receiver, _data_names, _qualifier, _receiver_handle
from .patterns import _JOIN_SQL
from .queries import _literal_mapping, _query_constant, _sql_compound, _without_choices_literals
from .scopes import _Context, _at_top, _file_context, _last_assignment, _reassigns, _returns, _scope
from .summaries import _all_definition_verified
from .syntax import (
    _ASSIGNMENT, _arguments, _awaited, _blind, _call_end, _parameters, _statement, _truncated_statement,
    _without_texts,
)
from .validators import (
    _character_guard, _literal_class_attribute, _literal_instance_attribute, _literal_span, _validated_helper,
    _without_signal,
)

_LENSES_SPAN = frozenset({"injecao", "caminho", "ssrf_xxe_redirect"})


def _read_mapping(context: _Context, x: str, j: int) -> bool:
    """G-B: `x` names (unshadowed) a never-mutated literal-only map, read inline (`M[k]`, `M.get(k)`): every value
    read is one of its literals or the miss token (Python raises / None, Java null, Go zero value, Rust panic).
    TypeScript is excluded: prototype keys reach non-literal members (`_literal_span` needs `Object.hasOwn`)."""
    return (context.language != "typescript" and re.fullmatch(r"[A-Za-z_]\w*", x) is not None
            and _literal_mapping(context, x) and not _shadowed_until(context, x, j))


_READ_OF_MAPPING = re.compile(
    r"(?<![\w$.])(?P<m>[A-Za-z_]\w*)\s*(?:\[\s*[^\[\]\n]{1,80}?\s*\]|\.get\(\s*(?:[^(),\n]|\([^()\n]{0,80}\)){1,120}?\s*(?:,\s*"
    r"(?:[rbu]?\"[^\"\\\n]{0,200}\"|[rbu]?'[^'\\\n]{0,200}'|-?\d{1,15})\s*)?\))")


def _without_mapping_reads(context: _Context, text: str, i: int) -> str:
    """G-B: inline reads `M[k]` / `M.get(k[, literal])` of an unshadowed never-mutated literal-only map replaced by
    `""` (TypeScript excluded, see `_read_mapping`)."""
    if context.language == "typescript":
        return text
    return _READ_OF_MAPPING.sub(lambda m: _neutral(m) if _read_mapping(context, m.group("m"), i) else m.group(0), text)


_PATH_JOIN = re.compile(r"\b(?:os\.path\.join|posixpath\.join|path\.(?:join|resolve)|filepath\.Join|Paths\.get|Path\.of)\(")

_PATH_WRAPPERS = re.compile(r"(?<![\w.$])(?:str|int|float|String|Number|Path|PurePosixPath|os\.fspath|abspath|os\.path\.abspath"
                          r"|os\.path\.normpath|path\.normalize|filepath\.Clean)\(")

_TEXT_LITERAL = re.compile(r'"(?:[^"\\\n]|\\.){0,400}"|\'(?:[^\'\\\n]|\\.){0,400}\'|`[^`]{0,400}`')
_INTERPOLATED = re.compile(r"\{\s{0,4}([A-Za-z_]\w{0,60})")


def _trusted_arguments(sinks, context: _Context, i: int) -> bool:
    """Whole-argument credit (caminho/ssrf; injection with literal/constant/finite-map parts only): every sink call
    of the statement has arguments each built only from trusted parts (`_trusted_expr`)."""
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        rest = logic[m.start():]
        opens = rest.find("(")
        if opens < 0 or not rest[:opens].strip() or "(" not in m.group(0) and opens > len(m.group(0)) + 2:
            return False
        text = rest[opens:opens + _call_end(rest[opens:])]
        if context.lens.id == "injecao":  # C7-2: the query runs on a proven handle (or a module qualifier)
            receiver = _call_receiver(logic, m.start()) if logic[m.start():m.start() + 1] == "." else ""
            if receiver and not _receiver_handle(context, receiver) and not _qualifier(context, receiver):
                return False
        args = [a for a in _arguments(text) if a.strip()]
        chain = rest[opens + len(text):]
        while (link := re.match(r"\s*\??\.\s*[A-Za-z_]\w*\s*(?:::<[^>]{0,60}>)?\(", chain)):  # builder chain: .arg(..)
            group = chain[link.end() - 1:][:_call_end(chain[link.end() - 1:])]
            args += [a for a in _arguments(group) if a.strip()]
            chain = chain[link.end() - 1 + len(group):]
        if not args or not all(_trusted_expr(context, re.sub(r"^\s*\w+\s*=(?!=)", "", a), i, 0) for a in args):
            return False
    return True


def _trusted_expr(context: _Context, expr: str, i: int, depth: int) -> bool:
    """`expr` (at line i) holds no request data: after the shared trusted-value rewrite and path/text helpers,
    each remaining name is trusted (`_protected`, or a local single top-level assignment from a trusted
    expression) and each call is a trusted helper (`_trusted_helper`, one level)."""
    if depth > 3 or context.index is None:
        return False
    start_index, _, _ = _scope(context, i)
    if i - start_index > _LOCAL_MAX_LINES:  # bounded: per-name predicates scan the scope backwards (unclosed-brace files)
        return False
    context.index.spend(len(expr) // 16 + 1)
    injection = context.lens.id == "injecao"
    text = _without_mapping_reads(context, expr, i) if injection else _without_trusted_values(context, expr, i)
    text = _PATH_WRAPPERS.sub("(", _PATH_JOIN.sub("(", text))
    if context.language == "python":
        text = re.sub(r"\s/\s", " + ", text)  # pathlib `/`
    call = re.fullmatch(r"\s*\(?\s*(?P<f>[A-Za-z_]\w*)\((?P<a>.*)\)\s*\)?\s*", text)
    if call and call.group("f") not in _CONSTRUCTORS and _trusted_helper(
            context, call.group("f"), call.group("a"), i, depth):
        return True
    names = _data_names(text)
    if names is None:
        return False
    names = list(names) + [n for t in _TEXT_LITERAL.findall(text) for n in _INTERPOLATED.findall(t)]  # {p}, ${p}
    for x in names:
        if x in _NEUTRAL:
            continue
        if injection and not (_constant_literal(context, x) and not _shadowed_until(context, x, i)) \
                and not (_assigned_in_scope(context, x, start_index, i) and _literal_span(context, x, i)):
            if not _trusted_local(context, x, i, depth):
                return False
            continue
        if not injection and not _protected(context, x, i) and not _trusted_local(context, x, i, depth):
            return False
    return True


_LOCAL_MAX_LINES = 400


def _assigned_in_scope(context: _Context, x: str, start_index: int, i: int) -> bool:
    """Cheap pre-check: some line of [ini, i) assigns `x` (parameters never do)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    pattern = re.compile(r"(?<![\w$.])" + re.escape(x) + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])")
    return any(pattern.search(context.code[k]) for k in range(start_index, i))


def _trusted_local(context: _Context, x: str, i: int, depth: int) -> bool:
    """`x` is a local bound once, at the top level of its function before line i, from a trusted expression."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    start_index, _, own = _scope(context, i)
    if not own or i - start_index > _LOCAL_MAX_LINES:  # bounded backward scan (unclosed-brace files)
        return False
    context.index.spend((i - start_index) // 8 + 1)
    v = re.escape(x)
    bindings = [k for k in range(start_index, i) if re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + v
                                                     + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])", context.code[k])]
    if len(bindings) != 1 or any(_reassigns(context.code[k], x) for k in range(start_index, i) if k != bindings[0]):
        return False
    k = bindings[0]
    if not _at_top(context, k, i) or _truncated_statement(context.lines, k):
        return False
    m = re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + v + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                 _statement(context.lines, k))
    return bool(m) and _trusted_expr(context, m.group("r"), k, depth + 1)


def _trusted_helper(context: _Context, f: str, arguments: str, i: int, depth: int) -> bool:
    """Trusted-helper return: the single analysed definition of `f` (same language), every argument at THIS call
    trusted, and every return expression of its body trusted with its parameters taken as trusted. Helpers called
    inside it are not followed further (one level); memoized per (lens, file, helper)."""
    if depth >= 3 or context.index is None:  # the helper body is judged at depth 3: no nested helpers
        return False
    args = [a for a in _arguments("(" + arguments + ")") if a.strip()] if arguments.strip() else []
    if not all(_trusted_expr(context, a, i, depth + 1) for a in args):
        return False
    defs = context.index.defs(context.language, f)
    if len(defs) != 1:
        return False
    c, start_index, params, body = defs[0]
    if len(params) != len(args):
        return False
    key = ("ajudante_confiavel", context.lens.id, c, f)
    project_index = context.index
    if key not in project_index._summaries:
        project_index._summaries[key] = False  # recursion guard
        returns = _returns(context.language, body)
        target = _ctx_file(context, c) if c != context.path else _file_context(context)
        ok = bool(returns)
        for r, e, _ in returns or ():
            expr = e
            for p in params:  # the parameters carry this call's trusted arguments
                expr = re.sub(r"(?<![\w$.])" + re.escape(p) + r"(?![\w$])", '""', expr)
            if not _trusted_expr(target, expr, min(start_index + r, len(target.code) - 1), 3):
                ok = False
                break
        project_index._summaries[key] = ok
    return project_index._summaries[key]


def _neutral(m: re.Match) -> str:
    """The literal standing for a trusted value: `0` inside an interpolation (`{..}` / `${..}`), else `""`."""
    before = m.string[:m.start()].rstrip()
    return "0" if before.endswith("{") else '""'


_ATTRIBUTES_OF_ID = r"(?:id|pk|uuid|tenant_id|tenantId|org_id|orgId|user_id|userId)"
_PRINCIPAL = {  # G-D: the session principal object of each framework, then an id-like attribute
    "python": re.compile(r"(?<![\w.])(?P<o>current_user|request\.user|g\.user)\.(?P<a>" + _ATTRIBUTES_OF_ID + r")\b(?!\s*(?:\(|=(?!=)))"),
    "typescript": re.compile(r"(?<![\w.$])(?P<o>req\.user|request\.user|ctx\.state\.user)\s*[!?]?\s*\??\.(?P<a>"
                             + _ATTRIBUTES_OF_ID + r")\b(?!\s*(?:\(|=(?!=)))"),
}


def _trusted_principal(context: _Context, obj: str) -> bool:
    """G-D: the principal object is never (re)bound in the analysed files of the language from request data (a
    session/DB load like `g.user = load(session[..])` is fine); `current_user` is never rebound at all. Cycle 9:
    the binding statement is judged with a local walk (`_request_value`: one intermediate variable no longer
    launders a header, and an unverified `jwt.decode(..)` is request data)."""
    if context.index is None:
        return False
    key = ("principal", context.language, obj)
    project_index = context.index
    if key not in project_index._summaries:
        assign = re.compile(r"(?<![\w.$])" + re.escape(obj).replace("\\.", r"\s*\.\s*") + r"\s*(?::[^=\n]{1,60})?=(?![=>])(?P<r>.*)")
        ok = True
        for c in sorted(project_index.with_word(obj.rsplit(".", 1)[-1])):
            if project_index.files[c][0] != context.language:
                continue
            code = project_index.code(c)
            project_index.spend(len(code) // 8 + 1)
            for k, line in enumerate(code):
                a = assign.search(line)
                if a and (obj == "current_user" or _request_value(
                        _ctx_file(context, c) if c != context.path else _file_context(context),
                        _statement(project_index.files[c][1], k), k)):
                    ok = False
        project_index._summaries[key] = ok
    return project_index._summaries[key]


def _without_principal(context: _Context, text: str) -> str:
    pattern = _PRINCIPAL.get(context.language)
    if pattern is None:
        return text
    return pattern.sub(lambda m: _neutral(m) if _trusted_principal(context, m.group("o")) else m.group(0), text)


_PAYLOAD_ORM = re.compile(  # a single persisted entity loaded by the ORM (its primary key is server-generated)
    r"\s*(?:[A-Z]\w*\.query(?:\.\w+\([^\n]*?\))*\.(?:first|one|one_or_none|first_or_404|get|get_or_404)\([^\n]*\)"
    r"|[A-Z]\w*\.objects(?:\.\w+\([^\n]*?\))*\.(?:get|first|last)\([^\n]*\)"
    r"|get_object_or_404\(\s*[A-Z]\w*\b[^\n]*\)|(?:db\.)?session\.get\(\s*[A-Z]\w*\s*,[^\n]*\))\s*$")


def _without_entity_id(context: _Context, text: str, i: int) -> str:
    """G-D (sibling): `obj.id` / `obj.pk` where obj is last bound, at the top level of the function before line i,
    to one ORM-loaded entity (SQLAlchemy `Model.query...first()`, Django `Model.objects...get()`,
    `get_object_or_404(Model, ..)`, `session.get(Model, ..)`) and never rebound otherwise (Python). Cycle 9: never
    `obj.uuid` (a uuid column is often client-supplied: `Model.create(uuid=request.json[..])`)."""
    if context.language != "python":
        return text

    def swap(m: re.Match) -> str:
        obj = m.group("o")
        start_index, _, own = _scope(context, i)
        k = _last_assignment(context, obj, start_index, i) if own else None
        if k is None or not _at_top(context, k, i):
            return m.group(0)
        a = re.match(r"\s*" + re.escape(obj) + r"\s*(?::[^=\n]{1,60})?=(?!=)(?P<r>.*)$", _statement(context.code, k))
        return _neutral(m) if a and _PAYLOAD_ORM.fullmatch(a.group("r")) else m.group(0)
    return re.sub(r"(?<![\w.])(?P<o>[a-z_]\w*)\.(?:id|pk)\b(?!\s*(?:\(|=(?!=)|\.))", swap, text)


def _without_trusted_values(context: _Context, text: str, i: int) -> str:
    """Shared trusted-value rewrite (every lens but segredos): G-B literal-map reads, G-D session-principal ids,
    and (P4 lenses only, so SQL text keeps being judged) G-E inline operator config reads, each replaced by `""`."""
    if context.lens is None or context.lens.id not in _LENSES_SPAN:
        return text
    text = _without_entity_id(context, _without_principal(context, _without_mapping_reads(context, text, i)), i)
    return _without_config(text, context, i) if context.lens.id in _LENSES_P4 else text


_INTEGER_JAVA = r"(?:long|int|short|byte|Long|Integer|Short|Byte)"
_WORDS_NOT_TYPE = frozenset("return case throw else new yield assert await go defer var const range in".split())
_INTEGER_GO = r"(?:u?int(?:8|16|32|64)?|uintptr)"
_INTEGER_RS = r"(?:[ui](?:8|16|32|64|128|size))"


def _typed_integer(context: _Context, x: str, j: int) -> bool:
    """caminho/ssrf (not argv nor SQL): every declaration of `x` in its function (parameters included) has a
    static integer type (Java primitive/boxed integers, Go ints, Rust ints, `web::Path<int>` extractor); the
    compiler keeps every later assignment integer-typed."""
    if context.language not in ("java", "go", "rust") or not re.fullmatch(r"[A-Za-z_]\w*", x):
        return False
    if context.language == "rust" and _without_signal(context, x, j):
        return True
    start_index, end, own = _scope(context, j)
    if not own:
        return False
    v = re.escape(x)
    kind = {"java": r"(?<![\w.$])(?P<t>[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])*)\s+" + v + r"\s*(?=[,);=:])",
            "go": r"(?<![\w.])" + v + r"\s+(?P<t>\*?[\w.\[\]]+)\s*[,)=]",
            "rust": r"(?<![\w.])(?:mut\s+)?" + v + r"\s*:\s*(?P<t>&?[\w:<>]+)"}[context.language]
    integer = {"java": _INTEGER_JAVA, "go": _INTEGER_GO, "rust": _INTEGER_RS}[context.language]
    seen = 0
    for l in context.code[start_index:j + 1]:
        for m in re.finditer(kind, l):
            if m.group("t") == "var":
                return False  # cycle 9: Java `var x = ..` / `final var x` is typed by its value, not an integer
            if m.group("t") in _WORDS_NOT_TYPE:
                continue  # `return x;`, `case x:`, `throw x;`: x is used, not declared
            if not re.fullmatch(integer, m.group("t")):
                return False
            seen += 1
        if context.language == "go" and re.search(r"(?<![\w.])" + v + r"\s*(?:,\s*\w+\s*)?:=", l):
            if not re.search(r"(?<![\w.])" + v + r"\s*,\s*\w+\s*:=\s*strconv\.(?:Atoi|ParseInt|ParseUint)\(", l):
                return False  # a Go short declaration types x from its value: only the integer parsers are known
            seen += 1
        if context.language == "rust" and re.search(r"\blet\s+(?:mut\s+)?" + v + r"\b(?!\s*:)", l):
            return False  # an inferred Rust binding
    return seen > 0


def _protected(context: _Context, value: str, i: int) -> bool:
    memo = ("protegido", value, i)
    if memo not in context._searches:
        context._searches[memo] = False

        def own(x: str, j: int) -> bool:
            if context.lens.id == "caminho" and context.language == "go" and _from_rooted(context, x, j):
                return True
            # an immutable literal-only collection of the file is itself constant data
            if re.fullmatch(_lists_visible(context, j), x):
                return True
            if context.lens.id in _LENSES_P4 and not _shadowed_until(context, x, j) and (
                    _definition_literal(context, x, _EXPR_CONFIG) is not None or _config_field(context, x)
                    or _structural_config_field(context, x)):
                return True  # P4: a constant or field bound only from env/config reads (operator data)
            if context.lens.id in _LENSES_SPAN and (_literal_span(context, x, j) or _read_mapping(context, x, j)):
                return True  # C1/G-B: the value is one of a finite set of literals (every lens but segredos)
            if context.lens.id in _LENSES_P4 and _typed_integer(context, x, j):
                return True  # a statically integer-typed value cannot carry path/URL text
            if context.lens.id == "ssrf_xxe_redirect" and _host_guard(context, x, j):
                return True  # the URL's parsed host is checked against a literal allowlist, with exit
            if context.lens.id == "injecao" and _character_guard(context, x, j):
                return True  # C5: an allowed-character predicate with exit dominates the use
            if context.lens.id == "injecao" and _validated_helper(context, x, j):
                return True  # C4/C5: returned by a helper that format-checks its input and fails otherwise
            if context.lens.id != "segredos" and (_literal_class_attribute(context, x)
                                                    or _literal_instance_attribute(context, x)):
                return True  # FA2: a class attribute bound only to a literal, never rebound
            if context.lens.id == "caminho" and _local_constant(context, x) and not _shadowed_until(context, x, j):
                return True  # FA1: a module constant derived only from the source file's location
            if context.lens.id != "segredos" and _constant_literal(context, x) \
                    and not _shadowed_until(context, x, j):
                return True  # M2a (for the secrets lens a literal constant is the finding itself)
            if _ga_helper(context, x, j):
                return True  # G-A (cycle 8): checked result of an analysed helper
            return (_allowlist(context, x, j) or _from_helper(context, x, j)
                    or (context.lens.id == "injecao" and _sql_compound(context, x, j))
                    or _all_definition_verified(context, x, j))

        result = own(value, i)
        if not result:
            start_index, _, scope_own = _scope(context, i)
            k = _last_assignment(context, value, start_index, i) if scope_own else None
            m = _ASSIGNMENT.match(context.code[k]) if k is not None else None
            if m and m.group("t") == value and _at_top(context, k, i):
                # M5: the whole logical statement (continuation lines included); a name only selecting between two
                # literals carries no data; an origin may also be reverse-credited (K9)
                right = _without_choices_literals(_statement(context.lines, k)[m.end():])
                trusted = _without_trusted_values(context, right, k)
                if trusted != right:  # G-B/D/E: literal-map reads, principal/entity ids and config carry no data
                    right = trusted
                    joined_names = _data_names(_PATH_JOIN.sub("(", right))  # a join of trusted parts is trusted
                    if joined_names is not None and all(x != value and own(x, k) for x in joined_names):
                        result = True
                if context.lens.id in _LENSES_P4 and _READ_CONFIG.search(right):
                    # P4: env/config reads are operator data; with only those (and literals) the value is credited
                    right = _without_config(right, context, k)
                    if _data_names(right) == []:
                        result = True
                origins = _data_names(right)
                origins = [x for x in origins or () if x != value]
                result = result or (bool(origins) and all(own(o, k) or _all_callers_protected(context, o, k) for o in origins))
        if not result:  # cycle 8: a Java try-with-resources stream over a proven buffer
            result = _resource_java(context, value, i)
        if not result:
            result = _all_callers_protected(context, value, i)
        context._searches[memo] = result
    return context._searches[memo]


def _private(context: _Context, name: str, start_index: int) -> bool:
    """The function defined at line ini can only be reached through direct calls in its own file: a Java `private`
    method in a file without reflection, or a non-exported top-level function of a TS/JS ES module without
    CommonJS exports or eval. Never decorated/annotated. Go (package-visible), Python (`_name` is a convention,
    importable and reachable by dynamic dispatch) and Rust (child modules, `include!`, `#[path]`, macros) get no
    credit: unanalysed files may call them (no closed world)."""
    lang, code = context.language, context.code
    head = _without_texts(code[start_index])
    previous = next((code[j].strip() for j in range(start_index - 1, -1, -1) if code[j].strip()), "")
    if previous.startswith(("@", "#[")) and not previous.startswith("#[inline"):
        return False
    text = "\n".join(code)
    if lang == "java":
        reflection = re.compile(r"\b(?:getDeclaredMethods?|setAccessible|invoke|getMethods?|MethodHandles)\b")
        index = context.index
        if not re.search(r"\bprivate\b", head) or reflection.search(text):
            return False
        if index is None:
            return True
        if ("reflexao_java",) not in index._summaries:  # reflection anywhere in the analysed Java files
            index.spend(sum(len(lines) for l, lines in index.files.values() if l == "java") // 8)
            index._summaries[("reflexao_java",)] = any(
                reflection.search("\n".join(index.code(c))) for c, (l, _) in index.files.items() if l == "java")
        return not index._summaries[("reflexao_java",)]
    if lang == "typescript":
        n = re.escape(name)
        return (bool(re.match(r"(?:async\s+)?function\s*\*?\s*" + n + r"\b", code[start_index]))
                and any(re.match(r"(?:import|export)\b", line) for line in code)
                and not re.search(r"\bmodule\.exports\b|(?<![\w$.])exports\s*(?:\.|\[)|\beval\s*\(|\bnew\s+Function\b"
                                  r"|\bFunction\s*\(", text)
                and not re.search(r"\bexport\s*(?:default\s+" + n + r"\b|\{[^}]*\b" + n + r"\b)", text))
    return False


def _all_callers_protected(context: _Context, value: str, i: int) -> bool:
    """`value` is a never-reassigned parameter of a private function referenced only by direct calls in its own
    file, and every call site passes a literal or a value protected at that call site."""
    start_index, end, own = _scope(context, i)
    if not own or context.index is None or context.path not in context.index.files:
        return False
    if _last_assignment(context, value, start_index, i) is not None:
        return False
    names = [n for n, a, _ in context.index.functions(context.path) if a == start_index]
    if len(names) != 1:
        return False
    name = names[0]
    if sum(1 for n, _, _ in context.index.functions(context.path) if n == name) != 1:
        return False
    params = _parameters(context.language, context.code, start_index, name)
    if value not in params or not _private(context, name, start_index):
        return False
    position = params.index(value)
    ref = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
    if context.index.cited_outside(name, context.path):
        return False
    calls = []
    for j, line in enumerate(context.code):
        blind = _blind(line)
        for m in ref.finditer(blind):
            if j == start_index:
                continue
            before = blind[:m.start()]
            if not blind[m.end():].lstrip().startswith("(") or re.search(r"(?:::|\bfunction|\bdef|\bfn|\bfunc)\s*$", before):
                return False
            if before.rstrip().endswith(".") and not re.search(r"\b(?:this|self)\s*\.\s*$", before):
                return False
            if start_index <= j <= end:
                return False  # recursion
            calls.append((j, m.start()))
    if not calls:
        return False
    for j, start in calls:
        blind = _blind(context.code[j])[start:]
        opens = blind.find("(")
        positions, k = [], opens + 1
        for part in _arguments(blind[opens:opens + _call_end(blind[opens:])]):
            positions.append((k, k + len(part)))
            k += len(part) + 1
        if position >= len(positions):
            return False
        a, b = positions[position]
        argument = context.code[j][start + a:start + b].strip()
        if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\d+", argument):
            continue
        if _query_constant(context, argument, j):
            continue
        if not re.fullmatch(r"[A-Za-z_]\w*", argument) or not _protected(context, argument, j):
            return False
    return True


_CALL_LOCAL = re.compile(r"(?<![\w$.])((?:self|this)\.)?([a-z_]\w*)\s*\(")


def _without_helpers(context: _Context, text: str, line: int) -> tuple[str, bool]:
    """Remove calls to local helpers whose every returned value is checked for the lens."""
    removed, k = False, 0
    while k < len(text):
        m = _CALL_LOCAL.search(text, k)
        if not m:
            break
        if context.index.summary(context.lens, context.language, m.group(2), context.path,
                                  m.group(1), line,
                                  _awaited(text, m.start(), m.start() + _call_end(text[m.start():]))).returns_value:
            end = m.start() + _call_end(text[m.start():])
            text, removed = text[:m.start()] + " " + text[end:], True
            k = m.start() + 1
        else:
            k = m.end()
    return text, removed


def _from_rooted(context: _Context, value: str, i: int) -> bool:
    """`value` was last assigned (dominating line i) exactly a rooted clean join of a constant base."""
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    if k is None or not _at_top(context, k, i):
        return False
    logic = context.logical[k][0]
    m = _ASSIGNMENT.match(logic)
    return bool(m) and m.group("t") == value and re.fullmatch(r"\s*" + _ROOTED.pattern + r"\s*;?\s*",
                                                                logic[m.end():]) is not None \
        and _rooted(context, logic[m.end():]).strip() == '"/"'


def _join_constant(context: _Context, argument: str, i: int) -> bool:
    """The query text is only literals joined with `.join(X)` where X is an immutable literal-only collection of
    the file or a composed list proven at the sink (literals/allowlisted parts only)."""
    lists = _lists_visible(context, i)
    join_calls = list(_JOIN_SQL.finditer(argument))
    if not join_calls or not all(re.fullmatch(lists, x) or _protected(context, x, i)
                              for x in (next(g for g in m.groups() if g) for m in join_calls)):
        return False
    rest = _JOIN_SQL.sub(" ", argument)
    return _data_names(rest) == [] and not re.search(r"[\w$]\s*[(\[]", _without_texts(rest))


def _resource_java(context: _Context, value: str, i: int) -> bool:
    """`value` is the single resource of a Java `try (T valor = new XStream(new ByteArrayInputStream(x)))` header, or a
    top-level `T valor = new XStream(..)` declaration (its last binding before line i): it carries exactly the bytes of `x`, so it is protected when `x` is at that header."""
    if context.language != "java" or context.index is None:
        return False
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    m = re.match(r"^\s*(?P<t>try\s*\(\s*)?(?:final\s+)?[\w.<>]+\s+" + re.escape(value) + r"\s*=\s*(?P<r>.+?)"
                 r"(?(t)\)\s*\{?|;)\s*$", context.code[k]) if k is not None else None
    if not m or (not m.group("t") and not _at_top(context, k, i)):
        return False
    e = m.group("r").strip()
    for _ in range(6):
        d = re.fullmatch(r"new\s+(?:ObjectInputStream|ByteArrayInputStream|BufferedInputStream|GZIPInputStream|"
                         r"InflaterInputStream)\(\s*(?P<x>.+)\s*\)", e)
        if not d:
            break
        e = d.group("x").strip()
    return e != m.group("r").strip() and re.fullmatch(r"[A-Za-z_]\w*", e) is not None and _protected(context, e, k)
