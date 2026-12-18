"""Resolve names a cited target uses without defining them to other files of the same commit.

Only exact keys of the authorized inventory are candidates and contents come only from
`read_inventory`. A name with no single proven definition is omitted with a reason.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property, lru_cache
from hashlib import sha256
from importlib import import_module
import io
from pathlib import PurePosixPath
import re
import time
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

_GO_PACKAGE = re.compile(r"^[ \t]*package[ \t]+(\w+)", re.MULTILINE)
# Repository text is untrusted: line scans skip longer lines, and every pattern below is linear on the rest.
_MAX_LINE = 2000
_MAX_STATEMENT_LINES = 50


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

    @cached_property
    def python_modules(self):
        """Build the alias index once for this resolution, never across inventories."""
        scope = (self.scope.rpartition("/")[0] or ".") if self.scope in self.entries else self.scope
        modules = {}
        for path in self.entries:
            if path != self.path and path.casefold().endswith(".py"):
                for alias in _aliases(_module(path), scope):
                    modules.setdefault(alias, []).append(path)
        return modules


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
    splits = []
    for split in range(len(parts) - 1, minimum - 1, -1):
        module = ".".join(parts[:split])
        paths = cited.python_modules.get(module, ())
        if item.origin.startswith("."):
            # _python_origin already resolved the package. A shortened alias can
            # otherwise supply a definition from a different source root.
            paths = [path for path in paths if _module(path) == module]
        splits.append(paths)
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


def _ancestors(directory):
    while True:
        yield directory
        if directory in ("", "."):
            return
        directory = PurePosixPath(directory).parent.as_posix()


def _rust_without_root(cited, segments):
    """No lib.rs/main.rs above: `crate::a::b` is `a/b.rs` or `a/b/mod.rs` under one ancestor, only if unique."""
    if segments[0] == "crate":
        module = "/".join(segments[1:])
        if not module:
            return OUTSIDE
        return _unique(cited, [path for directory in _ancestors(cited.directory)
                               for path in (_under(directory, module + ".rs"), _under(directory, module + "/mod.rs"))])
    # `self`/`super` are relative to the cited module itself, so its directory stands in for the crate root.
    directory = cited.directory
    if PurePosixPath(cited.path).name == "mod.rs":
        directory = PurePosixPath(directory).parent.as_posix()
    return _rust_module(cited, directory, segments, [])


def _rust(cited, item):
    if not item.origin:
        return NOT_IMPORTED
    segments = item.origin.split("::")
    if segments[-1] == item.name.split(".")[0]:
        segments.pop()
    if segments[0] not in ("crate", "super", "self"):
        return EXTERNAL
    root, roots = _rust_root(cited)
    found = _rust_without_root(cited, segments) if root is None else _rust_module(cited, root, segments, roots)
    return found if found in (OUTSIDE, AMBIGUOUS) else ((found, item.name),)


def _rust_module(cited, root, segments, roots):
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
        return _unique(cited, roots)
    return _unique(cited, (_under(root, "/".join(module) + ".rs"), _under(root, "/".join(module) + "/mod.rs")))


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
        # The same (file, symbol) reached through several imports is one option; its best stage counts.
        best = {}
        for option, stage in zip(options, stages):
            best[option] = min(stage, best.get(option, stage))
        options, stages = list(best), list(best.values())
        if options and AMBIGUOUS not in reasons:
            found.append(Candidate(name, kind, tuple(options), tuple(stages)))
        else:
            omitted.append(Omission(name, kind, AMBIGUOUS if AMBIGUOUS in reasons else reasons[0]))
    return found, omitted


def _in_time(deadline):
    """A dependency analysis past its deadline stops; callers already treat ValueError as "no dependencies"."""
    if deadline is not None and time.monotonic() > deadline:
        raise ValueError("Análise de dependências excedeu o tempo.")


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


def collect(index, path, source, unresolved, root, *, name=None, question="", deadline=None):
    """Read candidate files once and keep the single proven definition of each name, up to MAX_FILES files.

    Lower priority, and never reported when unproven: producers of the target's parameter/receiver values
    (only when `name` is given) and constants the cited file imports without the target using them. Such a
    constant is sent only when it is within reach: named in `question`, used by a dependency already sent, or
    referenced anywhere in the cited file outside its imports (a sibling function counts).
    """
    extras = imported_values(path, source, unresolved)
    found, omitted = resolve(path, [*unresolved, *extras], index.entries, index.scope)
    extra = {(item.name, item.kind) for item in extras}
    found = sorted(found, key=lambda item: (item.name, item.kind) in extra)
    omitted = [item for item in omitted if (item.name, item.kind) not in extra]
    wanted = list(dict.fromkeys(option for item in found for option, _ in item.options))
    files = read_inventory(index, wanted).files if wanted else {}
    _in_time(deadline)
    private = {name for name in files if privacy_flags({name: files[name]})}
    package = _GO_PACKAGE.search(source) if path.endswith(".go") else None
    checks, reasons = _checks(found, files, private, package)
    proven = dependency_batch([(option, files[option], symbol) for _, option, symbol, _ in checks], root)
    proofs = [[] for _ in found]
    for (number, option, _, stage), rows in zip(checks, proven):
        if rows:
            proofs[number].append((stage, option, rows))
    selected, names, constants = {}, {}, 0
    _in_time(deadline)
    producers = value_producers(index, path, source, name, unresolved) if name else None
    _in_time(deadline)

    def add(option, rows, label):
        selected[option] = {**selected.get(option, {}), **rows}
        names[option] = [*names.get(option, ()), label]

    for item, candidates, reason in zip(found, proofs, reasons):
        if (item.name, item.kind) in extra:
            continue
        # The best stage among all inventory candidates decides; an unproven best one hides the rest.
        first = [entry for entry in candidates if entry[0] == min(item.stages)]
        if len(first) != 1:
            omitted.append(Omission(item.name, item.kind, AMBIGUOUS if first else reason))
            continue
        (_, option, rows), = first
        if option not in selected and len(selected) >= MAX_FILES:
            omitted.append(Omission(item.name, item.kind, LIMIT))
            continue
        add(option, rows, (item.name, item.kind))
    for dependency in producers.dependencies if producers else ():
        files.setdefault(dependency.path, producers.sources[dependency.path])
        for label in dependency.names:
            if dependency.path not in selected and len(selected) >= MAX_FILES:
                omitted.append(Omission(label[0], label[1], LIMIT))
            else:
                add(dependency.path, dict(dependency.rows), label)
    layout = _layout(PurePosixPath(path).suffix.casefold(), source)
    import_lines = {n for lines, _ in layout.imports for n in lines} if layout else set()
    reach = set(re.findall(r"[\w$]+", question)) | {
        word for option in selected for text in selected[option].values() for word in re.findall(r"[\w$]+", text)
    } | {word for number, text in enumerate(_normalized(source).split("\n"), 1) if number not in import_lines
         for word in re.findall(r"[\w$]+", text)}
    for item, candidates in zip(found, proofs):
        first = [entry for entry in candidates if entry[0] == min(item.stages)]
        if (item.name, item.kind) not in extra or len(first) != 1 or constants >= MAX_IMPORTED:
            continue
        if item.name.split(".")[-1] not in reach:
            continue
        (_, option, rows), = first
        suffix = PurePosixPath(option).suffix.casefold()
        if _defines_constant(suffix, item.name, rows) and (option in selected or len(selected) < MAX_FILES):
            add(option, rows, (item.name, IMPORTED_CONSTANT))
            constants += 1
    dependencies = []
    for option in selected:
        labels = tuple(dict.fromkeys(names[option]))
        rows = dependency_rows(option, files[option], lean_rows(option, files[option], selected[option]),
                               {name.split(".")[-1] for name, _ in labels})
        dependencies.append(Dependency(option, tuple(sorted(rows.items())), labels))
    dependencies = tuple(dependencies)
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
_GO_IMPORT = re.compile(r'^\s*(?:import\s+)?(?:([\w.]+)\s+)?"([^"]+)"\s*$')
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
    text = _normalized(source).removeprefix("\ufeff")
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


def _squeezed(text):
    """One space for each whitespace run: boolean matches on it cannot backtrack over long runs."""
    return " ".join(text.split())


def ts_import(statement):
    """(clause, module) of `import CLAUSE from "module"`, parsed by hand; None for anything else."""
    text = _squeezed(statement)
    if text.endswith(";"):
        text = text[:-1].rstrip()
    if not text.startswith("import ") or len(text) < 2 or text[-1] not in "'\"":
        return None
    opening = text.rfind(text[-1], 0, len(text) - 1)
    module = text[opening + 1:-1]
    head = text[:opening].rstrip()
    if opening < 0 or "'" in module or '"' in module or not head.endswith(" from"):
        return None
    clause = head[len("import "):-len(" from")].strip()
    clause = clause[len("type "):].strip() if clause.startswith("type ") else clause
    return (clause, module) if clause and not any(char in clause for char in ";'\"") else None


def rust_use(statement):
    """The path of `[pub[(..)]] use PATH;`, parsed by hand; None for anything else."""
    text = _squeezed(statement)
    if not text.endswith(";"):
        return None
    text = text[:-1].rstrip()
    if text.startswith("pub"):
        rest = text[3:]
        if rest.startswith("("):
            close = rest.find(")")
            if close < 0:
                return None
            rest = rest[close + 1:]
        if not rest.startswith(" "):
            return None
        text = rest.lstrip()
    if not text.startswith("use "):
        return None
    path = text[4:].strip()
    return path if path and ";" not in path else None


def statements(source, starts, ends):
    """Statements beginning on a line that starts with one of `starts`, joined until a line ends with `ends`.

    Each statement spans at most _MAX_STATEMENT_LINES lines; longer lines are skipped, so the scan is linear.
    """
    lines = _normalized(source).split("\n")
    for number, line in enumerate(lines):
        stripped = line.lstrip()
        if len(line) > _MAX_LINE or not stripped.startswith(starts):
            continue
        parts = []
        for following in lines[number:number + _MAX_STATEMENT_LINES]:
            if len(following) > _MAX_LINE:
                break
            parts.append(following)
            if following.rstrip().endswith(ends):
                yield " ".join(parts)
                break


def _c_like_imports(lines, suffix, skipped):
    imports, block = [], None
    for number, line in enumerate(lines, 1):
        if number in skipped or len(line) > _MAX_LINE:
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
                entry = _GO_IMPORT.match(_squeezed(line.split("//")[0]))
                if entry:
                    block[1].append(((number,), _go_name(entry.group(1), entry.group(2))))
                continue
            if _squeezed(line) in ("import (", "import("):
                block = (number, [])
            elif line.lstrip().startswith("import"):
                single = _GO_IMPORT.match(_squeezed(line))
                if single:
                    imports.append(((number,), _go_name(single.group(1), single.group(2))))
        elif suffix == ".java":
            found = _JAVA_IMPORT.match(_squeezed(line))
            if found:
                imports.append(((number,), None if found.group(2) else frozenset({found.group(1).split(".")[-1]})))
        elif suffix == ".rs":
            found = rust_use(line)
            if found:
                imports.append(((number,), _rust_names(found)))
        else:
            found = ts_import(line)
            if found:
                imports.append(((number,), _ts_names(found[0])))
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


def caller_rows(path, source, rows):
    """Omit standalone comments from call sites, keeping literal text, imports and closing delimiters."""
    layout = _layout(PurePosixPath(path).suffix.casefold(), source)
    if layout is None:
        return rows
    comments = layout.comments - layout.protected
    return {n: text for n, text in rows.items() if n not in comments}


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
    used = set(re.findall(r"[\w$]+", "\n".join(rows[n] for n in sorted(code - imported))))
    dropped = set()
    for lines, names in layout.imports:
        if names is not None and not names & used:
            dropped.update(lines)
    code -= dropped
    kept = code | (comments if keep_comments else _kept_comments(rows, comments, code))
    return {n: rows[n] for n in sorted(kept)} if kept else rows


_PACKAGE = re.compile(r"^\s*package\s+[\w.]+\s*;?\s*$")
_RENAMED = re.compile(r"\bas\b")


def dependency_rows(path, source, rows, requested):
    """A dependency block keeps its definitions, not its own imports or `package` line (the second hop).

    Kept: an import of a requested name (a re-export is its definition), renamed imports, imports without names
    (side effects, wildcards), `__future__` imports; a block that would be left empty keeps every row.
    """
    rows = dict(rows)
    suffix = PurePosixPath(path).suffix.casefold()
    layout = _layout(suffix, source) if rows else None
    if layout is None:
        return rows
    lines = _normalized(source).split("\n")
    dropped = set()
    for numbers, names in layout.imports:
        text = " ".join(lines[n - 1] for n in numbers if n <= len(lines))
        if not names or names & requested or "__future__" in text or suffix == ".go" and _GO_RENAMED.match(text):
            continue
        if suffix != ".go" and _RENAMED.search(text):
            continue
        dropped.update(numbers)
    for numbers, _ in layout.imports if suffix == ".go" else ():
        header = numbers[0]
        if header not in dropped or _squeezed(lines[header - 1]) not in ("import (", "import("):
            continue
        closing = next((n for n in range(header + 1, len(lines) + 1) if lines[n - 1].strip() == ")"), None)
        inner = set(range(header + 1, closing or header + 1))
        if closing is None or any(n in rows and n not in dropped for n in inner):
            dropped.discard(header)  # A kept entry keeps its `import (` ... `)` frame.
        else:
            dropped.add(closing)
    if suffix in (".java", ".go"):
        dropped.update(n for n in rows if n not in layout.protected and _PACKAGE.match(rows[n]))
    kept = {n: text for n, text in rows.items() if n not in dropped}
    return kept if kept else rows


# The keyword itself is never the alias: `import "os"` must not read as `import` renaming "os".
_GO_RENAMED = re.compile(r'^\s*(?:import\s+)?(?!import\b)[\w.]+\s+"')


# Classe 4: constants the cited file imports, even when the target itself does not use them.

IMPORTED_CONSTANT = "constante importada sem uso no alvo"
MAX_IMPORTED = 5
MAX_IMPORTED_SCAN = 8
_CONSTANT_ROWS = 6
_JAVA_STATIC = re.compile(r"import static ([\w.]+)\.(\w+) ?;")
_CONSTANT_DEFINITIONS = {
    ".py": r"^(?!.*\blambda\b)(?:{0}\s*(?::[^=]*)?=(?!=)|class\s+{0}\s*\([^)]*Enum)",
    ".ts": r"^(?!.*=>)(?!.*\bfunction\b).*(?:\b(?:const|let|var)\s+{0}\b|\benum\s+{0}\b)",
    ".rs": r"\b(?:const|static)\s+{0}\s*:|\benum\s+{0}\b",
    ".java": r"\bfinal\b[^=(]*\b{0}\s*=|\benum\s+{0}\b",
}
_CONSTANT_DEFINITIONS[".tsx"] = _CONSTANT_DEFINITIONS[".ts"]


def _python_imported(source):
    try:
        tree = ast.parse(_normalized(source))
    except _PARSE_ERRORS:
        return []
    return [(alias.name, "." * node.level + (node.module or "")) for node in tree.body
            if isinstance(node, ast.ImportFrom) for alias in node.names if alias.name != "*"]


def _script_imported(source):
    found = []
    for statement in statements(source, ("import ", "import\t", "import{"), ("'", '"', ";")):
        parsed = ts_import(statement.replace("import{", "import {", 1))
        if parsed is None:
            continue
        inner = re.search(r"\{([^{}]*)\}", parsed[0])
        for part in inner.group(1).split(",") if inner else ():
            original = re.sub(r"^\s*type\s+", "", part).split(" as ")[0].strip()
            if _IDENTIFIER.match(original):
                found.append((original, parsed[1]))
    return found


def _rust_imported(source):
    found = []
    for statement in statements(source, ("use ", "pub "), (";",)):
        path = rust_use(statement)
        if path is None:
            continue
        head, brace, group = path.partition("{")
        if "{" in group or "*" in path or not head.startswith(("crate::", "super::", "self::")):
            continue
        for item in group.rstrip(" }").split(",") if brace else [path]:
            full = (head if brace else "") + item.strip().split(" as ")[0].strip()
            name = full.rsplit("::", 1)[-1]
            if name != "self" and _IDENTIFIER.match(name):
                found.append((name, full))
    return found


def imported_values(path, source, unresolved):
    """Names imported by the cited file that the target does not use: candidates for unused-constant defects."""
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py":
        found = _python_imported(source)
    elif suffix in (".ts", ".tsx"):
        found = _script_imported(_normalized(source))
    elif suffix == ".rs":
        found = _rust_imported(_normalized(source))
    elif suffix == ".java":
        found = [(f"{match.group(1).rsplit('.', 1)[-1]}.{match.group(2)}", match.group(1))
                 for statement in statements(source, ("import ",), (";",))
                 if (match := _JAVA_STATIC.fullmatch(_squeezed(statement)))]
    else:
        return ()
    used = {item.name.split(".")[0] for item in unresolved} | {item.name for item in unresolved}
    kept = [Unresolved(name, "constante", origin) for name, origin in dict.fromkeys(found) if name not in used]
    return tuple(kept[:MAX_IMPORTED_SCAN])


def _defines_constant(suffix, symbol, rows):
    """A short proven definition that is a constant or an enum, never a function or other type."""
    pattern = _CONSTANT_DEFINITIONS.get(suffix)
    if not pattern or not rows or len(rows) > _CONSTANT_ROWS or any(len(text) > _MAX_LINE for text in rows.values()):
        return False
    definition = re.compile(pattern.format(re.escape(symbol.split(".")[-1])))
    return any(definition.search(text) for text in rows.values())


# Classe 6: who builds the values the target receives (parameter and receiver types).

PRODUCER = "produtor do valor"
MANY_PRODUCERS = "mais de 2 produtores"
MAX_PRODUCERS = 2
_MAX_PRODUCED_TYPES = 2
_MAX_SCANNED = 32  # snapshot.MAX_FILES: one capture reads them all; a partial read proves no producer
_MAX_STATEMENT = 6
_MAX_ARGUMENTS = 3
_ARGUMENT_WINDOW = 30
_TEST_PATH = re.compile(r"(?:^|/)(?:tests?|__tests__)/|(?:^|/)test_[^/]*\.py$|_test\.(?:py|go)$|"
                        r"\.(?:test|spec)\.tsx?$|Tests?\.java$")
_MODIFIERS = r"(?:(?:public|private|protected|static|final|abstract|synchronized|native|default|async|readonly|override)\s+)*"
_CONTROL = re.compile(r"^\s*(?:if|for|while|switch|catch|return|new|throw|else|do|try|case|await|yield)\b")
_FUNCTION_HEADERS = {
    ".py": re.compile(r"^\s*(?:async\s+)?def\s"),
    ".go": re.compile(r"^func\b"),
    ".rs": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:const|async|unsafe)\s+)*fn\s"),
    ".ts": re.compile(r"\bfunction\b|=>\s*\{\s*$|^\s*" + _MODIFIERS + r"[\w$]+\s*(?:<[^>]*>)?\([^;]*\)\s*(?::[^;=]*)?\{\s*$"),
    ".java": re.compile(r"^\s*(?:@\w+\s+)*" + _MODIFIERS + r"(?:<[^>]*>\s*)?(?:[\w.<>\[\], ?]+\s+)?\w+\s*\([^;]*$"),
}
_FUNCTION_HEADERS[".tsx"] = _FUNCTION_HEADERS[".ts"]
_OWNER_HEADER = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?" + _MODIFIERS
                           + r"(?:sealed\s+)?(?:class|interface|enum|record|impl|object|trait)\b")
# Text right before the target name in its own declaration.
_NAME_PREFIX = {
    ".py": re.compile(r"^\s*(?:async\s+)?def\s+$"),
    ".go": re.compile(r"^func\s+(?:\([^)]*\)\s*)?$"),
    ".rs": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:const|async|unsafe)\s+)*fn\s+$"),
    ".ts": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?\s+|" + _MODIFIERS
                      + r"|(?:const|let|var)\s+)$"),
    ".java": re.compile(r"^\s*(?:@\w+\s+)*" + _MODIFIERS + r"(?:<[^>]*>\s*)?(?:[\w.<>\[\], ?]+\s+)?$"),
}
_NAME_PREFIX[".tsx"] = _NAME_PREFIX[".ts"]
_PRODUCER_PATTERNS = {
    ".py": r"(?<![\w.]){0}\s*\(",
    ".ts": r"\bnew\s+{0}\s*[(<]|:\s*{0}\s*=(?![=>])|\bas\s+{0}\b|\bsatisfies\s+{0}\b",
    ".java": r"\bnew\s+{0}\s*[(<{{]",
    ".go": r"(?<![\w\].*]){0}\s*\{{",
    ".rs": r"(?<![\w:]){0}\s*\{{",
}
_PRODUCER_PATTERNS[".tsx"] = _PRODUCER_PATTERNS[".ts"]
_NOT_PRODUCER_PREFIX = re.compile(r"(?:\)|->|\bimpl|\bfor|\bstruct|\benum|\bunion|\btrait|\btype|\bclass|\bdef|>)\s*$")
_LOCAL_TYPE = r"(?:class|struct|interface|enum|record|type|trait)\s+{0}\b"


@dataclass(frozen=True)
class Producers:
    """Producer statements of the target's argument types: other files as dependencies, the cited file apart."""
    dependencies: tuple[Dependency, ...]
    omitted: tuple[Omission, ...]
    local_rows: dict
    sources: dict


_NO_PRODUCERS = Producers((), (), {}, {})


def _indent(text):
    return len(text) - len(text.lstrip())


def _comment(text):
    return text.lstrip().startswith(("//", "#", "*", "/*"))


def _balance(text):
    return sum(text.count(c) for c in "([{") - sum(text.count(c) for c in ")]}")


def _block_end(suffix, lines, start):
    """Last line index of the block opened at `start` (indentation for Python, braces elsewhere)."""
    if suffix == ".py":
        end = start
        for number in range(start + 1, len(lines)):
            if lines[number].strip() and _indent(lines[number]) <= _indent(lines[start]):
                break
            end = number
        return end
    depth, opened = 0, False
    for number in range(start, len(lines)):
        depth += lines[number].count("{") - lines[number].count("}")
        opened = opened or "{" in lines[number]
        if opened and depth <= 0:
            return number
    return len(lines) - 1


def _enclosing(suffix, lines, number, pattern):
    """Nearest line above with less indentation matching `pattern`; block openers in between are skipped."""
    threshold = _indent(lines[number])
    for above in range(number - 1, -1, -1):
        text = lines[above]
        if not text.strip() or _comment(text) or _indent(text) >= threshold:
            continue
        if len(text) <= _MAX_LINE and pattern.search(_squeezed(text)) and not (suffix != ".py" and _CONTROL.match(text)):
            return above
        threshold = _indent(text)
        if threshold == 0:
            return None
    return None


def _target_header(suffix, lines, name):
    """(line index, parameter text) of the target's unique declaration, None when unproven."""
    prefix = _NAME_PREFIX.get(suffix)
    owner, _, member = name.rpartition(".")
    if prefix is None or not member:
        return None
    use = re.compile(rf"(?<![\w$.]){re.escape(member)}[ \t]*(?:<[^<>]*>[ \t]*)?(?:\(|(?::[^=]*)?=[ \t]*(?:async[ \t]+)?(?:\(|function))")
    found = []
    for number, text in enumerate(lines):
        match = use.search(text) if len(text) <= _MAX_LINE else None
        if not match or not prefix.match(_squeezed(text[:match.start()]) + " ") or _CONTROL.match(text):
            continue
        tail = " ".join(line[:_MAX_LINE] for line in lines[number:number + 8])
        start = text.index("(", match.start()) if "(" in text[match.start():] else None
        if start is None:
            continue
        depth, end = 0, None
        for offset, char in enumerate(tail[start:], start):
            depth += {"(": 1, ")": -1}.get(char, 0)
            if depth == 0:
                end = offset
                break
        rest = tail[end + 1:end + 200] if end else ""
        if end is None or (suffix not in (".py", ".go", ".rs") and rest.lstrip().startswith(";")):
            continue
        found.append((number, (text[:match.start()] if suffix == ".go" else "") + tail[start:end + 1]))
    if owner and len(found) > 1:
        owned = re.compile(rf"\b{re.escape(owner.split('.')[-1])}\b")
        found = [(number, params) for number, params in found if owned.search(
            params if suffix == ".go" else lines[_owner_line(suffix, lines, number)])]
    return found[0] if len(found) == 1 else None


def _owner_line(suffix, lines, number):
    owner = _enclosing(suffix, lines, number, _OWNER_HEADER)
    return number if owner is None else owner


def _signature_types(index, path, source, lines, name, unresolved):
    """Parameter (and Go receiver) types defined in the commit: in the cited file or resolved to another file."""
    suffix = PurePosixPath(path).suffix.casefold()
    header = _target_header(suffix, lines, name)
    if header is None:
        return None, []
    found, _ = resolve(path, [item for item in unresolved if "." not in item.name], index.entries, index.scope)
    known = {item.name for item in found}
    types = []
    squeezed = [_squeezed(line) for line in lines if len(line) <= _MAX_LINE]
    for word in dict.fromkeys(re.findall(r"(?<![\w$.])([A-Z][\w$]*)", header[1])):
        local = re.compile(r"(?:export )?(?:pub(?:\([^)]*\))? )?" + _MODIFIERS + _LOCAL_TYPE.format(re.escape(word)))
        if word in known or any(local.match(line) for line in squeezed):
            types.append(word)
    return header[0], types[:_MAX_PRODUCED_TYPES]


def _producer_lines(suffix, lines, kind):
    pattern = re.compile(_PRODUCER_PATTERNS[suffix].format(re.escape(kind)))
    for number, text in enumerate(lines):
        if _comment(text) or len(text) > _MAX_LINE:
            continue
        for match in pattern.finditer(text):
            if suffix in (".go", ".rs", ".py") and _NOT_PRODUCER_PREFIX.search(_squeezed(text[:match.start()])):
                continue
            yield number, match.start()
            break


def _producer_rows(suffix, lines, number, column):
    """The producer statement, the lines above defining names it uses, and the headers locating it."""
    end, depth = number, _balance(lines[number][column:])
    while depth > 0 and end + 1 < len(lines) and end - number < _MAX_STATEMENT - 1:
        end += 1
        depth += _balance(lines[end])
    rows = set(range(number, end + 1))
    header = _enclosing(suffix, lines, number, _FUNCTION_HEADERS[suffix])
    if header is not None:
        rows.add(header)
        owner = _enclosing(suffix, lines, header, _OWNER_HEADER) if _indent(lines[header]) else None
        rows.update(() if owner is None else (owner,))
    floor = header + 1 if header is not None else max(0, number - _ARGUMENT_WINDOW)
    statement = " ".join(line[:_MAX_LINE] for line in lines[number:end + 1])[column:]
    defined = 0
    for word in dict.fromkeys(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)", statement)):
        if defined >= _MAX_ARGUMENTS:
            break
        assignment = re.compile(rf"(?<![\w$.]){re.escape(word)}[ \t]*(?::[^=;]{{0,200}})?(?::=|=(?![=>]))")
        line = next((above for above in range(number - 1, floor - 1, -1)
                     if not _comment(lines[above]) and len(lines[above]) <= _MAX_LINE
                     and assignment.search(lines[above])), None)
        if line is not None:
            rows.add(line)
            defined += 1
    return {line + 1: lines[line] for line in sorted(rows)}


def _scanned(index, path, family):
    """Same-language, non-test inventory files, nearest directories first."""
    parts = PurePosixPath(path).parent.parts

    def distance(other):
        shared = 0
        for mine, theirs in zip(parts, PurePosixPath(other).parent.parts):
            if mine != theirs:
                break
            shared += 1
        return -shared, other

    others = [other for other in index.entries if other != path and other.casefold().endswith(family)
              and not _TEST_PATH.search(other) and _safe(other, index.entries)]
    return sorted(others, key=distance)[:_MAX_SCANNED]


def value_producers(index, path, source, name, unresolved):
    """Up to 2 producers per parameter/receiver type of the target (`new T(`, `T{`, `&T{`, `: T =`, `T(`).

    `dependencies` holds producers in other files; `local_rows` those in the cited file outside the target,
    to be merged into the target block. More than 2 producers of a type send none (an unproven omission that
    `collect` does not report), and nothing is concluded unless every scanned file was actually read.
    """
    key = (path, name, tuple(unresolved))
    return _cached("producers", path, source, key, lambda: _value_producers(index, path, source, name, unresolved))


def _value_producers(index, path, source, name, unresolved):
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix not in _PRODUCER_PATTERNS or not _safe(path, index.entries):
        return _NO_PRODUCERS
    lines = _normalized(source).split("\n")
    header, types = _signature_types(index, path, source, lines, name, unresolved)
    if not types:
        return _NO_PRODUCERS
    target = range(header, _block_end(suffix, lines, header) + 1)
    wanted = _scanned(index, path, _FAMILIES[suffix])
    files = read_inventory(index, wanted).files if wanted else {}
    if set(wanted) - files.keys() or any(privacy_flags({other: files[other]}) for other in wanted):
        # A file left out by the capture limits or the privacy check could hold a producer: prove nothing.
        return _NO_PRODUCERS
    texts = {path: lines, **{other: _normalized(files[other]).split("\n") for other in wanted}}
    found, omitted, local = {}, [], {}
    for kind in types:
        places = [(other, number, column) for other, text in texts.items()
                  for number, column in _producer_lines(suffix, text, kind)
                  if not (other == path and number in target)]
        if len(places) > MAX_PRODUCERS:
            omitted.append(Omission(kind, PRODUCER, MANY_PRODUCERS))
            continue
        for other, number, column in places:
            rows = _producer_rows(suffix, texts[other], number, column)
            if other == path:
                local.update(rows)
            else:
                rows_before, labels = found.get(other, ({}, []))
                found[other] = ({**rows_before, **rows}, [*labels, (kind, PRODUCER)])
    dependencies = tuple(Dependency(other, tuple(sorted(rows.items())), tuple(dict.fromkeys(labels)))
                         for other, (rows, labels) in found.items())
    local = lean_rows(path, source, local) if local else {}
    return Producers(dependencies, tuple(omitted), local, {other: files[other] for other in found})
