"""Build an offline, bounded directory map and static Python import graph."""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
import keyword
import sys
import time
from pathlib import Path

from .dependencies import adjacency, shortest_cycle, topology
from .slicing import parse_source
from .policy import policy_for
from . import snapshot


_SECONDS = 10.0
_MOST_BYTES = 64 * 1024 * 1024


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


def _directories(paths: list[str]) -> list[dict]:
    groups = {}
    for path in paths:
        parents = path.split("/")[:-1]
        for depth in range(len(parents) + 1):
            directory = "/".join(parents[:depth]) if depth else "."
            counts = groups.setdefault(directory, {
                "path": directory, "direct_files": 0, "subtree_files": 0,
                "direct_python": 0, "subtree_python": 0,
            })
            counts["subtree_files"] += 1
            counts["subtree_python"] += int(_python(path))
            if depth == len(parents):
                counts["direct_files"] += 1
                counts["direct_python"] += int(_python(path))
    return [groups[path] for path in sorted(groups)]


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


def _imports(path: str, module: str | None, tree: ast.AST,
             targets: dict[str, set[str]]) -> tuple[set[tuple[str, str]], int, int]:
    edges = set()
    unresolved = 0
    ambiguous = 0

    for node in ast.walk(tree):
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
                found, missing, collisions = _imports(path, name, tree, targets)
                edges.update(found)
                if deferred:
                    loading.update(_imports(path, name, _loading(tree), targets)[0])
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


def _loading(tree: ast.AST) -> ast.Module:
    """Only the imports that run while the module loads: outside functions and `if TYPE_CHECKING`."""
    found, pending = [], [tree]
    while pending:
        for node in ast.iter_child_nodes(pending.pop()):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                found.append(node)
            elif isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test):
                pending.append(ast.Module(node.orelse, []))
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.expr)):
                pending.append(node)
    return ast.Module(found, [])


def _read_python(index, entries, skipped) -> dict[str, str]:
    """The text of the Python files of the scope, as many as the time allows."""
    files, used, python = {}, 0, {path: entry for path, entry in entries.items() if _python(path)}
    try:
        for path, contents in snapshot.scan(index, python, time.monotonic() + _SECONDS) if python else ():
            text, reason = snapshot.text_of(contents)
            if text is None:
                skipped[reason] += 1
                continue
            files[path], used = text, used + len(contents)
            if used > _MOST_BYTES:
                skipped["total_size"] += len(python) - len(files)
                break
    except (ValueError, OSError):
        skipped["time_limit"] += len(python) - len(files)
    return files


def module_graph(repo: Path, scope: str, data_dir: Path) -> dict:
    """Map the authorized inventory and parse its Python files without importing them."""
    from .name_definitions import readable
    root = snapshot.repository_root(repo)
    policy = policy_for(data_dir, root)
    normalized_scope = snapshot._scope(scope)
    if not policy.includes(normalized_scope):
        raise ValueError("O escopo solicitado está fora da política deste repositório.")
    index = snapshot.inventory(repo, normalized_scope, permits=policy.includes)
    if index.repo != root:
        raise ValueError("A raiz Git mudou durante a seleção. Repita a operação.")
    entries, skipped = readable(index), Counter(index.skipped)
    paths = sorted(entries)
    skipped["file_size"] -= len(entries) - len(index.entries)  # read here, although too large for a prompt
    files = _read_python(index, entries, skipped)
    graph = analyze_imports(paths, files, index.scope, deferred=True)
    names = [m["path"] for m in graph["modules"]]
    graph["topology"] = topology(adjacency(names, graph["edges"]))
    loading = adjacency(names, [edge for edge in graph["edges"] if not edge.get("deferred")])
    cycles = [group for group in topology(loading)["cycles"]]
    closed = {name for group in cycles for name in group}
    graph["import_cycles"] = {
        "loading": [{"path": shortest_cycle(loading, group), "files": len(group)} for group in cycles],
        "deferred": sum(not closed.intersection(group) for group in graph["topology"]["cycles"]),
    }
    graph["coverage"]["skipped"] = {reason: number for reason, number in sorted(skipped.items()) if number > 0}
    return {
        **graph, "mode": "offline_architecture", "repository": str(index.repo),
        "commit": index.commit, "scope": index.scope, "directories": _directories(paths),
        "limitations": [
            "O inventário inclui somente fontes elegíveis; filtros e omissões constam em skipped.",
            "Somente arquivos Python são analisados; outras linguagens aparecem apenas no inventário.",
            "O grafo é parcial e estático: imports dinâmicos, dependências externas e execução não são verificados.",
            "Nomes usam a raiz, o escopo e a convenção src; colisões são ambíguas e a resolução real pode diferir.",
            "Imports dentro de condições ou funções não indicam que o código será executado.",
        ],
    }
