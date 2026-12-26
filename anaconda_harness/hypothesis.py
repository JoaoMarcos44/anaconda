"""Select bounded committed context for explicit audit targets and configurations."""
from __future__ import annotations

import ast
from collections import Counter, defaultdict, deque
from collections.abc import Callable
import hashlib
from pathlib import Path
import unicodedata

from . import snapshot
from .architecture import _aliases, _imports, _module
from .path_spelling import directory_scope, within_directory
from .planning import inventory_order
from .policy import policy_for
from .privacy import display_path, privacy_flags
from .slicing import parse_source


MAX_CONFIGS = 8
MAX_TARGETS = 32
MAX_AST_NODES = 20_000
MAX_EDGES = 2_048
MAX_OMISSIONS = 512


def _safe_path(path: str) -> bool:
    return display_path(path) == path and not any(
        unicodedata.category(char) in {"Cc", "Cf"} for char in path
    )


def _paths(paths: list[str], limit: int) -> list[str]:
    if not isinstance(paths, list) or len(paths) > limit:
        raise ValueError("Lista de caminhos inválida ou longa demais.")
    result = []
    for path in paths:
        if not isinstance(path, str):
            raise ValueError("Caminho inválido.")
        path = snapshot._scope(path)
        if path == "." or not _safe_path(path):
            raise ValueError("Caminho indisponível ou sensível.")
        result.append(path)
    if len(result) != len(set(result)):
        raise ValueError("Caminhos duplicados não são permitidos.")
    return sorted(result)


def composite_inventory(repo: Path, index: snapshot.Inventory, configs: list[str], data_dir: Path,
                        *, missing_ok: bool = False) -> tuple[snapshot.Inventory, dict]:
    """Combine exact, policy-approved configs with one pinned source inventory.

    A config must be beneath the original repository location and from the same
    Git root and commit. With ``missing_ok``, absent/ineligible configs are
    reported for historical comparisons; denied paths still fail closed.
    """
    if type(missing_ok) is not bool:
        raise ValueError("A opção missing_ok deve ser booleana.")
    configs = _paths(configs, MAX_CONFIGS)
    try:
        location = Path(repo).resolve(strict=True)
    except (OSError, TypeError, RuntimeError):
        raise ValueError("Repositório inválido.") from None
    root = snapshot.repository_root(location)
    directory = directory_scope(root, location)
    if root != index.repo or not within_directory(index.scope, directory) or not _safe_path(index.scope):
        raise ValueError("O inventário está fora do repositório solicitado.")
    policy = policy_for(data_dir, root)
    if not policy.includes(index.scope):
        raise ValueError("O escopo está fora da política deste repositório.")

    skipped = Counter(index.skipped)
    entries = {}
    for path, entry in index.entries.items():
        # A composite inventory may already include configs beside its source scope.
        if not within_directory(path, directory):
            raise ValueError("O inventário está fora do diretório autorizado do repositório.")
        if len(path.encode("utf-8")) > 4096:
            skipped["path_length"] += 1
        elif not _safe_path(path):
            skipped["privacy_path"] += 1
        elif not policy.includes(path):
            skipped["policy"] += 1
        else:
            entries[path] = entry
    omissions = []
    for path in configs:
        if not policy.includes(path):
            raise ValueError("A configuração está fora da política deste repositório.")
        if not within_directory(path, directory):
            raise ValueError("A configuração está fora do diretório autorizado do repositório.")
        if Path(path).suffix.casefold() not in snapshot.CONFIG_EXTENSIONS:
            raise ValueError("Informe configurações literais JSON, TOML ou YAML.")
        extra = snapshot.inventory(location, path, missing_ok=True, include_config=True,
                                   permits=lambda candidate: candidate == path and policy.includes(candidate))
        if (extra.repo, extra.commit) != (index.repo, index.commit):
            raise ValueError("O commit mudou durante a seleção de configurações.")
        skipped.update(extra.skipped)
        if path not in extra.entries:
            if not missing_ok:
                raise ValueError("Configuração indisponível no commit permitido.")
            omissions.append({"kind": "config", "path": path, "reason": "unavailable"})
        elif path in entries and entries[path] != extra.entries[path]:
            raise ValueError("O objeto da configuração diverge do inventário.")
        else:
            entries[path] = extra.entries[path]
    return (snapshot.Inventory(index.repo, index.commit, index.scope, entries, dict(skipped)),
            {"configs": configs, "omissions": omissions})


def selection_context(repo: Path, index: snapshot.Inventory, targets: list[str], configs: list[str],
                      data_dir: Path, budget: int, render: Callable[[dict[str, str]], str]) -> tuple[dict[str, str], dict]:
    """Select whole target files, reachable local imports and literal configs.

    ``render`` must match submission and be deterministic. The limit counts
    UTF-8 bytes of the complete rendered prompt, not model tokens. Sources are
    never imported or executed. An empty target list chooses one source from the
    authorized scope using the existing inventory priority.
    """
    if type(budget) is not int or budget < 0 or not callable(render):
        raise ValueError("Orçamento ou renderizador inválido.")
    targets = _paths(targets, MAX_TARGETS)
    combined, extra = composite_inventory(repo, index, configs, data_dir, missing_ok=True)
    configs = extra["configs"]
    policy = policy_for(data_dir, combined.repo)
    if not policy.includes(combined.scope) or any(not policy.includes(path) for path in configs):
        raise ValueError("O escopo ou a configuração está fora da política deste repositório.")
    for path in targets:
        if not policy.includes(path):
            raise ValueError("O alvo está fora da política deste repositório.")
        if path not in index.entries or path not in combined.entries:
            raise ValueError("Alvo indisponível no escopo autorizado.")
    allowed = {path: entry for path, entry in combined.entries.items() if policy.includes(path)}
    newly_denied = len(combined.entries) - len(allowed)
    if newly_denied:
        filtered_skips = Counter(combined.skipped)
        filtered_skips["policy"] += newly_denied
        combined = snapshot.Inventory(combined.repo, combined.commit, combined.scope, allowed, dict(filtered_skips))
    instructions_bytes = len(render({}).encode("utf-8"))
    if instructions_bytes > budget:
        raise ValueError("O orçamento é insuficiente para as instruções.")

    skipped = Counter(combined.skipped)
    omissions = list(extra["omissions"])
    omitted_details = 0
    attempted = set()
    read_cache = {}
    read_count = 0
    read_bytes = 0
    selected = {}
    origins = []
    dependencies = []

    def omit(item):
        nonlocal omitted_details
        if len(omissions) < MAX_OMISSIONS:
            omissions.append(item)
        else:
            omitted_details += 1

    def read(path):
        nonlocal read_count, read_bytes
        if path in read_cache:
            return read_cache[path]
        attempted.add(path)
        size = combined.entries[path].size
        if len(attempted) > snapshot.MAX_FILES:
            skipped["file_limit"] += 1
            read_cache[path] = (None, "file_limit")
            return read_cache[path]
        if read_bytes + size > snapshot.MAX_TOTAL_BYTES:
            skipped["total_size"] += 1
            read_cache[path] = (None, "total_size")
            return read_cache[path]
        read_bytes += size
        batch = snapshot.read_inventory(combined, [path])
        skipped.update(Counter(batch.skipped) - Counter(combined.skipped))
        if path not in batch.files:
            read_cache[path] = (None, "unreadable")
            return read_cache[path]
        read_count += 1
        text = batch.files[path]
        if privacy_flags({path: text}):
            skipped["privacy"] += 1
            read_cache[path] = (None, "privacy")
        else:
            read_cache[path] = (text, None)
        return read_cache[path]

    def fits(path, text):
        candidate = {**selected, path: text}
        return len(render(candidate.copy()).encode("utf-8")) <= budget

    implicit_target = not targets
    if implicit_target:
        candidates = {path: entry for path, entry in combined.entries.items()
                      if path not in configs and path in index.entries}
        for path in inventory_order(candidates, {}):
            text, problem = read(path)
            if problem:
                omit({"kind": "target_candidate", "path": path, "reason": problem})
            elif fits(path, text):
                selected[path] = text
                targets = [path]
                break
            else:
                skipped["prompt_budget"] += 1
                omit({"kind": "target_candidate", "path": path, "reason": "budget"})
        if not targets:
            raise ValueError("Nenhuma fonte alvo cabe no orçamento permitido.")
    else:
        for path in targets:
            text, problem = read(path)
            if problem:
                raise ValueError("Um alvo não está disponível após os limites ou a privacidade.")
            selected[path] = text
        if len(render(selected.copy()).encode("utf-8")) > budget:
            raise ValueError("Os alvos não cabem no orçamento do prompt.")
    origins.extend({"kind": "target", "path": path} for path in targets)

    scope_directory = (index.scope.rpartition("/")[0] or ".") if index.scope in index.entries else index.scope
    modules = defaultdict(set)
    for path in combined.entries:
        if path.casefold().endswith(".py"):
            for alias in _aliases(_module(path), scope_directory):
                modules[alias].add(path)

    queue = deque()
    states = {path: "selected" for path in targets}
    edge_keys = set()
    nodes_used = 0
    syntax_errors = 0
    ast_limited = 0
    unresolved = 0
    ambiguous = 0
    graph_limited = False

    def scan(path):
        nonlocal nodes_used, syntax_errors, ast_limited, unresolved, ambiguous, graph_limited
        if not path.casefold().endswith(".py"):
            return
        if nodes_used >= MAX_AST_NODES:
            ast_limited += 1
            omit({"kind": "analysis", "path": path, "reason": "ast_limit"})
            return
        try:
            tree = parse_source(selected[path])
        except (SyntaxError, ValueError, RecursionError):
            syntax_errors += 1
            omit({"kind": "analysis", "path": path, "reason": "syntax_error"})
            return
        walked = []
        for node in ast.walk(tree):
            if nodes_used >= MAX_AST_NODES:
                ast_limited += 1
                omit({"kind": "analysis", "path": path, "reason": "ast_limit"})
                break
            nodes_used += 1
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                walked.append(node)
        imports = []
        reached_limit = False
        for node in sorted(walked, key=lambda item: (item.lineno, item.col_offset)):
            edges, missing, collisions = _imports(path, _module(path), node, modules)
            unresolved += missing
            ambiguous += collisions
            if missing:
                omit({"kind": "import", "source": path, "line": node.lineno,
                      "reason": "unresolved_or_outside_scope", "count": missing})
            if collisions:
                omit({"kind": "import", "source": path, "line": node.lineno,
                      "reason": "ambiguous", "count": collisions})
            for _, dest in sorted(edges):
                key = (path, node.lineno, dest)
                if key in edge_keys:
                    continue
                if len(edge_keys) >= MAX_EDGES:
                    graph_limited = True
                    omit({"kind": "dependency", "path": dest, "source": path,
                          "line": node.lineno, "reason": "edge_limit"})
                    reached_limit = True
                    break
                edge_keys.add(key)
                dependencies.append({"source": path, "target": dest, "line": node.lineno,
                                     "kind": "static_import"})
                imports.append((dest, node.lineno))
            if reached_limit:
                break
        # Apply the existing inventory priority to equally reachable files.
        ordered = inventory_order({dest: combined.entries[dest] for dest, _ in imports}, {})
        for dest in ordered:
            line = min(line for target, line in imports if target == dest)
            queue.append((dest, path, line))

    for path in targets:
        scan(path)
    while queue:
        path, source, line = queue.popleft()
        if path in states:
            continue
        text, problem = read(path)
        if problem:
            states[path] = problem
            omit({"kind": "dependency", "path": path, "source": source, "line": line, "reason": problem})
        elif not fits(path, text):
            states[path] = "budget"
            skipped["prompt_budget"] += 1
            omit({"kind": "dependency", "path": path, "source": source, "line": line, "reason": "budget"})
        else:
            states[path] = "selected"
            selected[path] = text
            origins.append({"kind": "dependency", "path": path, "source": source, "line": line})
            scan(path)

    for path in configs:
        if path not in combined.entries:
            continue
        if path in selected:
            origins.append({"kind": "config", "path": path})
            continue
        text, problem = read(path)
        if problem:
            omit({"kind": "config", "path": path, "reason": problem})
        elif not fits(path, text):
            skipped["prompt_budget"] += 1
            omit({"kind": "config", "path": path, "reason": "budget"})
        else:
            selected[path] = text
            origins.append({"kind": "config", "path": path})

    return selected, {
        "commit": combined.commit, "scope": combined.scope,
        "targets": targets, "configs": configs, "implicit_target": implicit_target,
        "selected": list(selected), "origins": origins, "dependencies": dependencies,
        "omissions": omissions, "omitted_details": omitted_details,
        "eligible_count": len(combined.entries), "read_count": read_count,
        "attempted_count": len(attempted), "unexamined_count": len(combined.entries) - read_count,
        "skipped": dict(sorted(skipped.items())),
        "git_blobs": {path: combined.entries[path].oid for path in selected},
        "digests": {path: hashlib.sha256(text.encode("utf-8")).hexdigest() for path, text in selected.items()},
        "budget_tokens": budget, "instructions_reserve_bytes": instructions_bytes,
        "prompt_reserve_bytes": len(render(selected.copy()).encode("utf-8")),
        "analysis": {"ast_nodes": nodes_used, "syntax_errors": syntax_errors,
                     "ast_limited_files": ast_limited, "unresolved_imports": unresolved,
                     "ambiguous_imports": ambiguous, "graph_limit_reached": graph_limited},
        "limits": {"targets": MAX_TARGETS, "configs": MAX_CONFIGS, "files": snapshot.MAX_FILES,
                   "file_bytes": snapshot.MAX_FILE_BYTES, "total_bytes": snapshot.MAX_TOTAL_BYTES,
                   "ast_nodes": MAX_AST_NODES, "edges": MAX_EDGES, "omissions": MAX_OMISSIONS},
        "limitations": [
            "Imports estáticos são aproximações; condicionais e imports dentro de funções podem não ser executados.",
            "Imports externos, dinâmicos ou fora do escopo não são resolvidos nem identificados entre si.",
            "A seleção inclui arquivos inteiros; inferência de comportamento e ausência de dados sensíveis não são garantidas.",
        ],
    }
