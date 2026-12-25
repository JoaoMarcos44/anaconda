"""Resolve the static imports of Python files. `project_graph.py` joins them to the other languages."""
from __future__ import annotations

import ast
from collections import defaultdict
import keyword
import sys

from .slicing import parse_source


def _python(path: str) -> bool:
    return path.casefold().endswith(".py")


def _module(path: str) -> str | None:
    parts = path.split("/")
    parts[-1] = parts[-1][:-3]
    if parts[-1] == "__init__":
        parts.pop()
    if not parts or any(not part.isidentifier() or keyword.iskeyword(part) for part in parts):
        return None
    return ".".join(parts)


def _aliases(module: str | None, scope_directory: str, packages: set[str] = frozenset()) -> set[str]:
    """The names that import a module, with a source root left out.

    A directory of `packages` is not a source root, so inside it `import typing` is the one of the standard library.
    """
    if module is None:
        return set()
    aliases = {module}
    for prefix in (scope_directory, "src"):
        dotted_prefix = prefix.replace("/", ".") + "."
        if prefix != "." and module.startswith(dotted_prefix):
            short = module[len(dotted_prefix):]
            if prefix not in packages or short.partition(".")[0] not in sys.stdlib_module_names:
                aliases.add(short)
    return aliases


def _relative_base(path: str, module: str | None, node: ast.ImportFrom) -> str | None:
    if not node.level:
        return node.module
    if module is None:
        return None
    package = module.split(".")
    if path.rsplit("/", 1)[-1].casefold() != "__init__.py":
        package.pop()
    if node.level > len(package):
        return None
    package = package[:len(package) - node.level + 1]
    if node.module:
        package.extend(node.module.split("."))
    return ".".join(package)


def _lookup_module(targets: dict[str, set[str]], name: str, *, relative: bool = False) -> tuple[str | None, bool]:
    """Return the unique module path and whether multiple candidates remain."""
    matches = targets.get(name, set())
    if relative:
        # _relative_base already includes the physical package path. A shortened
        # alias from another source root cannot satisfy a relative import.
        matches = {candidate for candidate in matches if _module(candidate) == name}
    return (next(iter(matches)), False) if len(matches) == 1 else (None, len(matches) > 1)


_BLOCKS = ("body", "orelse", "finalbody", "handlers", "cases")
_SIMPLE = (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Return, ast.Raise, ast.Assert, ast.Pass, ast.Delete, ast.Global, ast.Nonlocal, ast.Break, ast.Continue)


def import_statements(tree: ast.AST, *, loading: bool = False) -> list[ast.Import | ast.ImportFrom]:
    """The imports of a module. Only statements hold them, and visiting each expression takes ten times as long.

    With `loading`, only the ones that run while the module loads: outside functions and `if TYPE_CHECKING`.
    """
    if isinstance(tree, (ast.Import, ast.ImportFrom)):
        return [tree]
    found, pending = [], [tree]
    while pending:
        node = pending.pop()
        blocks = ("orelse",) if loading and isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test) else _BLOCKS
        for name in blocks:
            for child in getattr(node, name, ()):
                if isinstance(child, (ast.Import, ast.ImportFrom)):
                    found.append(child)
                elif not isinstance(child, _SIMPLE) and not (loading and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))):
                    pending.append(child)
    return found


def _imports(path: str, module: str | None, tree: ast.AST | list,
             targets: dict[str, set[str]]) -> tuple[set[tuple[str, str]], int, int]:
    edges = set()
    unresolved = 0
    ambiguous = 0

    for node in tree if isinstance(tree, list) else import_statements(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target, is_ambiguous = _lookup_module(targets, alias.name)
                if target is not None:
                    edges.add((path, target))
                elif is_ambiguous:
                    ambiguous += 1
                else:
                    unresolved += 1
        elif isinstance(node, ast.ImportFrom):
            base = _relative_base(path, module, node)
            if not base:
                unresolved += 1
                continue
            target, is_ambiguous = _lookup_module(targets, base, relative=bool(node.level))
            if is_ambiguous:
                ambiguous += 1
                continue
            matched = target is not None
            own = target == path  # `from . import json` in `__init__.py` loads another file, not the package again
            if target is not None and not own:
                edges.add((path, target))
            for alias in node.names:
                if alias.name == "*":
                    continue
                child, is_ambiguous = _lookup_module(targets, base + "." + alias.name, relative=bool(node.level))
                if own and child is None and not is_ambiguous:
                    edges.add((path, path))
                if child is not None:
                    edges.add((path, child))
                    matched = True
                elif is_ambiguous:
                    ambiguous += 1
                    matched = True
            if not matched:
                unresolved += 1
    return edges, unresolved, ambiguous


def analyze_imports(paths: list[str], files: dict[str, str], scope: str, *, trees=None, deferred=False) -> dict:
    """Resolve static imports against known paths using only the texts supplied.

    With `deferred`, an edge that no import of the module level makes is marked, because it does not run while loading.
    """
    python_paths = [path for path in paths if _python(path)]
    scope_directory = scope
    if scope in paths:
        scope_directory = scope.rpartition("/")[0] or "."
    targets: dict[str, set[str]] = defaultdict(set)
    packages = {path.rpartition("/")[0] for path in python_paths if path.endswith("/__init__.py")}
    for path in python_paths:
        for alias in _aliases(_module(path), scope_directory, packages):
            targets[alias].add(path)

    modules = []
    edges, loading = set(), set()
    syntax_errors = 0
    analyzed = 0
    unresolved = 0
    ambiguous = 0
    for path in python_paths:
        name = _module(path)
        state = "not_read"
        if path in files:
            try:
                tree = parse_source(files[path]) if trees is None else trees[path]
                if tree is None:
                    raise ValueError("syntax error")
            except (SyntaxError, ValueError, RecursionError):
                state = "syntax_error"
                syntax_errors += 1
            else:
                state = "parsed"
                analyzed += 1
                nodes = import_statements(tree) if "import" in files[path] else []
                found, missing, collisions = _imports(path, name, nodes, targets)
                edges.update(found)
                if deferred and nodes:
                    first = import_statements(tree, loading=True)
                    loading.update(found if len(first) == len(nodes) else _imports(path, name, first, targets)[0])
                unresolved += missing
                ambiguous += collisions
        modules.append({"path": path, "module": name, "status": state})

    return {
        "modules": modules,
        "edges": [{"source": source, "target": target, **({"deferred": True} if deferred and (source, target) not in loading else {})}
                  for source, target in sorted(edges)],
        "coverage": {
            "eligible_files": len(paths), "eligible_python": len(python_paths),
            "analyzed_python": analyzed, "syntax_errors": syntax_errors,
            "not_read_python": len(python_paths) - analyzed - syntax_errors,
            "non_python": len(paths) - len(python_paths),
            "unresolved_imports": unresolved, "ambiguous_imports": ambiguous,
        },
    }
