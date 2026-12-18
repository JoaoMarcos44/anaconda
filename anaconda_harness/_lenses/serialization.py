"""Resolve serialized types across modules."""
from __future__ import annotations

import posixpath
import re

from .call_sites import LINE_COST_7B, _r7b_scope, _r7b_starts
from .scopes import _Context
from .syntax import _DEFINITIONS, _arguments, _end_keys, _end_python, _indent, _without_texts

# --- R4: a value of a secret-bearing auto-serializable type serialized into a response (segredos) ---
_R4_SECRET = re.compile(r"(?i)(?:pass(?:wd|word|phrase)|senha|secret|segredo|api_?key|apikey|access_?key|private_?key|"
                         r"priv_?key|signing_?key|encryption_?key|client_?secret|credential|credencial|"
                         r"token(?!_?(?:types?|count|limit|len|ids?|expir\w*|ttl)$))")

# a secret-named field that only describes the secret (a flag, a counter, a timestamp, a policy) carries none
_R4_NAME_INERT = re.compile(r"(?:At|Expired|Changed|Set|Required|Enabled|Count|Hint|Policy|Length|Type|Types|Expiry|"
                             r"Expires|Ttl)$|_(?:at|expired|changed|set|required|enabled|count|hint|policy|length|type|"
                             r"types|expiry|expires|ttl)$")
_R4_TYPE_INERT = re.compile(
    r"^\s*(?:Option<|Optional<|Optional\[|\*|&)?\s*(?:bool|boolean|Boolean|int|long|short|byte|Integer|Long|Short|"
    r"Double|Float|double|float|BigDecimal|BigInteger|i8|i16|i32|i64|i128|isize|u16|u32|u64|u128|usize|f32|f64|"
    r"int\d*|uint\d*|float\d+|Instant|LocalDateTime|LocalDate|OffsetDateTime|ZonedDateTime|Date|Timestamp|Duration|"
    r"time\.Time|time\.Duration|(?:chrono::)?DateTime<[^<>]*>|NaiveDateTime|NaiveDate|datetime|date|timedelta)"
    r"\s*[>\]]?\s*$")
_R4_RESPONSE = {
    "rust": re.compile(r"(?<![\w:])Json\(|\bserde_json::to_(?:string|string_pretty|vec|value|writer)\(|"
                       r"\bHttpResponse::\w+\(\)\s*\.json\("),
    "go": re.compile(r"\.(?:JSON|IndentedJSON|JSONP|PureJSON|SecureJSON)\(\s*[^,()\n]+,|\bjson\.NewEncoder\([^()\n]*\)\.Encode\("),
    "java": re.compile(r"\bResponseEntity\.ok\(|\bResponseEntity\.(?:status\([^()\n]*\)|created\([^()\n]*\)|accepted\(\))"
                       r"\s*\.body\("),
    "python": re.compile(r"\bjsonify\(|\bJSONResponse\("),
}
_R4_REF = re.compile(r"(?:(?P<q>[A-Za-z_][\w.]*)\.)?(?P<t>[A-Z]\w*)")


def _r4_field_secret(name: str, kind: str) -> bool:
    return bool(_R4_SECRET.search(name)) and not _R4_NAME_INERT.search(name) and not _R4_TYPE_INERT.match(kind)


def _r4_package(index, path: str) -> str:
    """Package of a file: Java `package` declaration, else its directory (Go); Python/Rust: the file itself."""
    lang = index.files[path][0]
    if lang == "java":
        for line in index.code(path)[:60]:
            p = re.match(r"\s*package\s+([\w.]+)\s*;", line)
            if p:
                return p.group(1)
    if lang in ("java", "go"):
        return posixpath.dirname(path.replace("\\", "/"))
    return path


def _r4_imported(index, path: str) -> dict[str, str]:
    """Java: simple name -> package of each single-type import of the file."""
    key = ("recall7b_importados", path)
    if key not in index._summaries:
        output = {}
        if index.files[path][0] == "java":
            for line in index.code(path)[:200]:
                m = re.match(r"\s*import\s+([\w.]+)\.([A-Z]\w*)\s*;", line)
                if m:
                    output[m.group(2)] = m.group(1)
        index._summaries[key] = output
    return index._summaries[key]


def _r4_resolver(index, language: str, package: str, path: str, q: str | None, name: str) -> list[tuple[str, str]]:
    """Index keys a type reference resolves to: an explicit qualifier, then a Java import, then the same package;
    a single candidate; else every candidate (ambiguous, unresolvable: fail closed)."""
    types = _r4_types(index, language)
    candidates = types["por_nome"].get(name, [])
    if not candidates:
        return []
    if q and language == "go":
        return _r4_go_qualified(index, path, q.split(".")[-1], candidates)
    if q and language == "java":
        external = q.split(".")[-1]
        if external[:1].isupper():  # L2: a nested type `Outer.Inner`, indexed under that dotted name
            nested = types["por_nome"].get(external + "." + name, [])
            imported = _r4_imported(index, path).get(external) if path in index.files else None
            if imported is not None:
                return [k for k in nested if k[0] == imported]
            return [k for k in nested if k[0] == package] or nested
        return [k for k in candidates if k[0] == q]
    imported = _r4_imported(index, path).get(name) if path in index.files else None
    if imported is not None:  # a Java single-type import shadows same-package types
        return [k for k in candidates if k[0] == imported]
    same = [k for k in candidates if k[0] == package]
    return same or candidates


def _r4_go_name_package(index, directory: str) -> str:
    """Go `package` clause of the analysed files in a directory (its basename when none is found)."""
    key = ("recall7b_go_pacote", directory)
    if key not in index._summaries:
        name = posixpath.basename(directory)
        for c, (lang, _) in index.files.items():
            if lang == "go" and posixpath.dirname(c.replace("\\", "/")) == directory:
                p = next((m.group(1) for l in index.code(c)[:40] for m in [re.match(r"\s*package\s+(\w+)", l)] if m), None)
                if p:
                    name = p
                    break
        index._summaries[key] = name
    return index._summaries[key]


def _r4_go_imports(index, path: str) -> list[tuple[str | None, str]]:
    """(alias or None, import path) of each import of a Go file."""
    key = ("recall7b_go_importacoes", path)
    if key not in index._summaries:
        output, block = [], False
        for line in index.code(path)[:200]:
            if re.match(r"\s*import\s*\(\s*$", line):
                block = True
                continue
            if block and re.match(r"\s*\)", line):
                block = False
                continue
            m = re.match(r"\s*(?:import\s+)?(?P<a>[A-Za-z_]\w*|\.)?\s*\"(?P<p>[^\"\n]+)\"", line)
            if m and (block or re.match(r"\s*import\b", line)):
                output.append((m.group("a"), m.group("p")))
        index._summaries[key] = output
    return index._summaries[key]


def _r4_go_qualified(index, path: str, q: str, candidates: list) -> list:
    """L2: a Go qualifier resolved through the file's imports: an alias names its import, else the imported
    directory's `package` clause does (versioned dirs `models/v2` keep package `models`); the import path matches a
    type's directory by its trailing path segments. Without a matching import: the directory basename or package."""
    def matches_package(path_imp: str, directory: str) -> bool:
        return path_imp == directory or path_imp.endswith("/" + directory) or (
            posixpath.basename(path_imp) == posixpath.basename(directory) and bool(directory))
    imports = _r4_go_imports(index, path) if path in index.files else []
    output = []
    for alias, path_imp in imports:
        for k in candidates:
            if matches_package(path_imp, k[0]) and (alias or _r4_go_name_package(index, k[0])) == q and k not in output:
                output.append(k)
    if output or imports and any(a == q for a, _ in imports):
        return output
    return [k for k in candidates if posixpath.basename(k[0]) == q or _r4_go_name_package(index, k[0]) == q]


def _r4_types(index, language: str) -> dict:
    """Auto-serializable types of every analysed file of the language, keyed by (package, name): which carry a
    secret-named serialized field, directly or through a field of another such type (cached; 1/8 unit per line,
    one unit per type per fixpoint round)."""
    key = ("recall7b_tipos", language)
    if key not in index._summaries:
        types = {"por_nome": {}, "segredo": set()}
        index._summaries[key] = types  # set before resolution below (which reads `por_nome`)
        direct, refs = {}, {}
        for c, (lang, _) in index.files.items():
            if lang != language:
                continue
            code = index.code(c)
            index.spend(len(code) // 8 + 1)
            package = _r4_package(index, c)
            for name, fields in _R4_PARSERS[language](code):
                k = (package, name)
                types["por_nome"].setdefault(name, [])
                if k not in types["por_nome"][name]:
                    types["por_nome"][name].append(k)
                direct[k] = direct.get(k, False) or any(_r4_field_secret(f, t) for f, t in fields)
                refs.setdefault(k, []).extend((c, m.group("q"), m.group("t")) for _, t in fields
                                              for m in _R4_REF.finditer(t))
        nested = {k: {r for c, q, t in sequence for r in _r4_resolver(index, language, k[0], c, q, t)}
                     for k, sequence in refs.items()}
        secret = {k for k, d in direct.items() if d}
        changed = True
        while changed:
            index.spend(len(nested) + 1)
            new = {k for k, ts in nested.items() if k not in secret and ts & secret}
            secret |= new
            changed = bool(new)
        types["segredo"] = secret
    return index._summaries[key]


def _r4_rust(code: list[str]):
    serializable, deriving = False, None
    for i, line in enumerate(code):
        if deriving is not None or re.match(r"\s*#\[derive\(", line):  # derive lists may span lines
            deriving = (deriving or "") + " " + line
            if ")]" in line:
                serializable = serializable or bool(re.search(r"\bSerialize\b", deriving))
                deriving = None
            continue
        if re.match(r"\s*#\[", line) or not line.strip():
            continue
        m = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+(?P<n>\w+)[^{;(\n]*\{\s*$", line)
        if m and serializable:
            fields, skip = [], False
            for line_c in code[i + 1:_end_keys(code, i)]:
                if re.match(r"\s*#\[serde\([^\n]*\bskip(?:_serializing)?\b(?!_)", line_c):
                    skip = True
                    continue
                if not re.match(r"^\s*(?:pub\S*\s+)?[a-z_]\w*\s*:", line_c):
                    continue
                f = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?(?P<f>[a-z_]\w*)\s*:\s*(?P<t>.+?),?\s*$", line_c)
                if f and not skip:
                    fields.append((f.group("f"), f.group("t")))
                skip = False  # any field-like line consumes the attribute
            yield m.group("n"), fields
        serializable = False


def _r4_go(code: list[str]):
    for i, line in enumerate(code):
        m = re.match(r"\s*type\s+(?P<n>\w+)\s+struct\s*\{\s*$", line)
        if not m:
            continue
        fields = []
        for line_c in code[i + 1:_end_keys(code, i)]:
            if re.search(r"\bjson:\"-\"", line_c):
                continue
            f = re.match(r"\s*(?P<fs>[A-Z]\w*(?:\s*,\s*[A-Z]\w*)*)\s+(?P<t>[^\x60\n]+?)\s*(?:\x60[^\x60\n]*\x60)?\s*$", line_c)
            e = re.match(r"\s*\*?(?P<t>[A-Z][\w.]*)\s*(?:\x60[^\x60\n]*\x60)?\s*$", line_c)
            if f:
                fields += [(n.strip(), f.group("t")) for n in f.group("fs").split(",")]
            elif e:
                fields.append(("", e.group("t")))
        yield m.group("n"), fields


_R4_JSONIGNORE = re.compile(r"@JsonIgnore\b(?!Properties)|\bWRITE_ONLY\b")


def _r4_java_annotations(body: list[str], k: int) -> str:
    """The annotation lines immediately above line k (up to the previous `;`, `{` or `}`) plus line k itself."""
    parts, j = [body[k]], k - 1
    while j >= 0:
        if re.match(r"\s*(?:$|//|/\*|\*)", body[j]):  # L2: comment and blank lines between annotation and field
            j -= 1
            continue
        if _without_texts(body[j]).rstrip().endswith((";", "{", "}")):
            break
        parts.append(body[j])
        j -= 1
    return " ".join(reversed(parts))


def _r4_java(code: list[str]):
    external: list[tuple[int, str]] = []  # (end line, dotted name) of the enclosing classes (L2: nested types)
    for name, fields, i, end in _r4_java_classes(code):
        external = [(f, n) for f, n in external if f >= i]
        yield name, fields
        if external:
            yield external[-1][1] + "." + name, fields
        external.append((end, (external[-1][1] + "." if external else "") + name))


def _r4_java_classes(code: list[str]):
    for i, line in enumerate(code):
        m = re.match(r"\s*(?:(?:public|private|protected|static|final|abstract)\s+)*(?:class|record)\s+(?P<n>\w+)"
                     r"(?:<[^>\n]*>)?\s*(?P<rc>\([^)\n]*\))?", line)
        if not m:
            continue
        end = _end_keys(code, i)
        body = code[i:end + 1]
        above_class = []
        for j in range(i - 1, max(-1, i - 12), -1):  # class-level annotations
            if not code[j].strip() or _without_texts(code[j]).rstrip().endswith((";", "{", "}")):
                break
            above_class.append(code[j])
        annotations = " ".join(above_class)
        lombok = re.search(r"@(?:Data|Getter|Value)\b", annotations) is not None
        ignored = set()
        for a in re.finditer(r"@JsonIgnoreProperties\((?P<a>[^)]*)\)", " ".join(above_class + [line])):
            if re.search(r"\ballowGetters\s*=\s*true\b", a.group("a")):
                continue  # L2: the listed fields stay serialized
            ignored |= set(re.findall(r"\"([^\"\n]+)\"", a.group("a")))
        fields = []
        if m.group("rc"):
            for comp in _arguments(m.group("rc")):
                c = re.match(r"\s*(?P<a>(?:@[\w.]+(?:\([^)]*\))?\s+)*)(?P<t>[\w<>\[\], .?]+?)\s+(?P<f>\w+)\s*$", comp)
                if c and not _R4_JSONIGNORE.search(c.group("a")) and c.group("f") not in ignored:
                    fields.append((c.group("f"), c.group("t")))
        getters = {}  # property -> hidden by @JsonIgnore
        for g in re.finditer(r"(?P<a>@JsonIgnore\b(?!Properties)[^\n]*\n\s*)?public\s+[^\n(=;]{1,120}?\b(?:get|is)"
                             r"(?P<p>[A-Z]\w*)\s*\(", "\n".join(body)):
            getters[g.group("p")] = getters.get(g.group("p"), False) or bool(g.group("a"))
        level = 0
        for k, line_c in enumerate(body):
            stripped = _without_texts(line_c)
            f = re.match(r"\s*(?:@[\w.]+(?:\([^)\n]*\))?\s*)*(?P<mod>(?:(?:public|private|protected|static|final|transient|"
                         r"volatile)\s+)*)(?P<t>[A-Z][\w<>\[\],.? ]*?|(?:char|byte|int|long|short|boolean|double|float)"
                         r"(?:\s*\[\s*\])*)\s+(?P<f>[a-z]\w*)\s*(?:=[^;\n]*)?;", line_c)
            if level == 1 and f and "static" not in f.group("mod") and f.group("f") not in ignored:
                property_name = f.group("f")[:1].upper() + f.group("f")[1:]
                visible = "public" in f.group("mod") or lombok or getters.get(property_name) is False
                if visible and not _R4_JSONIGNORE.search(_r4_java_annotations(body, k)):
                    fields.append((f.group("f"), f.group("t")))
            level += stripped.count("{") - stripped.count("}")
        yield m.group("n"), fields, i, end


def _r4_python(code: list[str]):
    for i, line in enumerate(code):
        m = re.match(r"(?P<r>\s*)class\s+(?P<n>\w+)\s*(?:\((?P<b>[^)\n]*)\))?\s*:", line)
        if not m:
            continue
        above = " ".join(code[max(0, i - 3):i])
        if not (re.search(r"@(?:dataclasses\.)?dataclass\b", above) or re.search(r"\b(?:BaseModel|SQLModel)\b", m.group("b") or "")):
            continue
        fields, base = [], None
        for line_c in code[i + 1:_end_python(code, i, len(m.group("r"))) + 1]:
            if not line_c.strip():
                continue
            base = _indent(line_c) if base is None else base
            f = re.match(r"\s*(?P<f>[A-Za-z_]\w*)\s*:\s*(?P<t>[^=\n]+?)\s*(?:=\s*(?P<d>.*))?$", line_c)
            if _indent(line_c) != base or not f:
                continue
            if re.search(r"\bexclude\s*=\s*True\b|\bSecret(?:Str|Bytes)\b", f.group("t") + " " + (f.group("d") or "")):
                continue
            fields.append((f.group("f"), f.group("t")))
        yield m.group("n"), fields


_R4_PARSERS = {"rust": _r4_rust, "go": _r4_go, "java": _r4_java, "python": _r4_python}
_R4_DECLARATION = {  # @v@: the serialized name; group t: its declared type text
    "rust": (r"\blet\s+(?:mut\s+)?@v@\s*:\s*&?(?P<t>[^=;\n]+?)\s*=", r"\blet\s+(?:mut\s+)?@v@\s*=\s*&?(?P<t>[A-Z]\w*)\s*(?:\{|::|\()",
             r"(?<![\w.])@v@\s*:\s*&?(?:mut\s+)?(?P<t>[A-Za-z_][\w:<>, ]*)"),
    "go": (r"\bvar\s+@v@\s+\*?(?P<t>[\w.\[\]*]+)", r"(?<![\w.])@v@\s*:?=\s*&?(?P<t>[A-Za-z]\w*(?:\.[A-Z]\w*)?)\s*\{",
           r"(?<![\w.])@v@\s+\*?(?P<t>[A-Za-z][\w.]*)\s*[,)]"),
    "java": (r"\b(?P<t>[A-Z][\w<>, ?.]*)\s+@v@\s*[=;,)]", r"\bvar\s+@v@\s*=\s*new\s+(?P<t>[A-Z][\w.]*)"),
    "python": (r"(?<![\w.])@v@\s*(?::\s*[^=\n]+?)?\s*=\s*(?P<t>[A-Z]\w*)\(", r"(?<![\w.])@v@\s*:\s*(?P<t>[A-Z][\w\[\], .|]*)"),
}


def _r4_argument_type(context: _Context, argument: str, i: int) -> list[tuple[str | None, str]]:
    """(qualifier, type name) references of the serialized value: a literal/constructor, or its declared type."""
    a = re.sub(r"^\s*(?:&\s*(?:mut\s+)?|\*)", "", argument).strip()
    a = re.sub(r"(?:\.clone\(\)|\.to_owned\(\)|\?)+$", "", a).strip()
    literal = re.match(r"(?:new\s+)?(?:(?P<q>[\w.]+)(?:\.|::))?(?P<t>[A-Z]\w*)\s*(?:\{|\(|::new\b|::from\b)", a)
    if literal:
        q = literal.group("q") if context.language in ("go", "java") else None
        return [(q, literal.group("t"))]
    if not re.fullmatch(r"[a-z_]\w*", a):
        return []
    start_index, _, _ = _r7b_scope(context, i)
    for k in range(i, start_index - 1, -1):
        for shape in _R4_DECLARATION[context.language]:
            d = re.search(shape.replace("@v@", re.escape(a)), context.code[k])
            if d:
                return [(m.group("q") if context.language in ("go", "java") else None, m.group("t"))
                        for m in _R4_REF.finditer(d.group("t"))]
    return []


def _r4_serialized(context: _Context) -> dict:
    lang, output, code = context.language, {}, context.code
    response = _R4_RESPONSE[lang]
    types, package = None, None
    for i in _r7b_starts(context):
        if not response.search(code[i]) or any(p.match(code[i]) for p in _DEFINITIONS[lang]):
            continue
        context.index.spend(LINE_COST_7B)
        logic = context.logical[i][0]
        for m in response.finditer(logic):
            args = _arguments(logic[m.end() - 1:]) if logic[m.end() - 1] == "(" else _arguments(logic[m.start():])
            if lang == "go" and m.group(0).startswith("."):
                args = _arguments(logic[m.start():])[1:2]
            if not args:
                continue
            refs = _r4_argument_type(context, args[0], i)
            if not refs:
                continue
            types = _r4_types(context.index, lang) if types is None else types
            package = _r4_package(context.index, context.path) if package is None else package
            if any(k in types["segredo"] for q, t in refs
                   for k in _r4_resolver(context.index, lang, package, context.path, q, t)):
                output[i + 1] = True
    return output
