"""Resolve names a cited target uses without defining them to other files of the same commit.

Only exact keys of the authorized inventory are candidates and contents come only from
`read_inventory`. A name with no single proven definition is omitted with a reason.
"""
from __future__ import annotations

import ast
import time
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property, lru_cache
from hashlib import sha256
from importlib import import_module
from pathlib import PurePosixPath

from . import lazy_re as re
from .architecture import _aliases, _lookup_module, _module, _relative_base
from .languages import SCRIPT_SUFFIXES
from .privacy import privacy_flags
from .python_bindings import parse_source, physical_lines
from .python_calls import _imported_module, _package_bindings
from .python_parsing import identifier_form, parse_module
from .review import ProviderError
from .snapshot import read_inventory

from .source_layout import (
    _GO_PACKAGE, _IDENTIFIER, _LANGUAGES, _MAX_LINE, _PARSE_ERRORS, _layout, _normalized, _squeezed,
    caller_rows as caller_rows, dependency_rows, lean_rows, rust_use, statements, ts_import,
)

MAX_FILES = 3
_FIRST_KINDS = {"tipo", "constante"}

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
    together: frozenset[str] = frozenset()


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
            if path.casefold().endswith(".py"):
                for alias in _aliases(_module(path), scope):
                    modules.setdefault(alias, set()).add(path)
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
    options = []
    relative = item.origin.startswith(".")
    for split in range(len(parts) - 1, minimum - 1, -1):
        module = ".".join(parts[:split])
        path, ambiguous = _lookup_module(cited.python_modules, module, relative=relative)
        if ambiguous or (path and _imported_module(module, cited.python_modules, relative=relative) is None):
            return AMBIGUOUS
        if path and path != cited.path:
            options.append((path, ".".join(parts[split:])))
    return tuple(options) or OUTSIDE


def _python_references(cited, unresolved):
    """For `from pkg import x; x.y`, prefer the qualified use only when pkg.x is a module."""
    roots = {(item.name, item.origin) for item in unresolved}
    chosen, qualified = [], set()
    for item in unresolved:
        head, dot, _ = item.name.partition(".")
        if dot and item.kind != "membro" and (head, item.origin) in roots:
            parts, _ = _python_origin(cited, item.origin, head)
            if not parts:
                continue
            module, multiple = _lookup_module(cited.python_modules, ".".join(parts),
                                              relative=item.origin.startswith("."))
            if not module and not multiple:
                continue
            qualified.add((head, item.origin))
        chosen.append(item)
    return [item for item in chosen if (item.name, item.origin) not in qualified]


_TYPED = {".ts", ".tsx", ".mts", ".cts"}
_TYPED_TWINS = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}


def _typescript(cited, item):
    """Only relative imports: the module file, with or without its extension, or the directory index."""
    if not item.origin:
        return NOT_IMPORTED
    if not item.origin.startswith(("./", "../")):
        return EXTERNAL
    base = _join(cited.directory, item.origin)
    if not base:
        return OUTSIDE
    suffix = PurePosixPath(base).suffix.casefold()
    if suffix in SCRIPT_SUFFIXES:
        # TypeScript writes the extension of the generated file: `./tax.js` is `tax.ts`.
        typed, plain = [base[:-len(suffix)] + twin for twin in _TYPED_TWINS.get(suffix, ())], [base]
    else:
        typed, plain = ([base + end for end in (*suffixes, *("/index" + suffix for suffix in suffixes))]
                        for suffixes in ((".ts", ".tsx"), (".js", ".jsx")))
    # A module next to its generated file is the one of the importer's own language.
    first, second = (typed, plain) if PurePosixPath(cited.path).suffix.casefold() in _TYPED else (plain, typed)
    if (found := _unique(cited, first)) == OUTSIDE:
        found = _unique(cited, second)
    return found if found in (OUTSIDE, AMBIGUOUS) else ((found, item.name),)


@lru_cache(maxsize=64)
def _script_modules(source):
    """((imported names, whether the whole module comes, module text), ...) of the static imports of one script."""
    found = []
    starts = ("import ", "import\t", "import{", "const ", "let ", "var ")
    for statement in statements(source, starts, ("'", '"', ";", ")")):
        if "require" not in statement and not statement.lstrip().startswith("import"):
            continue
        if (parsed := ts_import(statement.replace("import{", "import {", 1))) is None:
            continue
        clause, module = parsed
        inner = re.search(r"\{([^{}]*)\}", clause)
        names = {re.sub(r"^\s*type\s+", "", part).split(" as ")[0].strip() for part in inner[1].split(",")} if inner else set()
        found.append((frozenset(names), "* as " in clause, module))
    return tuple(found)


def script_links(path, source, name, target, entries, scope="."):
    """Whether the script file `path` imports `name` from the `target` file, by name or through the whole module.

    A default import and a barrel that exports the name again prove nothing here.
    """
    cited = None
    for names, whole, module in _script_modules(source):
        if name not in names and not whole:
            continue
        cited = cited or _Cited(path, frozenset(entries), scope)
        found = _typescript(cited, Unresolved(name, "chamada", module))
        if isinstance(found, tuple) and found[0][0] == target:
            return True
    return False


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


_RESOLVERS = {".py": _python, ".rs": _rust, ".go": _go, ".java": _java,
              **dict.fromkeys(SCRIPT_SUFFIXES, _typescript)}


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
    if resolver is _python:
        unresolved = _python_references(cited, tuple(unresolved))
    groups = {}
    for item in dict.fromkeys(unresolved):
        # Distinct Python aliases can legitimately use two modules' definitions of the same symbol.
        groups.setdefault((item.name, item.kind, item.origin if resolver is _python else None), []).append(item)
    found, omitted = [], []
    for (name, kind, _), items in sorted(groups.items(), key=lambda pair: pair[0][1] not in _FIRST_KINDS):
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
    if deadline is not None and time.monotonic() >= deadline:
        raise ValueError("Análise de dependências excedeu o tempo.")


def _mentions(source, symbol):
    return all(re.search(rf"(?<![\w$]){re.escape(part)}(?![\w$])", source) for part in symbol.split("."))


def _package_object(item, files, private, packages):
    """An object declared in __init__.py may hide a same-named child of that package."""
    head, dot, _ = item.name.partition(".")
    if not dot or item.kind == "membro" or len(item.options) < 2:
        return None
    for path, symbol in item.options:
        if symbol != item.name or not path.endswith("/__init__.py"):
            continue
        if path not in packages:
            try:
                tree = parse_source(files[path]) if path in files and path not in private else None
            except _PARSE_ERRORS:
                tree = None
            packages[path] = _package_bindings(tree)
        names = packages[path]
        if "*" in names or head in names:
            return path, head


def _checks(found, files, private, package, deadline=None):
    """Options worth proving; an unreadable or private option leaves its reason when nothing else proves."""
    checks, reasons, packages = [], [NOT_FOUND] * len(found), {}
    for number, item in enumerate(found):
        _in_time(deadline)
        obj = _package_object(item, files, private, packages)
        options = [(obj, 0)] if obj else zip(item.options, item.stages)
        for (option, symbol), stage in options:
            _in_time(deadline)
            text = files.get(option)
            if text is None or option in private:
                reasons[number] = UNREADABLE if text is None else PRIVATE
                continue
            other = _GO_PACKAGE.search(text) if package else None
            searchable = identifier_form(text) if option.casefold().endswith(".py") else text
            if _mentions(searchable, symbol) and (package is None or other and other.group(1) == package.group(1)):
                checks.append((number, option, symbol, stage))
    return checks, reasons


def _read_options(index, found, package, deadline):
    wanted = list(dict.fromkeys(option for item in found for option, _ in item.options if option in index.entries))
    limits = {} if deadline is None else {"deadline": deadline}
    files = read_inventory(index, wanted, **limits).files if wanted else {}
    _in_time(deadline)
    private = {name for name, contents in files.items() if privacy_flags({name: contents})}
    checks, reasons = _checks(found, files, private, package, deadline)
    return files, checks, reasons


def _script_imports(index, path, imports, deadline):
    """Warm only explicit, checked imports. Leave selection and proof to collect, including new names."""
    from . import git_batch, git_cache, snapshot

    if index is None or not imports or len(imports) > MAX_IMPORTED_SCAN or git_cache.current() is None:
        return ()
    # The final proof can change the order of candidates. Only read ahead when even a different
    # order would still fit the same capture budget, including names the parser has yet to discover.
    if (len(index.entries) > snapshot.MAX_FILES
            or sum(entry.size for entry in index.entries.values()) > snapshot.MAX_TOTAL_BYTES):
        return ()
    found, _ = resolve(path, imports, index.entries, index.scope)
    if any(len(item.options) != 1 for item in found) or len({item.options[0][0] for item in found}) > MAX_FILES:
        return ()
    _in_time(deadline)
    try:
        files, checks, _ = _read_options(index, found, None, deadline)
    except (OSError, git_batch.ReadInterrupted):
        # A failed optimization must not suppress the normal lookup after parsing the cited file.
        _in_time(deadline)
        return ()
    return [(option, files[option], symbol) for _, option, symbol, _ in checks]


def _resolution_paths(index, path):
    """Oversized Python modules can make an import ambiguous even though their text cannot be captured."""
    return getattr(index, "resolution_paths", index.entries) if path.casefold().endswith(".py") else index.entries


def _reexport_calls(index, path, source, name, packages, files, deadline):
    """Match calls in the target with a single explicit import in a readable package."""
    from .python_calls import _CallScope, _ImportIndex
    from .python_closure import _CLOSURE_ERRORS, _closure_parts
    from .python_flow import _function_calls

    try:
        _, _, tree, _, function, _, _ = _closure_parts(source, name)
    except _CLOSURE_ERRORS:
        return {}
    modules = _Cited(path, _resolution_paths(index, path), index.scope).python_modules
    trees, possible = {}, set()
    for package in packages:
        _in_time(deadline)
        try:
            trees[package] = parse_source(files[package])
        except _PARSE_ERRORS:
            continue
        for statement in trees[package].body:
            if not isinstance(statement, ast.ImportFrom):
                continue
            base = _relative_base(package, _module(package), statement)
            dest = _imported_module(base, modules, relative=bool(statement.level)) if base else None
            if dest != path and dest in index.entries:
                possible.update((dest, alias.name) for alias in statement.names
                                if (alias.asname or alias.name) in packages[package])
    if not possible:
        return {}

    # Resolve shadowing and competing imports before spending any more of the capture budget.
    imports = _ImportIndex(modules, possible, trees.get)
    scope = _CallScope(imports.bindings(path, tree), path, function, imports)
    lines = physical_lines(source)
    calls = {}
    for call, local in _function_calls(function, scope):
        _in_time(deadline)
        if len(lines[call.lineno - 1]) > _MAX_LINE or len(lines[call.func.end_lineno - 1]) > _MAX_LINE:
            continue
        link = scope.function_link(call, local)
        if link.export and not (link.export.rows or link.first_load or link.replacement):
            calls[link.site] = link.export
    return calls


def _python_reexports(index, path, source, name, found, checks, files, proofs, deadline):
    """Only offer an import when the actual definition also fits and passes the ordinary checks."""
    if not name or "." in name:
        return {}
    packages = {}
    for number, package, symbol, _ in checks:
        if (package.endswith("/__init__.py") and symbol.isidentifier()
                and not any(option == package for _, option, _ in proofs[number])):
            packages.setdefault(package, set()).add(symbol)
    if not packages or not (calls := _reexport_calls(index, path, source, name, packages, files, deadline)):
        return {}

    from . import snapshot
    from .python_aliases import _import_lines

    reserved = {option for item in found for option, _ in item.options if option in index.entries}
    reserved.add(path)
    used = sum(index.entries[p].size for p in reserved)
    paths = []
    for export in calls.values():
        dest, _ = export.target
        if dest in reserved:
            continue
        size = index.entries[dest].size
        if len(reserved) >= snapshot.MAX_FILES or used + size > snapshot.MAX_TOTAL_BYTES:
            continue
        reserved.add(dest)
        paths.append(dest)
        used += size
    if paths:
        _in_time(deadline)
        limits = {} if deadline is None else {"deadline": deadline}
        files.update(read_inventory(index, paths, **limits).files)

    exports = {}
    for number, package, symbol, stage in checks:
        _in_time(deadline)
        export = calls.get((package, symbol))
        if not export:
            continue
        dest, target = export.target
        if dest not in files or privacy_flags({dest: files[dest]}):
            continue
        lines = physical_lines(files[package])
        selected = _import_lines(export.origin)
        if any(n > len(lines) or len(lines[n - 1]) > _MAX_LINE for n in selected):
            continue
        if rows := _python_rows(files[dest], target):
            proofs[number].append((stage, package, {n: lines[n - 1] for n in selected}))
            exports[number, package] = (dest, target, rows)
    return exports


def collect(index, path, source, unresolved, root, *, name=None, question="", deadline=None):
    """Read candidate files once and keep the single proven definition of each name, up to MAX_FILES files.

    Lower priority, and never reported when unproven: producers of the target's parameter/receiver values
    (only when `name` is given) and constants the cited file imports without the target using them. Such a
    constant is sent only when it is within reach: named in `question`, used by a dependency already sent, or
    referenced anywhere in the cited file outside its imports (a sibling function counts).
    """
    _in_time(deadline)
    extras = imported_values(path, source, unresolved)
    found, omitted = resolve(path, [*unresolved, *extras], _resolution_paths(index, path), index.scope)
    extra = {(item.name, item.kind) for item in extras}
    found = sorted(found, key=lambda item: (item.name, item.kind) in extra)
    omitted = [item for item in omitted if (item.name, item.kind) not in extra]
    package = _GO_PACKAGE.search(source) if path.endswith(".go") else None
    files, checks, reasons = _read_options(index, found, package, deadline)
    proven = dependency_batch([(option, files[option], symbol) for _, option, symbol, _ in checks], root,
                              deadline=deadline)
    proofs = [[] for _ in found]
    for (number, option, _, stage), rows in zip(checks, proven):
        if rows:
            proofs[number].append((stage, option, rows))
    reexports = (_python_reexports(index, path, source, name, found, checks, files, proofs, deadline)
                 if path.casefold().endswith(".py") else {})
    selected, names, constants, groups = {}, {}, 0, {}
    _in_time(deadline)
    producers = value_producers(index, path, source, name, unresolved) if name else None
    _in_time(deadline)

    def add(option, rows, label):
        selected[option] = {**selected.get(option, {}), **rows}
        names[option] = [*names.get(option, ()), label]

    # A block for one of two imported homonyms cannot replace the other's import line.
    origins = {}
    if path.casefold().endswith(".py"):
        for item in unresolved:
            if "." not in item.name:
                origins.setdefault(item.name, set()).add(item.origin)

    for number, (item, candidates, reason) in enumerate(zip(found, proofs, reasons)):
        if (item.name, item.kind) in extra:
            continue
        # The best stage among all inventory candidates decides; an unproven best one hides the rest.
        first = [entry for entry in candidates if entry[0] == min(item.stages)]
        if len(first) != 1:
            omitted.append(Omission(item.name, item.kind, AMBIGUOUS if first else reason))
            continue
        (_, option, rows), = first
        label = f"{_module(option)}.{item.name}" if len(origins.get(item.name, ())) > 1 else item.name
        forwarded = reexports.get((number, option))
        additional = {option, forwarded[0]} if forwarded else {option}
        if len(selected.keys() | additional) > MAX_FILES:
            omitted.append(Omission(label, item.kind, LIMIT))
            continue
        add(option, rows, (label, item.kind))
        if forwarded:
            dest, target, definition = forwarded
            add(dest, definition, (target, item.kind))
            # A shared package or implementation joins the evidence into one budget decision.
            together = frozenset(additional).union(*(groups.get(p, ()) for p in additional))
            groups.update(dict.fromkeys(together, together))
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
        dependencies.append(Dependency(option, tuple(sorted(rows.items())), labels, groups.get(option, frozenset())))
    dependencies = tuple(dependencies)
    return dependencies, omitted


_FAMILIES = {".py": (".py",), ".rs": (".rs",), ".go": (".go",), ".java": (".java",),
             **dict.fromkeys(SCRIPT_SUFFIXES, SCRIPT_SUFFIXES)}
_CACHE: ContextVar[Callable[[], dict | None]] = ContextVar("cross_file_cache", default=lambda: None)


def has_candidates(path, entries):
    """Another inventory file of the same language must exist before any target analysis pays off."""
    family = _FAMILIES.get(PurePosixPath(path).suffix.casefold())
    return bool(family) and any(other != path and other.casefold().endswith(family) for other in entries)


@contextmanager
def question_cache():
    """Within one question, the same (source, name) is analyzed once."""
    cache: dict | None = {}
    token = _CACHE.set(lambda: cache)
    try:
        yield
    finally:
        cache = None  # Release the rows in copied contexts too.
        _CACHE.reset(token)


def _cache_key(kind, path, source, name):
    return kind, PurePosixPath(path).suffix.casefold(), sha256(source.encode("utf-8")).hexdigest(), name


def _cached(kind, path, source, name, compute):
    cache = _CACHE.get()()
    if cache is None:
        return compute()
    key = _cache_key(kind, path, source, name)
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


def _python_batch(chosen, deadline=None):
    """Types bring their header and only the used members; an unproven grouping falls back to the plain name."""
    rows = []
    for (_, source, name), grouped in zip(chosen, _type_members(chosen)):
        _in_time(deadline)
        reduced = _python_rows(source, *grouped) if grouped else {}
        _in_time(deadline)
        rows.append(reduced or _python_rows(source, name))
        _in_time(deadline)
    return rows


def _script_batch(chosen, root, deadline):
    batch = _language("typescript_context").dependency_batch
    limits = {} if deadline is None else {"deadline": deadline}
    grouped = _type_members(chosen)
    entries = [(path, source, *member) if member else (path, source, name)
               for (path, source, name), member in zip(chosen, grouped)]
    rows = [found for found, _ in batch(entries, repo=root, **limits)]
    retry = [number for number, found in enumerate(rows) if not found and grouped[number]]
    if retry:
        _in_time(deadline)
        for number, (found, _) in zip(retry, batch([chosen[number] for number in retry], repo=root, **limits)):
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


def dependency_batch(items, root, *, deadline=None):
    """Rows of each (path, source, name) dependency target, {} when unproven; one process per language."""
    results = [{} for _ in items]
    groups = {}
    for number, (path, _, _) in enumerate(items):
        _in_time(deadline)
        groups.setdefault(_LANGUAGES.get(PurePosixPath(path).suffix.casefold()), []).append(number)
    for language, numbers in groups.items():
        _in_time(deadline)
        chosen = [items[number] for number in numbers]
        if language == "python":
            rows = _python_batch(chosen, deadline)
        elif language == "script":
            rows = _script_batch(chosen, root, deadline)
        elif language == "java":
            rows = _java_batch(chosen, root)
        else:
            continue
        _in_time(deadline)
        for number, found in zip(numbers, rows):
            results[number] = dict(found or {})
    return results


def _unresolved(rows, unresolved):
    return tuple(Unresolved(*item) for item in unresolved) if rows else None


def prepare_targets(path, source, names, root, deadline, *, have_imports=False, index=None, imports=()):
    """Resolve a file in one process. Split a failed batch once before isolating individual names."""
    cache = _CACHE.get()()
    if cache is None or _LANGUAGES.get(PurePosixPath(path).suffix.casefold()) != "script":
        return
    keys = {name: _cache_key("target", path, source, name) for name in dict.fromkeys(names)}
    pending = [name for name, key in keys.items() if key not in cache]

    def resolve(group, limit, *, split=False, prefetch=()):
        try:
            options = {"prefetch": prefetch} if prefetch else {}
            found = _language("typescript_context").resolve_batch(
                [(path, source, name) for name in group], repo=root, deadline=limit, **options)
        except (OSError, ProviderError, ValueError, RecursionError):
            if len(group) == 1 and not prefetch:
                return
            # If we already have imports to verify, reserve half the remaining
            # time for reading and proving those definitions after a failure.
            if split and (imports or have_imports):
                now = time.monotonic()
                limit = min(limit, now + (limit - now) / 2)
            # Avoid one process per function when only the large request failed.
            size = (len(group) + 1) // 2 if split and len(group) >= 4 else 1
            for start in range(0, len(group), size):
                if time.monotonic() >= limit:
                    return
                resolve(group[start:start + size], limit)
            return
        for name, (rows, unresolved) in zip(group, found):
            cache[keys[name]] = _unresolved(rows, unresolved)

    if pending:
        resolve(pending, deadline, split=True, prefetch=_script_imports(index, path, imports, deadline))
        # An unbounded lookup for an abandoned name would spend the time we just reserved.
        for name in pending:
            cache.setdefault(keys[name], None)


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
    return _unresolved(rows, unresolved)


# Class 4: constants the cited file imports, even when the target itself does not use them.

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
_CONSTANT_DEFINITIONS.update(dict.fromkeys(SCRIPT_SUFFIXES, _CONSTANT_DEFINITIONS[".ts"]))


def _python_imported(source):
    try:
        tree = parse_module(_normalized(source))
    except _PARSE_ERRORS:
        return []
    return [(alias.name, "." * node.level + (node.module or "")) for node in tree.body
            if isinstance(node, ast.ImportFrom) for alias in node.names if alias.name != "*"]


def _script_imported(source):
    found = []
    for statement in statements(source, ("import ", "import\t", "import{", "const {", "let {", "var {"), ("'", '"', ";", ")")):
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
    elif suffix in SCRIPT_SUFFIXES:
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


# Class 6: who builds the values the target receives (parameter and receiver types).

PRODUCER = "produtor do valor"
MANY_PRODUCERS = "mais de 2 produtores"
MAX_PRODUCERS = 2
_MAX_PRODUCED_TYPES = 2
_MAX_SCANNED = 32  # snapshot.MAX_FILES: one capture reads them all; a partial read proves no producer
_MAX_STATEMENT = 6
_MAX_ARGUMENTS = 3
_ARGUMENT_WINDOW = 30
_TEST_PATH = re.compile(r"(?:^|/)(?:tests?|__tests__)/|(?:^|/)test_[^/]*\.py$|_test\.(?:py|go)$|"
                        r"\.(?:test|spec)\.[cm]?[jt]sx?$|Tests?\.java$")
_MODIFIERS = r"(?:(?:public|private|protected|static|final|abstract|synchronized|native|default|async|readonly|override)\s+)*"
_CONTROL = re.compile(r"^\s*(?:if|for|while|switch|catch|return|new|throw|else|do|try|case|await|yield)\b")
_FUNCTION_HEADERS = {
    ".py": re.compile(r"^\s*(?:async\s+)?def\s"),
    ".go": re.compile(r"^func\b"),
    ".rs": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:const|async|unsafe)\s+)*fn\s"),
    ".ts": re.compile(r"\bfunction\b|=>\s*\{\s*$|^\s*" + _MODIFIERS + r"[\w$]+\s*(?:<[^>]*>)?\([^;]*\)\s*(?::[^;=]*)?\{\s*$"),
    ".java": re.compile(r"^\s*(?:@\w+\s+)*" + _MODIFIERS + r"(?:<[^>]*>\s*)?(?:[\w.<>\[\], ?]+\s+)?\w+\s*\([^;]*$"),
}
_FUNCTION_HEADERS.update(dict.fromkeys(SCRIPT_SUFFIXES, _FUNCTION_HEADERS[".ts"]))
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
_NAME_PREFIX.update(dict.fromkeys(SCRIPT_SUFFIXES, _NAME_PREFIX[".ts"]))
_PRODUCER_PATTERNS = {
    ".py": r"(?<![\w.]){0}\s*\(",
    ".ts": r"\bnew\s+{0}\s*[(<]|:\s*{0}\s*=(?![=>])|\bas\s+{0}\b|\bsatisfies\s+{0}\b",
    ".java": r"\bnew\s+{0}\s*[(<{{]",
    ".go": r"(?<![\w\].*]){0}\s*\{{",
    ".rs": r"(?<![\w:]){0}\s*\{{",
}
_PRODUCER_PATTERNS.update(dict.fromkeys(SCRIPT_SUFFIXES, _PRODUCER_PATTERNS[".ts"]))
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
    found, _ = resolve(path, [item for item in unresolved if "." not in item.name], _resolution_paths(index, path),
                       index.scope)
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
