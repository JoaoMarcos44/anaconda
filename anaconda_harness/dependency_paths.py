"""Resolve language-specific import paths against a single authorized inventory."""
from __future__ import annotations

import ast
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import PurePosixPath

from . import lazy_re as re
from .architecture import _aliases, _lookup_module, _module, _relative_base
from .languages import SCRIPT_SUFFIXES
from .python_calls import _imported_module
from .source_layout import statements, ts_import

_FIRST_KINDS = {"tipo", "constante"}

OUTSIDE = "fora do inventário ou do escopo"
NOT_IMPORTED = "sem import explícito"
AMBIGUOUS = "ambíguo"
EXTERNAL = "pacote externo ou fora da v1"
UNSUPPORTED = "linguagem sem resolvedor"

_CACHE: ContextVar[Callable[[], dict | None]] = ContextVar("cross_file_cache", default=lambda: None)


@contextmanager
def question_cache():
    """Share dependency rows and module indexes only while answering one question."""
    cache: dict | None = {}
    token = _CACHE.set(lambda: cache)
    try:
        yield
    finally:
        cache = None  # Release the rows and indexes in copied contexts too.
        _CACHE.reset(token)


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
class _Cited:
    path: str
    entries: frozenset[str]
    scope: str

    @property
    def directory(self) -> str:
        return PurePosixPath(self.path).parent.as_posix()

    @cached_property
    def python_modules(self):
        """Only the effective import root and authorized paths determine the aliases."""
        scope = (self.scope.rpartition("/")[0] or ".") if self.scope in self.entries else self.scope
        cache = _CACHE.get()()
        key = ("python_modules", scope, self.entries)
        if cache is not None and key in cache:
            return cache[key]
        modules = {}
        for path in self.entries:
            if path.casefold().endswith(".py"):
                for alias in _aliases(_module(path), scope):
                    modules.setdefault(alias, set()).add(path)
        if cache is not None:
            cache[key] = modules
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
