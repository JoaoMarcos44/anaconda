"""Resolve names a cited target uses without defining them to other files of the same commit.

Only exact keys of the authorized inventory are candidates and contents come only from
`read_inventory`. A name with no single proven definition is omitted with a reason.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from importlib import import_module
from pathlib import PurePosixPath
import re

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
    options = tuple((path, ".".join(parts[split:]))
                    for split in range(len(parts) - 1, minimum - 1, -1)
                    for path in modules.get(".".join(parts[:split]), ()) if path != cited.path)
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
        first = [entry for entry in candidates if entry[0] == min(stage for stage, _, _ in candidates)]
        if len(first) != 1:
            omitted.append(Omission(item.name, item.kind, AMBIGUOUS if first else reason))
            continue
        (_, option, rows), = first
        if option not in selected and len(selected) >= MAX_FILES:
            omitted.append(Omission(item.name, item.kind, LIMIT))
            continue
        selected[option] = {**selected.get(option, {}), **rows}
        names[option] = [*names.get(option, ()), (item.name, item.kind)]
    dependencies = tuple(Dependency(option, tuple(sorted(selected[option].items())), tuple(names[option]))
                         for option in selected)
    return dependencies, omitted


def _language(module):
    """Language modules load on demand, so one parser failing to import does not block the others."""
    return import_module(f".{module}", __package__)


def _python_rows(source, name):
    try:
        return _language("slicing").dependency_rows(source, name)
    except _PARSE_ERRORS:
        return {}


def dependency_batch(items, root):
    """Rows of each (path, source, name) dependency target, {} when unproven; one process per language."""
    results = [{} for _ in items]
    groups = {}
    for number, (path, _, _) in enumerate(items):
        groups.setdefault(_LANGUAGES.get(PurePosixPath(path).suffix.casefold()), []).append(number)
    for language, numbers in groups.items():
        chosen = [items[number] for number in numbers]
        if language == "python":
            rows = [_python_rows(source, name) for _, source, name in chosen]
        elif language == "script":
            rows = [found for found, _ in _language("typescript_context").dependency_batch(chosen, repo=root)]
        elif language == "java":
            closures = _language("java_context").find_closures([(source, name) for _, source, name in chosen], repo=root)
            rows = [closure.rows for closure in closures]
        else:
            continue
        for number, found in zip(numbers, rows):
            results[number] = dict(found or {})
    return results


def unresolved_names(path, source, name, root):
    """Names the proven target uses without defining; None when the target is unproven or unsupported."""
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
