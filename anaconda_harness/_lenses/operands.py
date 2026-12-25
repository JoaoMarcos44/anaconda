"""Operand and receiver roles in calls and statements."""
from __future__ import annotations

import re

from .scopes import _Context, _file_context, _reassigns, _scope
from .syntax import (
    _ASSIGNMENT, _INTERPOLATION, _LITERAL_SIMPLE, _TEXTS, _arguments, _blind, _call_end, _first_argument,
    _identifiers, _without_texts,
)


def _declaration(context: _Context, i: int) -> str:
    """The sink's logical line, prefixed by a declaration left open on the previous line (`T x =` / `x :=`)."""
    logic = context.logical[i][0]
    previous = context.lines[i - 1].rstrip() if i > 0 else ""
    if previous.endswith("=") and not previous.endswith(("==", "!=", "<=", ">=")) and _ASSIGNMENT.match(previous):
        return previous + " " + logic.lstrip()
    return logic


def _mutable_field(context: _Context, value: str) -> bool:
    """`this.x`/`self.x`: a field not declared `final` in the file (any call may rebind it)."""
    m = re.fullmatch(r"(?:this|self)\.(?P<n>\w+)", value)
    if not m:
        return False
    return not any(re.search(r"\bfinal\b[^=;(\n]*\b" + re.escape(m.group("n")) + r"\s*[;=]", l) for l in context.code)


def _calls_method(line: str) -> bool:
    """The line calls something other than an exception constructor or a control keyword."""
    stripped = re.sub(r"\bnew\s+[\w.]+\s*\(|\b(?:if|for|while|switch|catch|return|throw|synchronized)\s*\(", " ", _without_texts(line))
    return re.search(r"[\w$]\s*\(", stripped) is not None


def _mutated_url(context: _Context, name: str, i: int) -> bool:
    """A URL object's host/origin parts are written (`u.host = ..`, `Object.assign(u, ..)`) in the function before
    line i: a host check made on it no longer holds."""
    start_index, _, _ = _scope(context, i)
    n = re.escape(name)
    mutation = re.compile(r"(?<![\w$.])" + n + r"\.(?:host|hostname|href|port|protocol|origin|username|password|pathname)\s*"
                         r"(?:\+)?=(?!=)|\bObject\.assign\(\s*" + n + r"\b")
    return any(mutation.search(_without_texts(context.code[j])) for j in range(start_index, i))


def _stable_derivative(context: _Context, derived: str, value: str, i: int) -> bool:
    """`derived` was last assigned from `value` before line i, and neither name is rebound from there to the sink
    (a check on `u = new URL(base)` says nothing about `base` once `base = base + path`)."""
    usage = re.compile(r"(?<![\w.$])" + re.escape(value) + r"\b")
    lines = context.lines
    for d in range(i - 1, -1, -1):
        m = _ASSIGNMENT.match(lines[d])
        if m and m.group("t") == derived:
            if not usage.search(lines[d][m.end():]):
                return False
            if any(_reassigns(lines[k], value) or _reassigns(lines[k], derived) for k in range(d + 1, i)):
                return False
            return not _mutable_field(context, value) or not any(
                _calls_method(lines[k]) for k in range(d + 1, i) if not re.search(r"(?<![\w$.])" + re.escape(derived)
                                                                                      + r"\b", lines[k]))
    return False


def _with_receivers(context: _Context, text: str, clear: re.Pattern | None, args: list[str]) -> list[str]:
    """C7-2 (injection): when the statement has data names, the receivers of its calls feed the sink too
    (`base + request.getParameter("id")`); only a plain identifier bound solely to a database driver/handle is
    left out (a call chain never is)."""
    if context.lens is None or context.lens.id != "injecao":
        return args
    assignment = _ASSIGNMENT.match(text)
    rest = text[assignment.end():] if assignment else text
    if not _identifiers(rest, clear):
        return args
    return list(dict.fromkeys(args + [r for r in _identifiers(rest, clear, True)
                                      if r not in args and not _receiver_handle(context, r)
                                      and not _qualifier(context, r)]))


_JAVA_LANG = frozenset("String Math Integer Long Short Byte Double Float Boolean Character Arrays Objects Collections "
                       "List Map Set Optional Stream Collectors System StringBuilder".split())
_GLOBALS_TS = frozenset("JSON Math Object Number String Array Date Promise Buffer Reflect Symbol BigInt Boolean".split())


def _qualifier(context: _Context, name: str) -> bool:
    """Item 2: `name` is a package/module/class qualifier, not a value: a Go import name or alias, a Python
    `import x` / `from m import x` name, a TS default / namespace / named import, a Java imported or java.lang type,
    or a TS built-in namespace object (`JSON`, `Math`, ...)."""
    if "." in name:
        return False
    file = _file_context(context)
    key = ("qualificadores",)
    if key not in file._texts:
        names: set[str] = set()
        text = "\n".join(file.lines)
        lang = context.language
        if lang == "go":
            for m in re.finditer(r"^[^\S\n]*(?:import\s+)?(?:(?P<a>[A-Za-z_]\w*)\s+)?\"(?P<p>[\w./-]+)\"\s*$", text, re.M):
                names.add(m.group("a") or m.group("p").rsplit("/", 1)[-1])
        elif lang == "python":
            for m in re.finditer(r"^[^\S\n]*import\s+([\w., ]+?)(?:\s+as\s+(\w+))?\s*$", text, re.M):
                names.update([m.group(2)] if m.group(2) else [x.strip().split(".")[0] for x in m.group(1).split(",")])
            for m in re.finditer(r"^[^\S\n]*from\s+[\w.]+\s+import\s+\(?([\w, \n]+?)\)?\s*$", text, re.M):
                for part in m.group(1).split(","):
                    parts = part.split()
                    if parts:
                        names.add(parts[-1])
        elif lang == "typescript":
            names |= _GLOBALS_TS
            for m in re.finditer(r"\bimport\s+(?:type\s+)?([^;\n]*?)\s+from\s+[\"']", text):
                names.update(re.findall(r"(?:\*\s*as\s+|\bas\s+)?([A-Za-z_$][\w$]*)", re.sub(r"\b(?:\w+\s+as)\b", " ", m.group(1))))
        elif lang == "java":
            names |= _JAVA_LANG
            names.update(re.findall(r"^[^\S\n]*import\s+(?:static\s+)?[\w.]*\.([A-Z]\w*)\s*;", text, re.M))
        file._texts[key] = " ".join(sorted(names))
    return name in file._texts[key].split()


_HANDLE_JAVA = frozenset({"Statement", "Connection", "JdbcTemplate", "EntityManager", "DataSource"})
_HANDLE_TS = frozenset({"Pool", "PoolClient", "Client", "Connection", "Database", "Knex", "Sequelize", "DataSource",
                        "EntityManager"})


def _receiver_handle(context: _Context, name: str) -> bool:
    """C7-2: `name` (optionally `this.`/`self.`) is bound, everywhere in its file, only to a database handle:
    Java a field/param/local typed Statement/Connection/JdbcTemplate/EntityManager/DataSource or assigned from
    `.createStatement()`/`.getConnection(..)`; Python the result of `x.cursor()` or `sqlite3.connect(..)` (never a
    parameter); Go a `*sql.DB`/`*sql.Tx`/`*sql.Conn`; TypeScript (extension) a param/field annotated with a driver
    type (`pool: Pool`). Anything else (call chains included) is not a handle."""
    if context.language == "go":
        field = re.fullmatch(r"[A-Za-z_]\w*\.([A-Za-z_]\w*)", name)
        if field:  # Item 2: a struct field statically typed *sql.DB/Tx/Conn (the compiler keeps every binding so)
            types = {t for l in _file_context(context).code
                     for t in re.findall(r"^\s*" + re.escape(field.group(1)) + r"\s+(\*?[\w.]+)\s*(?:`[^`\n]*`)?\s*(?://.*)?$|"
                                         r"\{\s*" + re.escape(field.group(1)) + r"\s+(\*?[\w.]+)\s*\}", l) for t in t if t}
            return bool(types) and types <= {"*sql.DB", "*sql.Tx", "*sql.Conn"}
    m = re.fullmatch(r"(?:(?:this|self)\.)?([A-Za-z_]\w*)", name)
    if m is None or context.language not in ("java", "python", "go", "typescript"):
        return False
    h = m.group(1)
    file = _file_context(context)
    key = ("receptor_handle", h)
    if key in file._searches:
        return file._searches[key]
    if file.index is not None:
        file.index.spend(len(file.code) // 8 + 1)
    file._searches[key] = _only_handle(context.language, file.code, h)
    return file._searches[key]


def _only_handle(language: str, code: list[str], h: str) -> bool:
    n = re.escape(h)
    word = re.compile(r"(?<![\w$])" + n + r"(?![\w$])")
    bindings = 0
    for line in code:
        if not word.search(line):
            continue
        if language == "java":
            types = [t.rsplit(".", 1)[-1] for t in re.findall(
                r"(?<![\w.$])([A-Za-z_][\w.]*)(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + n + r"\s*(?=[,);=:])", line)]
            if any(t not in _HANDLE_JAVA for t in types):
                return False
            bindings += len(types)
            if not types:
                assign = re.search(r"(?<![\w$.])(?:this\.)?" + n + r"\s*=(?!=)\s*([^;\n]*)", line)
                if assign:
                    if not re.match(r"[\w.]+\.(?:createStatement|getConnection)\(", assign.group(1).strip()):
                        return False
                    bindings += 1
                elif _reassigns(line, h):
                    return False
        elif language == "python":
            if re.search(r"\bdef\s+\w+\s*\(|\blambda\b|\bglobal\b|\bnonlocal\b", line):
                return False
            if re.search(r"(?:\.cursor\(\s*\)|\bsqlite3\.connect\([^()\n]{0,200}\))\s+as\s+" + n + r"\b", line) or re.match(
                    r"\s*(?:self\.)?" + n + r"\s*=\s*(?:[\w.]+\.cursor\(\s*\)|sqlite3\.connect\([^()\n]{0,200}\))\s*$", line):
                bindings += 1
            elif _reassigns(line, h):
                return False
        elif language == "typescript":  # extension: annotated like the Java typed handles, never otherwise bound
            types = re.findall(r"(?<![\w.$])" + n + r"\s*\??\s*:\s*([\w.]+)", line)
            if any(t.rsplit(".", 1)[-1] not in _HANDLE_TS for t in types):
                return False
            new = re.match(r"\s*(?:export\s+)?const\s+" + n + r"\s*=\s*new\s+(?:[\w$]+\.)?(\w+)\(", line)
            if not types and new and new.group(1) in _HANDLE_TS:
                bindings += 1  # C3 (extension): a const bound once to `new Pool(..)` of a driver type
                continue
            if not types and _reassigns(line, h):
                return False
            bindings += len(types)
        else:  # go: only typed declarations; any other binding (`:=`, `=`, tuple) is not a handle
            types = re.findall(r"(?<![\w.$])" + n + r"\s+(\*?[\w.\[\]]+)", line)
            if any(t not in ("*sql.DB", "*sql.Tx", "*sql.Conn") for t in types):
                return False
            if not types and _reassigns(line, h):
                return False
            bindings += len(types)
    return bindings > 0


def _imported_from_path(context: _Context, name: str) -> bool:
    """TS: `name` is a named import from "path"/"node:path" and no local definition shadows it."""
    context = _file_context(context)
    n = re.escape(name)
    imported = any(re.match(r"\s*import\s*\{[^}]*(?<![\w$])" + n + r"(?![\w$])(?!\s+as\b)[^}]*\}\s*from\s*[\"'](?:node:)?path[\"']",
                             line) for line in context.lines)
    shadow = any(re.search(r"\b(?:function|const|let|var|class)\s+" + n + r"\b", line) for line in context.code)
    return imported and not shadow


def _with_interpolations(text: str) -> str:
    return _TEXTS.sub(lambda m: " " + " ".join(_INTERPOLATION.findall(m.group("fc") or m.group("tc") or "")) + " ",
                       text)


_CONSTRUCTORS = frozenset(
    "format join Join Sprintf sprintf concat push_str append WriteString to_string toString str new String "
    "StringBuilder StringBuffer StringJoiner Builder strings fmt vec Vec with_capacity ArrayList LinkedList List "
    "Arrays asList of".split())
_NEUTRAL = frozenset("new mut let const var final true false True False None null nil if else".split())  # M4b
_NAME_OR_CALL = re.compile(
    r"(?<![\w$])(?P<p>[A-Za-z_$][\w$]*(?:\s*(?:\.|::)\s*[A-Za-z_$][\w$]*){0,10})"
    r"(?P<c>\s*+(?:<[^<>()\n]{0,60}>)?\s*+!?\s*+[(\[])?")


def _data_names(text: str) -> list[str] | None:
    """Data names of an expression (uppercase included), or None when it calls anything but a string builder."""
    names = []
    text = re.sub(r"\[\]\s*(?:string|int|int64|any)\s*(?=\{)", " ", text)  # Go slice literal type
    for m in _NAME_OR_CALL.finditer(_with_interpolations(text)):
        parts = re.split(r"\s*(?:\.|::)\s*", m.group("p"))
        call = m.group("c") and "[" not in m.group("c").replace("![", "(")
        if call:
            if parts[-1] not in _CONSTRUCTORS or not all(x in _CONSTRUCTORS for x in parts[:-1]):
                return None
            continue
        if parts[0] in _NEUTRAL and len(parts) == 1:
            continue
        names.append(".".join(parts))
    return names


def _call_receiver(text: str, start: int) -> str:
    """C7-2: the receiver expression right before a `.method(` match at `start` (a name path, possibly a call
    chain with balanced parentheses); "" when the call has no receiver."""
    k = start
    if k >= len(text) or text[k] != ".":
        return ""
    j, level = k - 1, 0
    while j >= 0 and k - j <= 400:
        c = text[j]
        if c in ")]":
            level += 1
        elif c in "([":
            if level == 0:
                break
            level -= 1
        elif level == 0 and not (c.isalnum() or c in "_.$"):
            break
        j -= 1
    return text[j + 1:k].strip()


def _argument_integer(text: str) -> str:
    """First argument of the first call, with separators inside string literals ignored."""
    blind = _LITERAL_SIMPLE.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0], text)
    start = blind.find("(") + 1
    return text[start:start + len(_first_argument(blind))] if start else ""


# Argument roles of well-known APIs: only these positions carry the sink's data (path, URL, query text); bodies,
# bind parameters and options do not. Any other call keeps every argument (fail closed).
_ROLES = {
    "java": ((r"\bFiles\.copy\(", "copia"),
             (r"\.(?:getForObject|getForEntity|postForObject|postForEntity|exchange)\(", (0,)),  # item 3
             (r"\bFiles\.(?:write|writeString|newOutputStream|newInputStream|newBufferedReader|newBufferedWriter|"
              r"readAllBytes|readAllLines|readString|lines|delete|deleteIfExists|createFile|createDirectories|"
              r"createDirectory)\(", (0,))),
    "go": ((r"\b(?:http|\w*(?i:client))\.(?:Get|Head|Post|PostForm)\(", (0,)),
           (r"\bhttp\.NewRequest\(", (1,)), (r"\bhttp\.NewRequestWithContext\(", (2,)),  # item 3: only the URL
           (r"\.(?:Query|QueryRow|Exec|Prepare)\(", (0,)),
           (r"\.(?:Query|QueryRow|Exec|Prepare)Context\(", "contexto")),
    "python": ((r"\b[\w.]+\.request\(", "url1"),
               (r"\brequests\.(?:get|post|put|patch|delete|head|options)\(", "url"),
               (r"\.(?:execute|executemany)\(", (0,))),
    "typescript": ((r"(?<![\w$.])fetch\(", (0,)),
                   (r"\bres\.(?:download|sendFile)\(", (0,)),
                   (r"\baxios\.(?:get|post|put|patch|delete|head)\(", (0,)),  # item 3: the URL; config/body are not  # P2f: only the path; name/options/callback are not
                   (r"\bfs\.(?:promises\.)?(?:writeFile|writeFileSync|appendFile|appendFileSync|createWriteStream)\(", (0,)),
                   (r"\.(?:query|execute)\(", (0,))),
    "rust": ((r"\.(?:execute|query|query_row|query_map)\(", (0,)),
             (r"\bfs::(?:write|File::create)\(", (0,))),
}
_NO_DATA = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe)\(")

# Item 3: request-builder parts that never choose the host (query string, headers, body, auth, timeout)
_NO_SSRF_DATA = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe|query|queryParam|queryParams|header|"
                            r"headers|json|body|bodyValue|form|multipart|bearer_auth|basic_auth|timeout|"
                            r"searchParams\s*\.\s*(?:set|append))\(")
_ARROW_HEADER = re.compile(r"(?:\basync\s+)?\(\s*(?:[\w$]+\s*(?::\s*[\w$.<>\[\]| ]{1,60})?\s*,\s*){0,6}"
                             r"(?:[\w$]+\s*(?::\s*[\w$.<>\[\]| ]{1,60})?)?\s*\)\s*(?::\s*[\w$.<>\[\]| ]{1,60})?\s*=>")

# M2b: process-builder I/O redirections carry handles, never command text (injection lens only)
_NO_INJECTION_DATA = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe|stdout|stderr|stdin)\(")


def _has_sink(context: _Context, snippet: str) -> bool:
    return any(p.search(snippet) for lang, ps in context.lens.sinks if lang == context.language for p in ps)


def _reduce_roles(context: _Context, text: str) -> str:
    """Keep only the dangerous-role arguments of the first well-known API call, and drop error-mapper closures and
    calls chained on a result (`.map_err(|e| ..)`, `.catch(e => ..)`, `.pipe(res)`)."""
    if context.language == "typescript":  # P2f: a callback's parameter list declares names, it passes no data
        text = _ARROW_HEADER.sub(" ", text)
    blind = _blind(text)
    lens_id = context.lens.id if context.lens is not None else None
    no_data = _NO_INJECTION_DATA if lens_id == "injecao" else _NO_SSRF_DATA if lens_id == "ssrf_xxe_redirect" else _NO_DATA
    for m in reversed(list(no_data.finditer(blind))):
        end = m.end() - 1 + _call_end(blind[m.end() - 1:])
        if lens_id == "ssrf_xxe_redirect" and _has_sink(context, text[m.end():end]):
            continue  # L1-3: a callback that itself requests a URL is not a builder argument
        text, blind = text[:m.start()] + text[end:], blind[:m.start()] + blind[end:]
    for pattern, role in _ROLES.get(context.language, ()):
        m = re.search(pattern, blind)
        if not m:
            continue
        opens = m.end() - 1
        end = opens + _call_end(blind[opens:])
        positions, k = [], opens + 1
        for part in _arguments(blind[opens:end]):
            positions.append((k, k + len(part)))
            k += len(part) + 1
        args = [text[a:b] for a, b in positions]
        if role == "copia":
            first = args[0].strip() if args else ""
            content = re.fullmatch(r"[A-Za-z_]\w*", first) and any(
                re.search(r"\b(?:\w*InputStream|byte\s*\[\s*\]|\w*Reader)\s+" + re.escape(first) + r"\b", line)
                for line in context.code)
            keep = (1,) if content else (0, 1)
        elif role == "contexto":
            ctx = args[0].strip() if args else ""
            keep = (1,) if re.fullmatch(r"ctx|\w+\.Context\(\)|context\.\w+\(\)", ctx) else (0, 1)
        elif role == "url1":
            named = [j for j, a in enumerate(args) if re.match(r"\s*url\s*=", a)]
            positional = len(args) > 1 and not re.match(r"\s*\w+\s*=(?!=)", _blind(args[1]))
            keep = tuple(named) or ((1,) if positional else ())
        elif role == "url":
            keep = tuple(j for j, a in enumerate(args) if (j == 0 and "=" not in _blind(a).split("(")[0])
                           or re.match(r"\s*url\s*=", a))
        else:
            keep = role
        if not args or not keep or max(keep) >= len(args) or any(
                a.lstrip().startswith("*") or a.rstrip().endswith("...") for j, a in enumerate(args) if j in keep):
            return text
        return text[:opens + 1] + ", ".join(args[j] for j in keep) + text[end - 1:]
    return text
