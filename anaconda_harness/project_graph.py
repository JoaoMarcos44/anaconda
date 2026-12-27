"""Build an offline, bounded directory map and the static import graph of the project."""
from __future__ import annotations

import time
from collections import Counter
from pathlib import Path, PurePosixPath

from . import import_links, snapshot
from .architecture import _python, analyze_imports
from .dependencies import adjacency, shortest_cycle, topology
from .languages import language_for
from .name_definitions import readable
from .policy import policy_for

_SECONDS = 10.0
_MOST_BYTES = 64 * 1024 * 1024
_MOST_OTHER_BYTES = 48 * 1024 * 1024  # the other languages, about 8 seconds of work
NO_LINKS = {"edges": [], "files": {}, "not_read": 0, "missing": [], "cycles": {"loading": [], "deferred": 0},
            "groups": {}, "dependency_order": []}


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


def _read(index, entries, skipped, most) -> dict[str, str]:
    """The texts of these files, as many as the time and the size allow."""
    files, used, seen = {}, 0, 0
    try:
        for path, contents in snapshot.scan(index, entries, time.monotonic() + _SECONDS) if entries else ():
            seen += 1
            text, reason = snapshot.text_of(contents)
            if text is None:
                skipped[reason] += 1
                continue
            files[path], used = text, used + len(contents)
            if used > most:
                skipped["total_size"] += len(entries) - seen
                break
    except (ValueError, OSError):
        skipped["time_limit"] += len(entries) - seen
    return files


def _cycles(names, edges) -> dict:
    """The cycles of the imports that run while loading, and how many exist only through deferred ones."""
    everything = topology(adjacency(names, edges))
    loading = adjacency(names, [edge for edge in edges if not edge.get("deferred")])
    cycles = topology(loading)["cycles"]
    closed = {name for group in cycles for name in group}
    return {"loading": [{"path": shortest_cycle(loading, group), "files": len(group)} for group in cycles],
            "deferred": sum(not closed.intersection(group) for group in everything["cycles"])}


def _other_languages(index, entries, skipped, permits, *, on_script=None) -> dict:
    """The links among the files of the other languages. See `import_links` for what each one can show."""
    chosen = {path: entry for path, entry in entries.items() if PurePosixPath(path).suffix.casefold() in import_links.SUFFIXES}
    files = _read(index, chosen, skipped, _MOST_OTHER_BYTES)
    if not files:
        return {**NO_LINKS, "not_read": len(chosen)}
    paths, manifests = snapshot.project_files(index, import_links.MANIFESTS, permits)
    links = import_links.link(files, import_links.module_names(manifests), paths, on_script=on_script)
    edges = [{"source": source, "target": target, **({"deferred": True} if deferred else {})}
             for (source, target), deferred in sorted(links.edges.items())]
    ordered = [edge for edge in edges if PurePosixPath(edge["source"]).suffix.casefold() in import_links.ORDERED]
    named = [edge for edge in edges if PurePosixPath(edge["source"]).suffix.casefold() not in import_links.ORDERED]
    groups = topology(adjacency({edge[side] for edge in named for side in ("source", "target")}, named))["cycles"]
    return {
        "edges": edges, "files": dict(sorted(Counter(language_for(path.rpartition("/")[2]) for path in files).items())),
        "not_read": len(chosen) - len(files),
        "missing": [{"source": source, "import": name} for source, name in sorted(set(links.missing))],
        "cycles": _cycles({edge[side] for edge in ordered for side in ("source", "target")}, ordered),
        "groups": {"count": len(groups), "files": sum(map(len, groups)), "largest": max(map(len, groups))} if groups else {},
        # An import of Go names a folder, which has no place among the files.
        "dependency_order": topology(adjacency([path for path in files if not path.endswith(".go")], edges))["dependency_order"],
    }


def cycles(index, permits, *, on_script=None) -> tuple[list[dict], int, dict, int]:
    """(cycles of the imports that run while loading, how many are only deferred, mutual references, files read)."""
    entries, skipped = readable(index), Counter()
    python = {path: entry for path, entry in entries.items() if _python(path)}
    files = _read(index, python, skipped, _MOST_BYTES)
    graph = _cycles(python, analyze_imports(sorted(python), files, index.scope, deferred=True)["edges"])
    others = _other_languages(index, entries, skipped, permits, on_script=on_script)
    return (graph["loading"] + others["cycles"]["loading"], graph["deferred"] + others["cycles"]["deferred"], others["groups"],
            len(files) + sum(others["files"].values()))


def folder_links(repo: Path, scope: str, data_dir: Path, name: str) -> dict | None:
    """What links a folder to the rest of the scope, or None when the name is not of one folder."""
    from .dependency_context import file_called  # these modules use this one
    from .folder_context import named
    root = snapshot.repository_root(repo)
    index = snapshot.inventory(repo, scope, permits=policy_for(data_dir, root).includes)
    if not (folder := named(readable(index), name)) or file_called(readable(index), name):
        return None
    graph = module_graph(repo, scope, data_dir)
    inside = lambda path: f"{path.rstrip('/')}/".startswith(f"{folder}/")  # an import of Go names a folder
    users, used, own = Counter(), Counter(), Counter()
    for edge in graph["edges"] + graph["other_languages"]["edges"]:
        source, target = inside(edge["source"]), inside(edge["target"])
        if source and target:
            own[edge["target"]] += 1
        elif target:
            users[edge["source"]] += 1
        elif source:
            used[edge["target"]] += 1
    return {"path": f"{folder}/", "files": sum(inside(path) for path in readable(index)), "users": users, "used": used, "inside": own,
            "package": any(path.endswith(".go") and path.rpartition("/")[0] == folder for path in readable(index))}


def module_graph(repo: Path, scope: str, data_dir: Path) -> dict:
    """Map the authorized inventory and link its files by their imports, without running anything."""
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
    files = _read(index, {path: entry for path, entry in entries.items() if _python(path)}, skipped, _MOST_BYTES)
    graph = analyze_imports(paths, files, index.scope, deferred=True)
    names = [m["path"] for m in graph["modules"]]
    graph["topology"] = topology(adjacency(names, graph["edges"]))
    graph["import_cycles"] = _cycles(names, graph["edges"])
    graph["other_languages"] = _other_languages(index, entries, skipped, policy.includes)
    graph["coverage"]["skipped"] = {reason: number for reason, number in sorted(skipped.items()) if number > 0}
    return {
        **graph, "mode": "offline_architecture", "repository": str(index.repo),
        "commit": index.commit, "scope": index.scope, "directories": _directories(paths),
        "limitations": [
            "O inventário inclui somente fontes elegíveis; filtros e omissões constam em skipped.",
            *(["Python usa a árvore sintática; as outras linguagens usam os imports literais e os nomes de tipos, e podem omitir ligações."]
              if graph["other_languages"]["files"] else []),
            "O grafo é parcial e estático: imports dinâmicos, dependências externas e execução não são verificados.",
            *(["Nomes usam a raiz, o escopo e a convenção src; colisões são ambíguas e a resolução real pode diferir."] if files else []),
            "Imports dentro de condições ou funções não indicam que o código será executado.",
        ],
    }
