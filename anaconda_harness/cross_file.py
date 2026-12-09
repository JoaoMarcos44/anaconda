"""Resolve names a cited target uses without defining them to other files of the same commit.

Only exact keys of the authorized inventory are candidates and contents come only from
`read_inventory`. A name with no single proven definition is omitted with a reason.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from importlib import import_module
import io
from pathlib import PurePosixPath
import re
import tokenize

from .architecture import _aliases, _module, _relative_base
from .privacy import privacy_flags
from .snapshot import read_inventory


MAX_FILES = 3
_FIRST_KINDS = {"tipo", "constante"}
_PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, OverflowError)

OUTSIDE = "fora do inventário ou do escopo"
NOT_IMPORTED = "sem import explícito"
AMBIGUOUS = "ambíguo"
EXTERNAL = "pacote externo ou fora da v1"
UNSUPPORTED = "linguagem sem resolvedor"
NOT_FOUND = "definição não comprovada"
UNREADABLE = "fora dos limites de captura"
PRIVATE = "bloqueado pela verificação de privacidade"
LIMIT = "limite de arquivos dependentes"
BUDGET = "excede o orçamento"

_GO_PACKAGE = re.compile(r"^\s*package\s+(\w+)", re.MULTILINE)


@dataclass(frozen=True)
class Unresolved:
    name: str
    kind: str
    origin: str = ""


@dataclass(frozen=True)
class Candidate:
    name: str
    kind: str
    options: tuple[tuple[str, str], ...]
    stages: tuple[int, ...]


@dataclass(frozen=True)
class Omission:
    name: str
    kind: str
    reason: str


@dataclass(frozen=True)
class Dependency:
    path: str
    rows: tuple[tuple[int, str], ...]
    names: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _Cited:
    path: str
    entries: frozenset[str]
    scope: str

    @property
    def directory(self) -> str:
        return PurePosixPath(self.path).parent.as_posix()


def _under(directory, relative):
    return relative if directory in ("", ".") else f"{directory}/{relative}"


def _join(directory, relative):
    """Resolve a relative import inside the repository; climbing above its root yields None."""
    parts = [part for part in directory.split("/") if part not in ("", ".")]
    for segment in relative.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(segment)
    return "/".join(parts)


def _unique(cited, paths):
    found = [path for path in dict.fromkeys(paths) if path in cited.entries and path != cited.path]
    if not found:
        return OUTSIDE
    return AMBIGUOUS if len(found) > 1 else found[0]


def _python_origin(cited, origin, name):
    level = len(origin) - len(origin.lstrip("."))
    node = ast.ImportFrom(module=origin[level:] or None, names=[], level=level)
    base = _relative_base(cited.path, _module(cited.path), node)
    return (f"{base}.{name}".split("."), base.count(".") + 1) if base else (None, 0)


def _python(cited, item):
    """`from .x import y` names (x, y); a dotted name may still be a submodule attribute."""
    if not item.origin:
        return NOT_IMPORTED
    parts, minimum = _python_origin(cited, item.origin, item.name)
    if parts is None:
        return OUTSIDE
    scope = (cited.scope.rpartition("/")[0] or ".") if cited.scope in cited.entries else cited.scope
    modules = {}
    for path in cited.entries:
        if path.casefold().endswith(".py"):
            for alias in _aliases(_module(path), scope):
                modules.setdefault(alias, []).append(path)
    splits = [[path for path in modules.get(".".join(parts[:split]), ()) if path != cited.path]
              for split in range(len(parts) - 1, minimum - 1, -1)]
    if any(path[:-3] + "/__init__.py" in paths for paths in splits for path in paths):
        # `x.py` beside `x/__init__.py`: the import alone does not prove which one Python loads.
        return AMBIGUOUS
    options = tuple((path, ".".join(parts[len(parts) - 1 - offset:]))
                    for offset, paths in enumerate(splits) for path in paths)
    return options or OUTSIDE


def _typescript(cited, item):
    """Only relative imports: the module file, a .tsx twin or the directory index."""
    if not item.origin:
        return NOT_IMPORTED
    if not item.origin.startswith(("./", "../")):
        return EXTERNAL
    base = _join(cited.directory, item.origin)
    if not base:
        return OUTSIDE
    found = _unique(cited, (base + ".ts", base + ".tsx", base + "/index.ts", base + "/index.tsx"))
    return found if found in (OUTSIDE, AMBIGUOUS) else ((found, item.name),)


def _rust_root(cited):
    directory = cited.directory
    while True:
        roots = [_under(directory, name) for name in ("lib.rs", "main.rs") if _under(directory, name) in cited.entries]
        if roots:
            return directory, roots
        if directory in ("", "."):
            return None, []
        directory = PurePosixPath(directory).parent.as_posix()


def _rust(cited, item):
    if not item.origin:
        return NOT_IMPORTED
    segments = item.origin.split("::")
    if segments[-1] == item.name.split(".")[0]:
        segments.pop()
    if segments[0] not in ("crate", "super", "self"):
        return EXTERNAL
    root, roots = _rust_root(cited)
    if root is None:
        return OUTSIDE
    relative = cited.path[len(root) + 1:] if root not in ("", ".") else cited.path
    module = relative[:-3].split("/")
    if module[-1] == "mod" or module in (["lib"], ["main"]):
        module.pop()
    if segments[0] == "crate":
        module, segments = [], segments[1:]
    while segments and segments[0] in ("super", "self"):
        if segments.pop(0) == "super":
            if not module:
                return OUTSIDE
            module.pop()
    module += segments
    if not module:
        found = _unique(cited, roots)
    else:
        found = _unique(cited, (_under(root, "/".join(module) + ".rs"), _under(root, "/".join(module) + "/mod.rs")))
    return found if found in (OUTSIDE, AMBIGUOUS) else ((found, item.name),)


def _go(cited, item):
    if item.origin:
        return EXTERNAL
    options = tuple((path, item.name) for path in sorted(cited.entries)
                    if path != cited.path and PurePosixPath(path).parent.as_posix() == cited.directory
                    and path.endswith(".go") and not path.endswith("_test.go"))
    return options or OUTSIDE


def _java(cited, item):
    head = item.name.split(".")[0]
    if item.origin:
        segments = item.origin.split(".")
        if segments[-1] == "*":
            segments[-1] = head
        relative = "/".join(segments) + ".java"
        found = _unique(cited, [path for path in cited.entries if path == relative or path.endswith("/" + relative)])
    else:
        found = _unique(cited, (_under(cited.directory, head + ".java"),))
    return found if found in (OUTSIDE, AMBIGUOUS) else ((found, item.name),)


_RESOLVERS = {".py": _python, ".ts": _typescript, ".tsx": _typescript, ".rs": _rust, ".go": _go, ".java": _java}


def _safe(path, entries):
    pure = PurePosixPath(path)
    return path in entries and not pure.is_absolute() and ".." not in pure.parts and "\\" not in path


def _stage(suffix, origin):
    """Java precedence: single-type import, then the same package, then on-demand imports."""
    if suffix != ".java":
        return 0
    return 2 if origin.endswith(".*") else 1 if not origin else 0


def resolve(path, unresolved, entries, scope):
    """Map each unresolved name to candidate (file, name) options; types and constants come first."""
    cited = _Cited(path, frozenset(entries), scope)
    safe = _safe(path, cited.entries)
    suffix = PurePosixPath(path).suffix.casefold()
    resolver = _RESOLVERS.get(suffix) if safe else None
    groups = {}
    for item in dict.fromkeys(unresolved):
        groups.setdefault((item.name, item.kind), []).append(item)
    found, omitted = [], []
    for (name, kind), items in sorted(groups.items(), key=lambda pair: pair[0][1] not in _FIRST_KINDS):
        if resolver is None:
            omitted.append(Omission(name, kind, UNSUPPORTED if safe else OUTSIDE))
            continue
        options, stages, reasons = [], [], []
        for item in sorted(items, key=lambda item: _stage(suffix, item.origin)):
            result = resolver(cited, item)
            if isinstance(result, str):
                reasons.append(result)
            else:
                options.extend(result)
                stages.extend([_stage(suffix, item.origin)] * len(result))
        if options and AMBIGUOUS not in reasons:
            found.append(Candidate(name, kind, tuple(options), tuple(stages)))
        else:
            omitted.append(Omission(name, kind, AMBIGUOUS if AMBIGUOUS in reasons else reasons[0]))
    return found, omitted


def _mentions(source, symbol):
    return all(re.search(rf"(?<![\w$]){re.escape(part)}(?![\w$])", source) for part in symbol.split("."))


def _checks(found, files, private, package):
    """Options worth proving; an unreadable or private option leaves its reason when nothing else proves."""
    checks, reasons = [], [NOT_FOUND] * len(found)
    for number, item in enumerate(found):
        for (option, symbol), stage in zip(item.options, item.stages):
            text = files.get(option)
            if text is None or option in private:
                reasons[number] = UNREADABLE if text is None else PRIVATE
                continue
            other = _GO_PACKAGE.search(text) if package else None
            if _mentions(text, symbol) and (package is None or other and other.group(1) == package.group(1)):
                checks.append((number, option, symbol, stage))
    return checks, reasons


def collect(index, path, source, unresolved, root):
    """Read candidate files once and keep the single proven definition of each name, up to MAX_FILES files."""
    found, omitted = resolve(path, unresolved, index.entries, index.scope)
    wanted = list(dict.fromkeys(option for item in found for option, _ in item.options))
    files = read_inventory(index, wanted).files if wanted else {}
    private = {name for name in files if privacy_flags({name: files[name]})}
    package = _GO_PACKAGE.search(source) if path.endswith(".go") else None
    checks, reasons = _checks(found, files, private, package)
    proven = dependency_batch([(option, files[option], symbol) for _, option, symbol, _ in checks], root)
    proofs = [[] for _ in found]
    for (number, option, _, stage), rows in zip(checks, proven):
        if rows:
            proofs[number].append((stage, option, rows))
    selected, names = {}, {}
    for item, candidates, reason in zip(found, proofs, reasons):
        # The best stage among all inventory candidates decides; an unproven best one hides the rest.
        first = [entry for entry in candidates if entry[0] == min(item.stages)]
        if len(first) != 1:
            omitted.append(Omission(item.name, item.kind, AMBIGUOUS if first else reason))
            continue
        (_, option, rows), = first
        if option not in selected and len(selected) >= MAX_FILES:
            omitted.append(Omission(item.name, item.kind, LIMIT))
            continue
        selected[option] = {**selected.get(option, {}), **rows}
        names[option] = [*names.get(option, ()), (item.name, item.kind)]
    dependencies = tuple(Dependency(option, tuple(sorted(lean_rows(option, files[option], selected[option]).items())),
                                    tuple(names[option])) for option in selected)
    return dependencies, omitted


_FAMILIES = {".py": (".py",), ".ts": (".ts", ".tsx"), ".tsx": (".ts", ".tsx"), ".rs": (".rs",),
             ".go": (".go",), ".java": (".java",)}
_CACHE: ContextVar[dict | None] = ContextVar("cross_file_cache", default=None)


def has_candidates(path, entries):
    """Another inventory file of the same language must exist before any target analysis pays off."""
    family = _FAMILIES.get(PurePosixPath(path).suffix.casefold())
    return bool(family) and any(other != path and other.casefold().endswith(family) for other in entries)


@contextmanager
def question_cache():
    """Within one question, the same (source, name) is analyzed once."""
    token = _CACHE.set({})
    try:
        yield
    finally:
        _CACHE.reset(token)


def _cached(kind, path, source, name, compute):
    cache = _CACHE.get()
    if cache is None:
        return compute()
    key = (kind, PurePosixPath(path).suffix.casefold(), sha256(source.encode("utf-8")).hexdigest(), name)
    if key not in cache:
        cache[key] = compute()
    return cache[key]


def _language(module):
    """Language modules load on demand, so one parser failing to import does not block the others."""
    return import_module(f".{module}", __package__)


def _python_rows(source, name, members=None):
    def compute():
        slicing = _language("slicing")
        return slicing.dependency_rows(source, name, members) if members else slicing.dependency_rows(source, name)

    try:
        return _cached("rows", ".py", source, (name, members), compute)
    except _PARSE_ERRORS:
        return {}


def _type_members(chosen):
    """For each (path, source, name): (type, members) when `Tipo.membro` names of that file share the type."""
    groups = {}
    for path, _, name in chosen:
        head, dot, member = name.partition(".")
        if dot and "." not in member:
            groups.setdefault((path, head), set()).add(member)
    found = []
    for path, _, name in chosen:
        head, _, member = name.partition(".")
        members = groups.get((path, head)) if "." not in member else None
        found.append((head, frozenset(members)) if members else None)
    return found


def _python_batch(chosen):
    """Types bring their header and only the used members; an unproven grouping falls back to the plain name."""
    rows = []
    for (_, source, name), grouped in zip(chosen, _type_members(chosen)):
        reduced = _python_rows(source, *grouped) if grouped else {}
        rows.append(reduced or _python_rows(source, name))
    return rows


def _script_batch(chosen, root):
    batch = _language("typescript_context").dependency_batch
    grouped = _type_members(chosen)
    entries = [(path, source, *member) if member else (path, source, name)
               for (path, source, name), member in zip(chosen, grouped)]
    rows = [found for found, _ in batch(entries, repo=root)]
    retry = [number for number, found in enumerate(rows) if not found and grouped[number]]
    if retry:
        for number, (found, _) in zip(retry, batch([chosen[number] for number in retry], repo=root)):
            rows[number] = found
    return rows


def _java_batch(chosen, root):
    """One JVM: a type whose members the target uses comes as those `Tipo.membro` closures, else whole."""
    entries, spans = [], []
    for (_, source, name), grouped in zip(chosen, _type_members(chosen)):
        wanted = [f"{name}.{member}" for member in sorted(grouped[1])] if grouped and "." not in name else []
        spans.append((len(entries), len(wanted)))
        entries.extend((source, target) for target in (*wanted, name))
    closures = _language("java_context").find_closures(entries, repo=root)
    rows = []
    for start, count in spans:
        merged = {}
        for closure in closures[start:start + count]:
            merged.update(closure.rows or {})
        rows.append(merged or closures[start + count].rows)
    return rows


def dependency_batch(items, root):
    """Rows of each (path, source, name) dependency target, {} when unproven; one process per language."""
    results = [{} for _ in items]
    groups = {}
    for number, (path, _, _) in enumerate(items):
        groups.setdefault(_LANGUAGES.get(PurePosixPath(path).suffix.casefold()), []).append(number)
    for language, numbers in groups.items():
        chosen = [items[number] for number in numbers]
        if language == "python":
            rows = _python_batch(chosen)
        elif language == "script":
            rows = _script_batch(chosen, root)
        elif language == "java":
            rows = _java_batch(chosen, root)
        else:
            continue
        for number, found in zip(numbers, rows):
            results[number] = dict(found or {})
    return results


def unresolved_names(path, source, name, root):
    """Names the proven target uses without defining; None when the target is unproven or unsupported."""
    return _cached("target", path, source, name, lambda: _unresolved_names(path, source, name, root))


def _unresolved_names(path, source, name, root):
    language = _LANGUAGES.get(PurePosixPath(path).suffix.casefold())
    if language == "python":
        result = _language("slicing").target_closure_dependencies(source, name)
        rows, unresolved = (result[0], result[2]) if result else ({}, ())
    elif language == "script":
        rows, unresolved = _language("typescript_context").target_with_unresolved(path, source, name, repo=root)
    elif language == "java":
        closure, = _language("java_context").find_closures([(source, name)], repo=root)
        rows, unresolved = closure.rows, closure.unresolved
    else:
        return None
    return tuple(Unresolved(*item) for item in unresolved) if rows else None


_LANGUAGES = {".py": "python", ".ts": "script", ".tsx": "script", ".rs": "script", ".go": "script", ".java": "java"}


# Contexto mínimo suficiente: the line numbers show the gaps, so structure-only lines are not sent.
_STRUCTURE = re.compile(r"^[\s{}()\[\];,]*$")
_JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+?)(\.\*)?\s*;\s*$")
_TS_IMPORT = re.compile(r"""^\s*import\s+(?:type\s+)?(.+?)\s+from\s+(['"])[^'"]*\2\s*;?\s*$""")
_GO_IMPORT = re.compile(r'^\s*(?:import\s+)?(?:([\w.]+)\s+)?"([^"]+)"\s*$')
_RUST_USE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);\s*$")
_RUST_RAW = re.compile(r'b?r(#*)"')
_CHAR = re.compile(r"'(?:\\[^']*|[^\\'\n])'")
_IDENTIFIER = re.compile(r"^[A-Za-z_$][\w$]*$")
_C_LIKE = {".java", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"}


@dataclass(frozen=True)
class _Layout:
    protected: frozenset[int]
    comments: frozenset[int]
    imports: tuple[tuple[tuple[int, ...], frozenset[str] | None], ...]


def _normalized(source):
    return source.replace("\r\n", "\n").replace("\r", "\n")


def _python_layout(source):
    """Lines inside multi-line strings are protected; tokenizer and parser must both accept the file."""
    text = _normalized(source)
    try:
        tree = ast.parse(text)
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return None
    starts = {getattr(tokenize, kind, None) for kind in ("FSTRING_START", "TSTRING_START")} - {None}
    ends = {getattr(tokenize, kind, None) for kind in ("FSTRING_END", "TSTRING_END")} - {None}
    protected, comments, code, opened = set(), set(), set(), []
    skip = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
    for token in tokens:
        if token.type == tokenize.COMMENT:
            comments.add(token.start[0])
            continue
        if token.type in skip:
            continue
        code.update(range(token.start[0], token.end[0] + 1))
        protected.update(range(token.start[0] + 1, token.end[0] + 1))
        if token.type in starts:
            opened.append(token.start[0])
        elif token.type in ends and opened:
            protected.update(range(opened.pop() + 1, token.end[0] + 1))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = {alias.asname or (alias.name if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0])
                     for alias in node.names}
            imports.append((tuple(range(node.lineno, node.end_lineno + 1)), None if "*" in names else frozenset(names)))
    return _Layout(frozenset(protected), frozenset(comments - code), tuple(imports))


def _skip_literal(line, index, state):
    """Advance inside a literal; returns (index, state) with state None once it closes on this line."""
    delimiter, escapes = state
    while index < len(line):
        if escapes and line[index] == "\\":
            index += 2
        elif line.startswith(delimiter, index):
            return index + len(delimiter), None
        else:
            index += 1
    return index, state


def _open_literal(line, index, suffix):
    if suffix == ".java" and line.startswith('"""', index):
        return index + 3, ('"""', True)
    raw = _RUST_RAW.match(line, index) if suffix == ".rs" else None
    if raw and (index == 0 or not (line[index - 1].isalnum() or line[index - 1] == "_")):
        return raw.end(), ('"' + raw.group(1), False)
    char = line[index]
    if char == '"' or char == "`" and suffix != ".rs" or char == "'" and suffix in (".ts", ".tsx", ".js", ".jsx"):
        return index + 1, (char, not (char == "`" and suffix == ".go"))
    if char == "'":
        quoted = _CHAR.match(line, index)
        return (quoted.end() if quoted else index + 1), None
    return index + 1, None


def _c_like_lines(source, suffix):
    """(protected, comment-only) line numbers; None when a literal or block comment never closes."""
    state, protected, comments = None, set(), set()
    for number, line in enumerate(_normalized(source).split("\n"), 1):
        if state is not None and state != "block":
            protected.add(number)
        code, comment, index = False, state == "block", 0
        while index < len(line):
            if state == "block":
                end = line.find("*/", index)
                index, state = (len(line), state) if end < 0 else (end + 2, None)
            elif state is not None:
                index, state = _skip_literal(line, index, state)
            elif line[index].isspace():
                index += 1
            elif line.startswith("//", index):
                comment = True
                break
            elif line.startswith("/*", index):
                comment, state, index = True, "block", index + 2
            else:
                code = True
                index, state = _open_literal(line, index, suffix)
        if state is not None and state != "block" and state[0] in ("'", '"') and suffix != ".rs":
            state = None
        if comment and not code:
            comments.add(number)
    return None if state is not None else (protected, comments)


def _ts_names(clause):
    names = set()
    inner = re.search(r"\{([^}]*)\}", clause)
    outer = re.sub(r"\{[^}]*\}", "", clause)
    for part in (inner.group(1).split(",") if inner else []) + outer.split(","):
        part = re.sub(r"^\s*(?:type\s+)?(?:\*\s+as\s+)?", "", part).strip()
        name = part.split(" as ")[-1].strip()
        if name and not _IDENTIFIER.match(name):
            return None
        if name:
            names.add(name)
    return frozenset(names) or None


def _rust_names(path):
    if "*" in path:
        return None
    head, brace, group = path.partition("{")
    items = group.rstrip().removesuffix("}").split(",") if brace else [path]
    if brace and ("{" in group or not group.rstrip().endswith("}")):
        return None
    names = set()
    for item in filter(None, (item.strip() for item in items)):
        alias = item.split(" as ")[-1].strip()
        name = alias if " as " in item else alias.split("::")[-1]
        names.add(head.rstrip(":").split("::")[-1] if name == "self" else name)
    return frozenset(names) or None


def _go_name(alias, path):
    if alias in ("_", "."):
        return None
    if alias:
        return frozenset({alias})
    segments = path.split("/")
    last = segments[-1] if not re.fullmatch(r"v\d+", segments[-1]) or len(segments) == 1 else segments[-2]
    return frozenset({last.replace("-", "_")})


def _c_like_imports(lines, suffix, skipped):
    imports, block = [], None
    for number, line in enumerate(lines, 1):
        if number in skipped:
            continue
        if suffix == ".go":
            if block is not None:
                if line.strip() == ")":
                    names = [names for _, names in block[1]]
                    union = None if None in names else frozenset().union(*names)
                    imports.append(((block[0],), union))
                    imports.extend(block[1])
                    block = None
                    continue
                entry = _GO_IMPORT.match(line.split("//")[0])
                if entry:
                    block[1].append(((number,), _go_name(entry.group(1), entry.group(2))))
                continue
            if re.match(r"^\s*import\s*\(\s*$", line):
                block = (number, [])
            elif line.lstrip().startswith("import"):
                single = _GO_IMPORT.match(line)
                if single:
                    imports.append(((number,), _go_name(single.group(1), single.group(2))))
        elif suffix == ".java":
            found = _JAVA_IMPORT.match(line)
            if found:
                imports.append(((number,), None if found.group(2) else frozenset({found.group(1).split(".")[-1]})))
        elif suffix == ".rs":
            found = _RUST_USE.match(line)
            if found:
                imports.append(((number,), _rust_names(found.group(1))))
        else:
            found = _TS_IMPORT.match(line)
            if found:
                imports.append(((number,), _ts_names(found.group(1))))
    return imports


def _c_like_layout(source, suffix):
    found = _c_like_lines(source, suffix)
    if found is None:
        return None
    protected, comments = found
    lines = _normalized(source).split("\n")
    imports = _c_like_imports(lines, suffix, protected | comments)
    return _Layout(frozenset(protected), frozenset(comments), tuple(imports))


@lru_cache(maxsize=16)
def _layout(suffix, source):
    if suffix == ".py":
        return _python_layout(source)
    return _c_like_layout(source, suffix) if suffix in _C_LIKE else None


def _kept_comments(rows, comments, code):
    """A comment stays right above a sent line or indented between sent lines of one contiguous run."""
    before, seen = set(), False
    for number in sorted(rows):
        seen = seen and number - 1 in rows
        if number in comments and seen:
            before.add(number)
        seen = seen or number in code
    kept, below, after = set(), False, False
    for number in sorted(rows, reverse=True):
        if number + 1 not in rows:
            below, after = False, False
        if number in code:
            below, after = True, True
        elif number in comments:
            if below or after and number in before and rows[number][:1].isspace():
                kept.add(number)
        else:
            below = False
    return kept


def lean_rows(path, source, rows, *, keep_comments=False):
    """Drop blank and punctuation-only lines, imports whose names no other sent line uses and loose comments.

    `keep_comments` (whole-file fallback) keeps every comment line: they may explain units or intent.

    Lines inside multi-line literals always stay; an unknown or unparsable layout keeps the rows unchanged,
    and a block is never emptied.
    """
    rows = dict(rows)
    layout = _layout(PurePosixPath(path).suffix.casefold(), source) if rows else None
    if layout is None:
        return rows
    structure = {n for n, text in rows.items() if n not in layout.protected and _STRUCTURE.match(text)}
    comments = (layout.comments - layout.protected) & rows.keys()
    imported = {n for lines, _ in layout.imports for n in lines}
    code = rows.keys() - structure - comments
    used = "\n".join(rows[n] for n in sorted(code - imported))
    dropped = set()
    for lines, names in layout.imports:
        if names is not None and not any(re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", used) for name in names):
            dropped.update(lines)
    code -= dropped
    kept = code | (comments if keep_comments else _kept_comments(rows, comments, code))
    return {n: rows[n] for n in sorted(kept)} if kept else rows
