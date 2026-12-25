"""Deterministic traversals, Tarjan SCCs and dependency-first condensation order."""
from collections import deque
from heapq import heapify, heappop, heappush


def adjacency(paths, edges):
    graph = {p: set() for p in sorted(paths)}
    for edge in edges:
        source, target = edge["source"], edge["target"]
        if source in graph and target in graph:
            graph[source].add(target)
    return {p: tuple(sorted(targets)) for p, targets in graph.items()}


def _traverse(graph, breadth):
    visited, order = set(), []
    for root in graph:
        if root in visited:
            continue
        pending = deque([root])
        while pending:
            current = pending.popleft() if breadth else pending.pop()
            if current in visited:
                continue
            visited.add(current)
            order.append(current)
            neighbors = graph[current] if breadth else reversed(graph[current])
            pending.extend(n for n in neighbors if n not in visited)
    return order


def _components(graph):
    # Explicit DFS frames also handle dependency chains deeper than Python's stack.
    index, low = {}, {}
    active, stack, components = set(), [], []
    for root in graph:
        if root in index:
            continue
        frames = [(root, iter(graph[root]))]
        index[root] = low[root] = len(index)
        active.add(root)
        stack.append(root)
        while frames:
            node, neighbors = frames[-1]
            target = next(neighbors, None)
            if target is not None:
                if target not in index:
                    index[target] = low[target] = len(index)
                    stack.append(target)
                    active.add(target)
                    frames.append((target, iter(graph[target])))
                elif target in active:
                    low[node] = min(low[node], index[target])
                continue
            frames.pop()
            if frames:
                parent = frames[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                group = []
                while True:
                    member = stack.pop()
                    active.remove(member)
                    group.append(member)
                    if member == node:
                        break
                components.append(sorted(group))
    return components


def topology(graph):
    groups = _components(graph)
    owner = {node: i for i, group in enumerate(groups) for node in group}
    dependents = [set() for _ in groups]
    counts = [0] * len(groups)
    for source, targets in graph.items():
        for target in targets:
            a, b = owner[source], owner[target]
            if a != b and a not in dependents[b]:
                dependents[b].add(a)
                counts[a] += 1
    ready = [(group[0], i) for i, group in enumerate(groups) if counts[i] == 0]
    heapify(ready)
    order = []
    while ready:
        _, i = heappop(ready)
        order.append(groups[i])
        for dependent in dependents[i]:
            counts[dependent] -= 1
            if counts[dependent] == 0:
                heappush(ready, (groups[dependent][0], dependent))
    return {"bfs": _traverse(graph, True), "dfs": _traverse(graph, False),
            "dependency_order": order,
            "cycles": [g for g in order if len(g) > 1 or g[0] in graph[g[0]]]}


def shortest_cycle(graph, group, *, starts=64):
    """The shortest cycle through the first nodes of a strongly connected group, as the list of its nodes."""
    members, best = set(group), None
    if itself := next((node for node in sorted(group) if node in graph[node]), None):
        return [itself]
    for start in sorted(group)[:starts]:
        parent, queue = {start: None}, deque([start])
        while queue:
            node = queue.popleft()
            if start in graph[node]:
                path = []
                while node is not None:
                    path.append(node)
                    node = parent[node]
                if best is None or len(path) < len(best):
                    best = path[::-1]
                break
            for target in sorted(graph[node]):
                if target in members and target not in parent:
                    parent[target] = node
                    queue.append(target)
        if best is not None and len(best) == 2:
            break
    return best


def maximum_coverage(goals, costs, weights, budget, *, required=()):
    """Budgeted weighted coverage. Exact mask DP for small universes, bounded greedy otherwise."""
    if type(budget) is not int or budget < 0:
        raise ValueError("Informe um orçamento de revisão não negativo.")
    names = sorted({name for items in goals.values() for name in items})
    mandatory = tuple(sorted(set(required)))
    if any(path not in goals for path in mandatory) or sum(costs[p] for p in mandatory) > budget:
        raise ValueError("O alvo obrigatório não cabe no orçamento de fontes.")
    reserved = sum(costs[p] for p in mandatory)
    initial = set().union(*(goals[p] for p in mandatory))
    paths = sorted(set(goals) - set(mandatory))
    if len(names) <= 12:
        positions = {name: 1 << i for i, name in enumerate(names)}
        states = {sum(positions[name] for name in initial): (reserved, mandatory)}
        for path in paths:
            mask = sum(positions[name] for name in goals[path])
            for old, (spent, selection) in list(states.items()):
                cost = spent + costs[path]
                candidate = (cost, (*selection, path))
                union = old | mask
                if cost <= budget and (union not in states or candidate < states[union]):
                    states[union] = candidate
        def rank(item):
            mask, (cost, selection) = item
            return -sum(weights[n] for n in names if mask & positions[n]), cost, selection
        _, (_, chosen) = min(states.items(), key=rank)
        method = "exact_dp"
    else:
        remaining, covered, chosen = budget - reserved, initial.copy(), list(mandatory)
        while True:
            affordable = [p for p in paths if p not in chosen and costs[p] <= remaining and goals[p] - covered]
            if not affordable:
                break
            def priority(p):
                gain = sum(weights[g] for g in goals[p] - covered)
                return -gain / costs[p], -gain, costs[p], p
            path = min(affordable, key=priority)
            chosen.append(path)
            remaining -= costs[path]
            covered.update(goals[path])
        # A single expensive file can outperform a density-greedy solution.
        for path in paths:
            alternative = initial | goals[path]
            value = sum(weights[g] for g in alternative)
            if costs[path] <= budget - reserved and value > sum(weights[g] for g in covered):
                chosen, covered = [*mandatory, path], alternative
        method = "greedy_with_best_singleton"
    covered = set().union(*(goals[p] for p in chosen))
    return {"selected": list(chosen), "method": method, "budget_bytes": budget,
            "spent_bytes": sum(costs[p] for p in chosen), "covered_weight": sum(weights[g] for g in covered),
            "possible_weight": sum(weights[g] for g in names), "covered_goals": sorted(covered),
            "uncovered_goals": sorted(set(names) - covered)}
