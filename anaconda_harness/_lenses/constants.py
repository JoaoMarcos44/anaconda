"""Literal and configuration values across files and scopes."""
from __future__ import annotations

import posixpath
import re
from bisect import bisect_left
from functools import lru_cache

from .operands import _data_names
from .scopes import _Context, _file_context, _last_assignment, _reassigns, _scope
from .syntax import _TEXTS, _arguments, _call_end, _logic, _statement, _without_texts

_REBINDS_COMPUTED = re.compile(r"\bsetattr\(\s*[\w.]+\s*,\s*(?![\"'])|\bglobals\(\)\s*(?:\[|\.\s*update\b)"
                               r"|\bvars\([\w.]*\)\s*\.\s*update\b|__dict__\s*\.\s*update\b|__dict__\s*\[")


def _computed_rebinding(file: _Context) -> bool:
    """B-2: a module's names may be rebound by computed name (`setattr(mod, k, v)`, `globals()[k] = v`,
    `globals()/vars(mod)/mod.__dict__ .update(..)`) in the defining module itself or in any analysed Python file
    that mentions the module (its file stem as a word). One cached, charged scan of all Python files."""
    project_index = file.index
    if project_index is None:
        return True
    if ("religa_computado",) not in project_index._summaries:
        python = [c for c, (l, _) in sorted(project_index.files.items()) if l == "python"]
        project_index.spend(sum(len(project_index.files[c][1]) for c in python) // 8 + 1)
        project_index._summaries[("religa_computado",)] = tuple(c for c in python if any(map(_REBINDS_COMPUTED.search, project_index.code(c))))
    suspected = project_index._summaries[("religa_computado",)]
    if not suspected:
        return False
    trunk = posixpath.splitext(posixpath.basename(file.path))[0]
    if trunk == "__init__":
        trunk = posixpath.basename(posixpath.dirname(file.path)) or trunk
    cite = project_index.with_word(trunk)
    return any(c == file.path or c in cite for c in suspected)


@lru_cache(maxsize=1)
def _expr_local() -> str:  # FA1: a value built only from the source file's location, literals, path helpers, env
    return (r"(?:(?:[(),/+\[\]]|\d|\"[^\"\\\n]*\"|'[^'\\\n]*'|__file__\b|__dirname\b|import\.meta\.url\b"
    r"|(?:os\.path\.(?:dirname|abspath|join|realpath|normpath)|path\.(?:join|resolve|dirname|normalize)"
    r"|(?:pathlib\.)?Path|fileURLToPath|str)\("
    r"|\.(?:resolve|absolute)\(\)|\.parents?\b|(?:\.\.\.)|[A-Z][A-Z0-9_]{0,60}\b|" + _READ_CONFIG.pattern
    + r")[ \t]{0,4}){1,80}")  # (whitespace only after a token: no overlap with the form's `\s*`)


def _local_constant(context: _Context, name: str, depth: int = 0) -> bool:
    """Shared 'trusted base' predicate (location constants); keep name and signature stable.
    FA1: `name` is a module constant (Python: never rebound in the analysed set, as `_CONST_LITERAL`) bound to
    an expression of `__file__`/`__dirname`/`import.meta.url`, path helpers, literals, env/config reads and other
    such constants (up to 3 levels)."""
    if name in ("__dirname", "__file__"):
        return True
    if depth > 3 or not re.fullmatch(r"[A-Za-z_]\w*", name):
        return False
    definition = _definition_literal(context, name, _expr_local())
    if definition is None:
        return False
    file, own = definition
    word = re.compile(r"(?<![\w$.])" + re.escape(own) + r"(?![\w$])")
    line = next((_literal_multiline(file, j) for j, l in enumerate(file.code)
                  if word.search(l) and _reassigns(l, own)), "")
    rhs = _TEXTS.sub('""', line[line.find("=") + 1:])
    others = [n for n in re.findall(r"(?<![\w.])[A-Z][A-Z0-9_]{0,60}\b", rhs) if n != own]
    return all(_local_constant(file, n, depth + 1) or _constant_literal(file, n) for n in others)


_BASE_OF_JOIN = re.compile(r"(?:\bjoin|\bJoin|\bresolve|Paths\.get|Path\.of|new\s+File)\(\s*([A-Za-z_][\w.]*)\s*,")
_REQUEST_DATA = re.compile(
    r"\breq\.(?:body|query|params|headers|cookies|get\(|header\()|\brequest\.(?:args|form|json|values|get_json|headers"
    r"|cookies|GET|POST|data|query_params|body|params|META|COOKIES)\b|\bctx\.(?:request\.body|query|params)\b")
_JWT_WITHOUT_VERIFY = {  # cycle 9: a token decoded without signature check is request data
    "typescript": re.compile(r"\bjwt\.decode\("),  # jsonwebtoken: decode never verifies
    "python": re.compile(r"\bjwt\.decode\([^\n]*(?:[\"']verify_signature[\"']\s*:\s*False|\bverify\s*=\s*False)"),
}
_CALL_CHECKS = re.compile(r"(?<![\w$])(?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$]*[vV]erif\w*\s*\(")


def _request_value(file: _Context, expr: str, k: int, depth: int = 0) -> bool:
    """Cycle 9 (G-D): `expr`, read at line k, carries request data: a request token, an unverified JWT decode, or a
    local of its function last bound before k from such an expression (followed up to 3 levels). Arguments of a
    verification call (`jwt.verify(token, key)`) are not followed."""
    if _REQUEST_DATA.search(expr):
        return True
    without_verify = _JWT_WITHOUT_VERIFY.get(file.language)
    if without_verify is not None and without_verify.search(expr):
        return True
    if depth >= 3:
        return False
    text = _without_texts(expr)
    for m in reversed(list(_CALL_CHECKS.finditer(text))):
        end = m.end() - 1 + _call_end(text[m.end() - 1:])
        text = text[:m.start()] + '""' + text[end:]
    start_index, _, own = _scope(file, k)
    if not own:
        return False
    for x in dict.fromkeys(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?![\w$])(?!\s*\()", text)):
        j = _last_assignment(file, x, start_index, k)
        if j is None or j == start_index or j >= k:
            continue
        a = re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + re.escape(x)
                     + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$", _statement(file.lines, j))
        if a and _request_value(file, a.group("r"), j, depth + 1):
            return True
    return False


_CONST_LITERAL = {
    "rust": r"^\s*(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)@n@\s*:\s*[&'\w\s]{1,30}=\s*@lit@\s*;\s*$",
    "go": r"^\s*(?:const\s+)?@n@(?:\s+\w+)?\s*=\s*@lit@\s*$",
    "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}(?:String|int|long)\s+@n@\s*=\s*@lit@\s*;\s*$",
    "typescript": r"^\s*(?:export\s+)?const\s+@n@\s*(?::\s*\w+\s*)?=\s*@lit@\s*;?\s*$",
    # C7-2: a module-level (column 0) name bound to a str/int literal; also never rebound from any analysed file
    # (`global`, `setattr`, `mod.NAME =`): the value is an immutable literal, not a mutable container
    "python": r"^@n@\s*(?::\s*(?:str|int|Final(?:\[\w+\])?)\s*)?=\s*@lit@\s*(?:#.*)?$",
}
_LIT = r"(?:\"[^\"\\\n]*\"|'[^'\\\n]*'|\x60[^\x60$\\\n]*\x60|-?\d+)"


def _constant_literal(context: _Context, name: str) -> bool:
    """M2a: a name bound exactly once in its file, at top level, to one string/number literal, by a binding the
    language makes immutable (Rust const / static without mut, Go const, Java static final String/int/long, TS
    const). C7-2: Python module-level literal names, never rebound in any analysed file."""
    return _definition_literal(context, name) is not None


# P4 credits path/URL targets only: an env value spliced into SQL text stays judged (SKEPTIC_3E "1-getenv")
_LENSES_P4 = frozenset({"caminho", "ssrf_xxe_redirect"})
_LIT_CFG = r"(?:\"[^\"\\\n]*\"|'[^'\\\n]*'|-?\d+)"
_READ_CONFIG = re.compile(  # P4: env / framework config reads (operator data, never request data)
    r"\bprocess\.env(?:\.[A-Za-z_]\w*|\[\s*[\"'][\w.-]+[\"']\s*\])"
    r"|\bos\.environ(?:\[\s*[\"'][\w.-]+[\"']\s*\]|\.get\(\s*[\"'][\w.-]+[\"']\s*(?:,\s*" + _LIT_CFG + r"\s*)?\))"
    r"|\bos\.getenv\(\s*[\"'][\w.-]+[\"']\s*(?:,\s*" + _LIT_CFG + r"\s*)?\)"
    r"|\bSystem\.getenv\(\s*\"[\w.-]+\"\s*\)|\bos\.Getenv\(\s*\"[\w.-]+\"\s*\)"
    r"|\b(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)(?:\.unwrap(?:_or(?:_default)?\(\s*(?:" + _LIT_CFG
    + r"(?:\.to_string\(\))?|String::from\(\s*\"[^\"\n]*\"\s*\))?\s*\))?|\?|\.expect\(\s*\"[^\"\n]*\"\s*\))?"
    r"|\b(?:current_)?app\.config\[\s*[\"'][\w.-]+[\"']\s*\]|\bsettings\.[A-Z][A-Z0-9_]*\b")
_EXPR_CONFIG = (r"(?:(?:" + _READ_CONFIG.pattern + r")(?:\s*(?:\?\?|\|\||\bor\b)\s*(?:" + _LIT_CFG + r"|"
                + _READ_CONFIG.pattern + r")){0,3})")


def _without_config(text: str, context: _Context | None = None, i: int | None = None) -> str:
    """P4: env/config reads replaced by `""`. Cycle 9, with a context: not a key the analysed files of the language
    write from request data (`_keys_writes`), nor `settings.X` where `settings` is a parameter or local of the
    file (`_shadowed_until`: a request-bound settings model)."""
    if context is None or context.index is None:
        return _READ_CONFIG.sub('""', text)
    writes = _keys_writes(context)

    def swap(m: re.Match) -> str:
        if writes and (_key_read(m.group(0)) in writes or "*" in writes):
            return m.group(0)
        if m.group(0).startswith("settings.") and _shadowed_until(context, "settings", i or 0):
            return m.group(0)
        return '""'
    return _READ_CONFIG.sub(swap, text)


def _key_read(read: str) -> str:
    m = re.search(r"[\"']([\w.-]+)[\"']", read) or re.search(r"\.([A-Za-z_]\w*)\s*$", read)
    return m.group(1) if m else ""


_WRITE_CONFIG = re.compile(  # cycle 9: writes of one config/env key, then the written value
    r"(?:\b(?:current_)?app\.config|\bos\.environ)\[\s*[\"'](?P<k1>[\w.-]+)[\"']\s*\]\s*=(?![=>])(?P<v1>.*)"
    r"|\bprocess\.env(?:\.(?P<k2>[A-Za-z_]\w*)|\[\s*[\"'](?P<k3>[\w.-]+)[\"']\s*\])\s*=(?![=>])(?P<v2>.*)"
    r"|(?<![\w.])settings\.(?P<k4>[A-Z][A-Z0-9_]*)\s*=(?![=>])(?P<v3>.*)"
    r"|(?:\b(?:current_)?app\.config\.setdefault|\bos\.environ\.setdefault|\bos\.putenv|\bos\.Setenv"
    r"|\b(?:std::)?env::set_var)\(\s*[\"'](?P<k5>[\w.-]+)[\"']\s*,(?P<v4>.*)")
_UPDATES_CONFIG = re.compile(r"(?:\b(?:current_)?app\.config|\bos\.environ)\.update\(")


def _keys_writes(context: _Context) -> frozenset[str]:
    """Cycle 9 (G-E): config/env keys some analysed file of the language writes with request data
    (`_request_value`: direct, or through a local): `app.config[K] =`, `.update(K=..)` / `.update({"K": ..})`,
    `setdefault`, `os.environ[K] =`, `os.putenv`/`os.Setenv`/`env::set_var`, `process.env.K =`, `settings.K =`.
    An `.update(..)` of an opaque mapping built from request data writes every key ("*"). Memoized per language."""
    project_index = context.index
    key = ("chaves_escritas", context.language)
    if key not in project_index._summaries:
        writes = set()
        for c, (l, lines) in sorted(project_index.files.items()):
            if l != context.language or not re.search(r"config|environ|process\.env|settings\.|env::set_var|Setenv|putenv",
                                                       "\n".join(lines)):
                continue
            code = project_index.code(c)
            project_index.spend(len(code) // 8 + 1)
            file = None
            for k, line in enumerate(lines):
                m, u = _WRITE_CONFIG.search(line), _UPDATES_CONFIG.search(line)
                if m is None and u is None:
                    continue
                file = file or (_ctx_file(context, c) if c != context.path else _file_context(context))
                statement = _statement(lines, k)
                if m is not None:
                    k_ = next(g for g in (m.group("k1"), m.group("k2"), m.group("k3"), m.group("k4"), m.group("k5")) if g)
                    if _request_value(file, statement, k):
                        writes.add(k_)
                    continue
                body = statement[statement.find("(", _UPDATES_CONFIG.search(statement).start()):]
                body = body[:_call_end(body)]
                for a in _arguments(body):
                    keyword_arg = re.match(r"\s*(?P<k>[A-Za-z_]\w*)\s*=(?!=)", a)
                    if _request_value(file, a, k):
                        writes.add(keyword_arg.group("k") if keyword_arg else "*")  # a mapping argument: any of its keys
        project_index._summaries[key] = frozenset(writes)
    return project_index._summaries[key]


def _field_rebound_indirect(project_index, language: str, field: str) -> bool:
    """Integration round 5 (skeptic Fix 3): a write the `.f =` scans miss: `setattr(.., "f", ..)`, any `__dict__`
    use, a bulk write on the instance (`setattr(self, ..)`, `Object.assign(this, ..)`, `vars(self).update`), or a
    tuple/destructuring target holding `self.f` / `this.f` (`self.f, self.n = a, b`)."""
    name = re.escape(field)
    target = r"(?:self|this)\s*\.\s*" + name + r"(?![\w$])"
    item = r"(?:[\w.$*]+|" + target + r")"
    tuple_value = re.compile(r"^\s*[(\[]?\s*(?:" + item + r"\s*,\s*)+" + item + r"\s*,?\s*[)\]]?\s*=(?![=>])")
    setattr_ = re.compile(r"\bsetattr\s*\([^\n]*[\"']" + name + r"[\"']"
                          r"|\bsetattr\s*\(\s*(?:self|cls|this)\b|\bObject\.assign\(\s*this\b|\bvars\s*\(\s*self\s*\)")
    for c in sorted(set(project_index.with_word(field)) | set(project_index.with_word("__dict__"))):
        if project_index.files[c][0] != language:
            continue
        for line in project_index.code(c):
            if "__dict__" in line or setattr_.search(line) or (tuple_value.search(line) and re.search(target, line.split("=")[0])):
                return True
    return False


def _config_field(context: _Context, x: str) -> bool:
    """P4: `self.x`/`this.x` whose every assignment in the analysed files of the language is an env/config read
    (a constructor parameter default earns nothing: the field is assigned from the parameter)."""
    m = re.fullmatch(r"(?:self|this)\.([A-Za-z_]\w*)", x)
    if m is None or context.index is None:
        return False
    key = ("campo_config", context.language, m.group(1))
    project_index = context.index
    if key not in project_index._summaries:
        assign = re.compile(r"(?<![\w$])(?:self|this)\s*\.\s*" + re.escape(m.group(1)) + r"\s*(?:[-+*/%|&^]|\?\?|\|\||//)?=(?![=>])(.*)")
        other = re.compile(r"\.\s*" + re.escape(m.group(1)) + r"\s*(?:[-+*/%|&^]|\?\?|\|\||//)?=(?![=>])")
        ok, seen = not _field_rebound_indirect(project_index, context.language, m.group(1)), False
        for c in sorted(project_index.with_word(m.group(1))):
            if project_index.files[c][0] != context.language:
                continue
            for k, line in enumerate(project_index.code(c)):
                a = assign.search(line)
                if a:
                    seen = True
                    rest = _statement(project_index.files[c][1], k)
                    rest = rest[rest.find("=", a.start()) + 1:].strip().rstrip(";")
                    if not (_READ_CONFIG.search(rest) and _data_names(_without_config(rest)) == []):
                        ok = False
                elif other.search(line):
                    ok = False  # rebound through another receiver
        project_index._summaries[key] = ok and seen
    return project_index._summaries[key]


def _definition_literal(context: _Context, name: str, lit: str | None = None) -> tuple[_Context, str] | None:
    """Shared 'trusted base' predicate (literal constants); keep name and signature stable.
    (defining file view, defined name) of a proven literal constant: in the file itself (M2a), or (item 5)
    imported from an analysed file that binds it immutably to a literal (TS named import, Python `from m import`,
    Java static import, Go `pkg.Name`, Rust `use crate::m::NAME`). Never rebound: TS/Java/Go/Rust bindings are
    immutable, and the Python form checks every analysed file."""
    shape = _CONST_LITERAL.get(context.language)
    if shape is None:
        return None
    if lit is not None:
        shape = shape.replace("@lit@", lit)
    file = _file_context(context)
    key = ("definicao_literal", name, lit)
    if key not in file._texts:
        finding = None
        if re.fullmatch(r"[A-Za-z_]\w*", name) and _constant_literal_in(file, name, shape):
            finding = (file, name)
        elif file.index is not None and not _defined_in_file(file, name):
            origin = _origin_imported(file, name)
            if origin is not None:
                other = _ctx_file(file, origin[0])
                if _constant_literal_in(other, origin[1], shape):
                    finding = (other, origin[1])
        file._texts[key] = finding
    return file._texts[key]


def _ctx_file(context: _Context, c: str) -> _Context:
    project_index = context.index
    key = ("arquivo_ctx", c, context.lens.id if context.lens is not None else None)
    if key not in project_index._summaries:
        lines = project_index.files[c][1]
        project_index._summaries[key] = _Context(project_index.files[c][0], lines, [_logic(lines, i) for i in range(len(lines))],
                                        "\n".join(lines), context.lens, project_index, project_index.code(c), c)
    return project_index._summaries[key]


def _defined_in_file(file: _Context, name: str) -> bool:
    """`name` (its first segment) is bound somewhere in the file other than by an import."""
    first = name.split(".")[0]
    word = re.compile(r"(?<![\w$.])" + re.escape(first) + r"(?![\w$])")
    return any(word.search(l) and _reassigns(l, first) and not re.match(r"\s*(?:import|from|use)\b", l)
               for l in file.code)


def _resolve_module(file: _Context, candidates: list[str]) -> str | None:
    """The single analysed file among candidate paths (exact first, then a unique path suffix)."""
    files = file.index.files
    for c in candidates:
        if c in files:
            return c
    for c in candidates:
        suffix = "/" + c.lstrip("./")
        findings = [a for a in files if a.endswith(suffix) or a == c.lstrip("./")]
        if len(findings) == 1:
            return findings[0]
    return None


def _origin_imported(file: _Context, name: str) -> tuple[str, str] | None:
    """Item 5: (defining file, defined name) of an imported name, when the import resolves to one analysed file."""
    lang, text, here = file.language, "\n".join(file.code), posixpath.dirname(file.path)
    if lang == "typescript" and re.fullmatch(r"[A-Za-z_$][\w$]*", name):
        for m in re.finditer(r"\bimport\s*\{([^}]*)\}\s*from\s*[\"'](\.{1,2}/[^\"']+)[\"']", "\n".join(file.lines)):
            for item in m.group(1).split(","):
                parts = item.split()
                if parts and parts[-1] == name and (len(parts) == 1 or (len(parts) == 3 and parts[1] == "as")):
                    base = posixpath.normpath(posixpath.join(here, m.group(2)))
                    c = _resolve_module(file, [base + x for x in ("", ".ts", ".tsx", ".js", "/index.ts")])
                    return (c, parts[0]) if c else None
    elif lang == "python" and re.fullmatch(r"[A-Za-z_]\w*", name):
        for m in re.finditer(r"^[^\S\n]*from\s+(\.*)([\w.]*)\s+import\s+\(?([\w ,]+)\)?\s*$", text, re.M):
            for item in m.group(3).split(","):
                parts = item.split()
                if parts and parts[-1] == name and (len(parts) == 1 or (len(parts) == 3 and parts[1] == "as")):
                    module = m.group(2).replace(".", "/")
                    if m.group(1):
                        base = here
                        for _ in range(len(m.group(1)) - 1):
                            base = posixpath.dirname(base)
                        paths = [posixpath.join(base, module) + ".py", posixpath.join(base, module, "__init__.py")]
                    else:
                        paths = [module + ".py", module + "/__init__.py"]
                    c = _resolve_module(file, paths)
                    return (c, parts[0]) if c else None
    elif lang == "java" and re.fullmatch(r"[A-Za-z_]\w*", name):
        m = re.search(r"^[^\S\n]*import\s+static\s+([\w.]+)\.([A-Z]\w*)\.(?:" + re.escape(name) + r"|\*)\s*;", text, re.M)
        if m:
            c = _resolve_module(file, [m.group(1).replace(".", "/") + "/" + m.group(2) + ".java", m.group(2) + ".java"])
            return (c, name) if c else None
    elif lang == "go":
        m = re.fullmatch(r"([a-z_]\w*)\.([A-Za-z_]\w*)", name)
        if m:
            path = next((g.group("p") for g in re.finditer(
                r"^[^\S\n]*(?:import\s+)?(?:(?P<a>[A-Za-z_]\w*)\s+)?\"(?P<p>[\w./-]+)\"\s*$", text, re.M)
                if (g.group("a") or g.group("p").rsplit("/", 1)[-1]) == m.group(1)), None)
            if path is None:
                return None
            # L2: the package directory is the one whose whole path is a path suffix of the import path; several
            # such directories (or none) give no credit
            directories = {posixpath.dirname(c) for c, (l, _) in file.index.files.items() if l == "go"}
            directories = {d for d in directories if d and (path == d or path.endswith("/" + d))}
            if len(directories) != 1:
                return None
            folder = directories.pop()
            define = [c for c, (l, lines) in sorted(file.index.files.items()) if l == "go"
                       and posixpath.dirname(c) == folder
                       and any(re.match(r"\s*(?:const\s+)?" + re.escape(m.group(2)) + r"\b[^=\n]*=", x) for x in lines)]
            return (define[0], m.group(2)) if len(define) == 1 else None
    elif lang == "rust" and re.fullmatch(r"[A-Za-z_]\w*", name):
        for m in re.finditer(r"^[^\S\n]*(?:pub\s+)?use\s+(crate|super|self)::((?:\w+::)*)(?:\{([^}]*)\}|(\w+))(?:\s+as\s+(\w+))?\s*;", text, re.M):
            items = [x.strip() for x in (m.group(3) or m.group(4)).split(",")]
            target = next((x.split()[0] for x in items if (x.split()[-1] if x.split() else "") == name), None)
            if m.group(4) and m.group(5):
                target = m.group(4) if m.group(5) == name else None
            if target is None:
                continue
            module = m.group(2).rstrip(":").replace("::", "/")
            if not module:
                return None
            base = "src/" if m.group(1) == "crate" else here + "/"
            c = _resolve_module(file, [base + module + ".rs", base + module + "/mod.rs"])
            return (c, target) if c else None
    return None


def _literal_multiline(file: _Context, j: int) -> str:
    """R-b: a Go raw string / TS template with no `${` opened at the end of definition line j and closed on a later
    line, folded into one line (`= \x60...\x60`) so the single-line literal forms apply; otherwise line j itself."""
    line = file.lines[j]
    if file.language not in ("go", "typescript") or not re.search(r"=\s*\x60[^\x60]*$", line):
        return line
    for k in range(j + 1, min(len(file.lines), j + 200)):
        closure = file.lines[k].find("\x60")
        if closure >= 0:
            body = " ".join(file.lines[j + 1:k]) + " " + file.lines[k][:closure]
            if "${" in body or "\\" in body:
                return line
            # (a bare `$` such as a `$1` placeholder is plain text once `${` is excluded; dropped only for the match)
            return line.rstrip() + body.replace("$", "") + file.lines[k][closure:]
    return line


def _constant_literal_in(file: _Context, name: str, shape: str) -> bool:
    if file.index is not None:  # one prefiltered regex per line: 1/8 unit per line, like the other whole-file scans
        file.index.spend(len(file.code) // 8 + 1)
    context, code = file, file.code
    word = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
    bindings = [j for j in range(len(code)) if word.search(code[j]) and _reassigns(code[j], name)]
    if len(bindings) != 1 or file._key("funcao", bindings[0])[0] == "funcao":
        return False
    j = bindings[0]
    if context.language == "java" and not (re.search(r"\bstatic\b", code[j]) and re.search(r"\bfinal\b", code[j])):
        return False
    if context.language == "go" and not (re.match(r"\s*const\b", code[j]) or _in_block_const(code, j)):
        return False
    if not re.match(shape.replace("@n@", re.escape(name)).replace("@lit@", _LIT), _literal_multiline(file, j)):
        return False
    if context.language == "python":
        if file.index is None:
            return False
        n = re.escape(name)
        rebinds = re.compile(r"\bglobal\s+(?:\w+\s*,\s*){0,20}" + n + r"\b|\bsetattr\s*\(|\." + n + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>)?=(?!=)")
        for c in sorted(file.index.with_word(name)):
            if file.index.files[c][0] == "python" and any(rebinds.search(l) for l in file.index.code(c)):
                return False
        if _computed_rebinding(file):
            return False
    return True


def _shadowed_until(context: _Context, name: str, j: int) -> bool:
    """M2a/M5 (L1, L2): `name` occurs in a binding position anywhere in its file other than its own single
    top-level definition (conservative whole-file scan; `j` is unused): in any parameter list (types, defaults,
    destructuring and rest included), or as a local, loop target, catch / pattern binding, lambda or closure
    parameter, Go `var (` member or result, or a second declaration. A precise scope would keep leaking."""
    file = _file_context(context)
    key = ("sombreado_arquivo", name)
    if key not in file._searches:
        if name in _parameter_identifiers(file):
            file._searches[key] = True
        else:
            if file.index is not None:  # prefiltered by one word regex per line: 1/8 unit per line
                file.index.spend(len(file.code) // 8 + 1)
            word = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
            bindings = [k for k, line in enumerate(file.code)
                        if word.search(_without_texts(line)) and _line_binds(file, line, name, word)]
            file._searches[key] = len(bindings) > 1
    return file._searches[key]


_TYPES_GO = r"(?:\[(?:[^\[\]]|\[[^\[\]]{0,120}\]){0,300}\])?"  # optional type-parameter list (generics); C7-4:

# it may span lines (the header text searched is a 120-char window, so the scan stays bounded)
_HEADER_GO = re.compile(r"\bfunc\s*$|\bfunc\s+\w+\s*" + _TYPES_GO + r"\s*$|\bfunc\s*\([^()\n]*\)\s*\w+\s*"
                           + _TYPES_GO + r"\s*$")
_NOT_HEADER = frozenset("if while for switch return elif and or not in with sizeof typeof await yield else case "
                           "assert print throw new do match when catch synchronized".split())


def _parameter_identifiers(file: _Context) -> frozenset[str]:
    """Every identifier inside any parameter list of the file (headers joined until their parentheses balance;
    a list still open after 80 lines contributes everything it spans)."""
    key = ("identificadores_de_parametros",)
    if key in file._searches:
        return file._searches[key]
    lang = file.language
    text = "\n".join(_without_texts(l) for l in file.code)
    names, closures_func = set(), set()
    if file.index is not None:  # deterministic budget: the scans below are linear in the file
        file.index.spend(len(file.code) // 8 + len(text) // 64 + 1)
    closure, stack = {}, []
    for k, ch in enumerate(text):
        if ch == "(":
            stack.append(k)
        elif ch == ")" and stack:
            closure[stack.pop()] = k
    end_line = [m.start() for m in re.finditer("\n", text)] + [len(text)]
    opening_positions = []  # merged spans of lists still open after 80 lines
    # The blanks never backtrack: a blanked comment is a run of thousands of them, and trying each split took minutes.
    next_item = re.compile(r"\s*+(?:->\s*+[^{\n]{1,150}?)?(?::\s*+[^{;=\n]{0,200}?)?(?:\bthrows\b[^{;\n]{1,200}?)?"
                          r"\s*+(?:\{|=>|->)")
    for m in re.finditer(r"\(", text):
        p = m.start()
        before = text[max(0, p - 120):p]
        word = re.search(r"([A-Za-z_$][\w$]*)\s*$", before)
        if lang == "python":
            header = re.search(r"\b(?:def|class)\s+\w+\s*$|\blambda\s*$", before) is not None
        elif lang == "go":
            header = _HEADER_GO.search(before) is not None \
                or (re.search(r"\)\s*$", before) is not None and (p - len(before) + re.search(r"\)\s*$", before).start()) in closures_func)
        elif lang == "rust":
            header = re.search(r"\bfn\s+\w+\s*(?:<[^<>\n]{0,200}>)?\s*$", before) is not None
        else:
            header = None
        k = closure.get(p)
        line_p = bisect_left(end_line, p)
        if k is not None and bisect_left(end_line, k) - line_p >= 80:
            k = None
        if k is None:  # still open after 80 lines (or never closed): the span up to there counts whole
            k = end_line[min(line_p + 80, len(end_line) - 1)]
            level = 1
        else:
            level = 0
        opened = level != 0
        if header is None:  # TS / Java: a list followed by a body, an arrow or a return/throws clause
            header = (word is None or word.group(1) not in _NOT_HEADER) and (
                opened or next_item.match(text, k + 1) is not None)
        if opened:
            if opening_positions and p <= opening_positions[-1][1]:
                opening_positions[-1] = (opening_positions[-1][0], max(opening_positions[-1][1], k))
            else:
                opening_positions.append((p + 1, k))
        elif header:
            names.update(re.findall(r"[A-Za-z_$][\w$]*", text[p + 1:k]))
            if lang == "go" and not opened:
                closures_func.add(k)
    for start_index, end in opening_positions:
        names.update(re.findall(r"[A-Za-z_$][\w$]*", text[start_index:end]))
    file._searches[key] = frozenset(names)
    return file._searches[key]


def _line_binds(file: _Context, line: str, name: str, word: re.Pattern) -> bool:
    """Line binds `name` (any form but parameter lists, which `_parameter_identifiers` covers)."""
    text, n, lang = _without_texts(line), re.escape(name), file.language
    loop = re.match(r"\s*(?:\}\s*)?(?:for|foreach)\b\s*\(?(?P<t>.*?)(?:\s(?:in|of)\s|:=|(?<![:<>=!]):(?!:)|$)", text)
    if loop:
        if word.search(loop.group("t")):
            return True
    elif _reassigns(line, name):
        return True
    declaration = (r"(?<![\w.$])(?!(?:in|of|is|not|and|or|return|else|case|yield|await|new|throw|typeof|instanceof|"
                  r"import|from|as|if|while|elif|assert|del|print|go|defer|chan)\s)[A-Za-z_][\w.]*"
                  r"(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + n + r"\s*[,);=:]|\b(?:var|let|const|val)\s+(?:mut\s+)?" + n + r"\b")
    shapes = [declaration,
              r"\bcatch\s*\([^()\n]{0,200}?(?<![\w$.])" + n + r"(?![\w$])",
              r"\binstanceof\s+[\w.<>\[\]]+\s+" + n + r"\b",
              r"\bcase\s+[\w.<>\[\]]+\s+" + n + r"\b",
              r"(?<![\w$.])" + n + r"\s*(?:=>|->)",
              r"\([^()\n]{0,200}\)\s*(?::[^=;{\n]{0,60})?(?:=>|->)"]
    if lang == "rust":
        shapes.append(r"\|[^|\n]{0,200}\|")
    if lang == "python":
        shapes += [r"\blambda\b[^:\n]{0,200}?(?<![\w.])" + n + r"\b", r"\bfor\s+(?:(?!\bin\b)[^\n]){0,80}?(?<![\w.])" + n + r"\b"]
    if lang == "go":
        shapes.append(r"^\s*" + n + r"(?:\s*,\s*\w+)*\s+[\w.*\[\]]+\s*$")
    for shape in shapes:
        for m in re.finditer(shape, text):
            if word.search(m.group(0)) or shape is declaration:
                return True
    return False


def _lists_visible(context: _Context, i: int) -> str:
    """`indice.listas` without the collections whose name is rebound between the top level and line i (L2)."""
    lists = context.index.lists(context.path) if context.index is not None else "(?!)"
    prefix = r"(?:(?:self|this|cls)\.)?(?:"
    if lists == "(?!)" or not lists.startswith(prefix):
        return lists
    names = [n for n in lists[len(prefix):-1].split("|") if not _shadowed_until(context, n, i)]
    return prefix + "|".join(names) + ")" if names else "(?!)"


def _in_block_const(code: list[str], j: int) -> bool:
    """Go: line j sits inside a `const ( … )` block."""
    for x in range(j - 1, -1, -1):
        line = code[x].strip()
        if re.fullmatch(r"const\s*\(", line):
            return True
        if line == ")" or re.match(r"(?:var|func|type|import)\b", line):
            return False
    return False


def _value_literal(context: _Context, name: str) -> str | None:
    """The string literal a proven constant (M2a/C7-2) is bound to."""
    definition = _definition_literal(context, name)
    if definition is None:
        return None
    file, name = definition
    word = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
    for j, line in enumerate(file.code):
        if word.search(line) and _reassigns(line, name):
            m = re.search(r"=\s*(?:\"([^\"\\\n]*)\"|'([^'\\\n]*)'|\x60([^\x60$\\\n]*)\x60)", file.lines[j])
            return next((g for g in m.groups() if g is not None), None) if m else None
    return None


_BASE_CONFIG = "ANACONDA_BASE_CONFIG"
_BASE_CONFIG_INLINE = re.compile(r"(?<=^)(\s*&?)(?:" + _EXPR_CONFIG + r")|(?<=\{)\s*(?:" + _EXPR_CONFIG + r")\s*(?=\})")


def _config_base(context: _Context, base: str) -> bool:
    """P4 for ssrf (P6a): BASE is an immutable constant bound to an env/config read (optionally with literal or
    config fallbacks) or a `self.`/`this.` field only ever assigned from one: an operator-set origin, so data after
    the literal "/" cannot change the host."""
    if context.lens is None or context.lens.id not in _LENSES_P4:
        return False
    return (_definition_literal(context, base, _EXPR_CONFIG) is not None or _config_field(context, base)
            or _structural_config_field(context, base))


_ENV_RUST = (r"(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)\s*(?:\.map_err\([^()\n]{0,200}(?:\([^()\n]{0,80}\)[^()\n]{0,80}){0,3}\)\s*)?"
             r"(?:\?|\.unwrap\(\)|\.expect\(\s*\"[^\"\n]*\"\s*\)|\.unwrap_or(?:_default\(\)|\(\s*" + _LIT_CFG
             + r"(?:\.(?:to_string|to_owned|into)\(\))?\s*\)|_else\(\s*\|_\|\s*" + _LIT_CFG
             + r"(?:\.(?:to_string|to_owned|into)\(\))?\s*\)))"
             r"(?:\.(?:to_string|to_owned|into|clone)\(\))?")
_ENV_GO = r"os\.Getenv\(\s*\"[\w.-]+\"\s*\)"


def _structural_config_field(context: _Context, x: str) -> bool:
    """G-E (P4 lenses): `obj.field` where, in every analysed file of the language, the field is only ever given
    env values: Rust struct-literal inits `field: env::var(..)` (`?`/`expect`/`unwrap_or[_else]` a literal) and Go
    composite-literal inits / `.Field =` assignments from `os.Getenv(..)`; at least one such init, never a
    shorthand init, never any other value. Java: a field annotated `@Value(..)` and never assigned."""
    m = re.fullmatch(r"(?:[A-Za-z_]\w*\.)+([A-Za-z_]\w*)", x)
    if (m is None or context.index is None or context.lens is None or context.lens.id not in _LENSES_P4
            or context.language not in ("rust", "go", "java")):
        return False
    field, project_index = m.group(1), context.index
    key = ("campo_estrutural", context.language, field)
    if key not in project_index._summaries:
        project_index._summaries[key] = _only_field_config(project_index, context.language, field)
    return project_index._summaries[key]


def _only_field_config(project_index, lang: str, field: str) -> bool:
    f = re.escape(field)
    value = _ENV_RUST if lang == "rust" else _EXPR_CONFIG if lang == "java" else _ENV_GO
    seen = False
    for c in sorted(project_index.with_word(field)):
        if project_index.files[c][0] != lang:
            continue
        code, lines = project_index.code(c), project_index.files[c][1]
        project_index.spend(len(code) // 8 + 1)
        kind = False  # inside a `struct X {` / `type X struct {` definition: `field: Type` is a declaration
        level_type = 0
        for k, l in enumerate(code):
            if re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+\w+[^{;\n]*\{\s*$|\s*type\s+\w+\s+struct\s*\{\s*$", l):
                kind, level_type = True, 0
            if kind:
                level_type += l.count("{") - l.count("}")
                if level_type <= 0 and "}" in l:
                    kind = False
                continue
            if lang == "java":
                if re.search(r"(?<![\w$])(?:this\.)?" + f + r"\s*(?:[-+*/%|&^]|\?\?)?=(?![=>])", l) and not re.search(
                        r"\b(?:String|URI|URL|int|long)\s+" + f + r"\s*;", l):
                    return False
                if re.search(r"\b(?:String|URI|URL)\s+" + f + r"\s*;", l):
                    if not re.search(r"@Value\(\s*\"\$\{[\w.-]+(?::[^}\n]*)?\}\"\s*\)", lines[k] + " ".join(lines[max(0, k - 2):k])):
                        return False
                    seen = True
                continue
            statement = _statement(lines, k)
            for a in re.finditer(r"(?<![\w$.])" + f + r"\s*:(?![:=])\s*(?P<r>[^,}\n]+(?:\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*\)[^,}\n]*)*)", statement):
                if not re.fullmatch(r"\s*" + value + r"\s*", a.group("r")):
                    return False
                seen = True
            if re.search(r"[{,]\s*" + f + r"\s*[,}]", l):
                return False  # shorthand init from a local of the same name
            if re.search(r"\.\s*" + f + r"\s*=(?!=)", l):
                d = re.search(r"\.\s*" + f + r"\s*=(?!=)\s*(?P<r>.+?)\s*;?\s*$", statement)
                if not d or not re.fullmatch(value, d.group("r").strip()):
                    return False
                seen = True
    return seen
