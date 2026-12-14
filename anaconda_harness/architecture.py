"""Build an offline, bounded directory map and static Python import graph."""
from __future__ import annotations

import ast
from collections import defaultdict
import keyword
from pathlib import Path

from .dependencies import adjacency, topology
from .slicing import parse_source
from .policy import policy_for
from . import snapshot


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


def _aliases(module: str | None, scope_directory: str) -> set[str]:
    if module is None:
        return set()
    aliases = {module}
    for prefix in (scope_directory, "src"):
        dotted_prefix = prefix.replace("/", ".") + "."
        if prefix != "." and module.startswith(dotted_prefix):
            aliases.add(module[len(dotted_prefix):])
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
            if target is not None:
                edges.add((path, target))
            for alias in node.names:
                if alias.name == "*":
                    continue
                child, is_ambiguous = _lookup_module(targets, base + "." + alias.name, relative=bool(node.level))
                if child is not None:
                    edges.add((path, child))
                    matched = True
                elif is_ambiguous:
                    ambiguous += 1
                    matched = True
            if not matched:
                unresolved += 1
    return edges, unresolved, ambiguous


def analyze_imports(paths: list[str], files: dict[str, str], scope: str, *, trees=None) -> dict:
    """Resolve static imports against known paths using only the texts supplied."""
    python_paths = [path for path in paths if _python(path)]
    scope_directory = scope
    if scope in paths:
        scope_directory = scope.rpartition("/")[0] or "."
    targets: dict[str, set[str]] = defaultdict(set)
    for path in python_paths:
        for alias in _aliases(_module(path), scope_directory):
            targets[alias].add(path)

    modules = []
    edges = set()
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
                unresolved += missing
                ambiguous += collisions
        modules.append({"path": path, "module": name, "status": state})

    return {
        "modules": modules,
        "edges": [{"source": source, "target": target} for source, target in sorted(edges)],
        "coverage": {
            "eligible_files": len(paths), "eligible_python": len(python_paths),
            "analyzed_python": analyzed, "syntax_errors": syntax_errors,
            "not_read_python": len(python_paths) - analyzed - syntax_errors,
            "non_python": len(paths) - len(python_paths),
            "unresolved_imports": unresolved, "ambiguous_imports": ambiguous,
        },
    }


def module_graph(repo: Path, scope: str, data_dir: Path) -> dict:
    """Map the authorized inventory and parse a bounded batch without importing it."""
    root = snapshot.repository_root(repo)
    policy = policy_for(data_dir, root)
    normalized_scope = snapshot._scope(scope)
    if not policy.includes(normalized_scope):
        raise ValueError("O escopo solicitado está fora da política deste repositório.")
    index = snapshot.inventory(repo, normalized_scope, permits=policy.includes)
    if index.repo != root:
        raise ValueError("A raiz Git mudou durante a seleção. Repita a operação.")
    paths = sorted(index.entries)
    batch = snapshot.read_inventory(index, [path for path in paths if _python(path)])
    graph = analyze_imports(paths, batch.files, index.scope)
    graph["topology"] = topology(adjacency((m["path"] for m in graph["modules"]), graph["edges"]))
    graph["coverage"]["skipped"] = dict(sorted(batch.skipped.items()))
    return {
        **graph, "mode": "offline_architecture", "repository": str(index.repo),
        "commit": index.commit, "scope": index.scope, "directories": _directories(paths),
        "limitations": [
            "O inventário inclui somente fontes elegíveis; filtros e omissões constam em skipped.",
            "Somente um lote Python é lido e analisado; outras linguagens aparecem apenas no inventário.",
            "O grafo é parcial e estático: imports dinâmicos, dependências externas e execução não são verificados.",
            "Nomes usam a raiz, o escopo e a convenção src; colisões são ambíguas e a resolução real pode diferir.",
            "Imports dentro de condições ou funções não indicam que o código será executado.",
        ],
    }
