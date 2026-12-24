"""Interpret recorded test outcomes. No command, predicate or test program is executed."""
import math
import re

from .local_tools import _read_json
from .snapshot import _scope


def _label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or not value.isprintable():
        raise ValueError("Identificador de teste ou condição inválido.")
    return value


def ochiai(data, *, commit=None, allowed=None):
    if not isinstance(data, dict) or not isinstance(data.get("tests"), list):
        raise ValueError("Forneça commit e tests na cobertura importada.")
    revision = data.get("commit")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", revision):
        raise ValueError("Informe o SHA completo do commit dos testes.")
    if commit is not None and revision != commit:
        raise ValueError("O commit dos testes difere do commit selecionado.")
    ids, counts = set(), {}
    totals = {"pass": 0, "fail": 0, "skip": 0}
    for test in data["tests"]:
        if not isinstance(test, dict) or test.get("outcome") not in ("pass", "fail", "skip"):
            raise ValueError("Resultado de teste inválido. Use pass, fail ou skip.")
        identifier, outcome = _label(test.get("id")), test["outcome"]
        if identifier in ids:
            raise ValueError("ID de teste duplicado.")
        ids.add(identifier)
        totals[outcome] += 1
        locations = test.get("covered", [] if outcome == "skip" else None)
        if not isinstance(locations, list):
            raise ValueError("Informe a cobertura explícita por teste.")
        visited = set()
        for loc in locations:
            if not isinstance(loc, dict) or type(loc.get("line")) is not int or loc["line"] < 1:
                raise ValueError("Local de cobertura inválido.")
            path = _scope(loc.get("path"))
            if path == "." or path != loc["path"]:
                raise ValueError("A cobertura exige um caminho Git relativo e normalizado.")
            if outcome != "skip" and (allowed is None or path in allowed):
                visited.add((path, loc["line"]))
        for key in visited:
            pair = counts.setdefault(key, [0, 0])
            pair[int(outcome == "pass")] += 1
    failed = totals["fail"]
    ranking = [{"path": p, "line": n, "ef": ef, "nf": failed - ef, "ep": ep,
                "score": ef / math.sqrt(failed * (ef + ep)) if failed else None}
               for (p, n), (ef, ep) in counts.items()]
    ranking.sort(key=lambda r: (-(r["score"] or 0), r["path"], r["line"]))
    return {"commit": revision, "test_counts": totals, "ranking": ranking}


def minimize(path):
    """Select the smallest recorded reproduction and check its one-removal neighbors."""
    data = _read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("observations"), list):
        raise ValueError("Forneça um caso com conditions, failure_id e observations.")
    failure = _label(data.get("failure_id"))
    def conditions(values):
        if not isinstance(values, list) or len(values) > 256:
            raise ValueError("O caso aceita até 256 IDs de condições.")
        names = tuple(_label(v) for v in values)
        if len(set(names)) != len(names):
            raise ValueError("Condição duplicada.")
        return names
    initial = conditions(data.get("conditions"))
    universe = set(initial)
    observed = {}
    for item in data["observations"]:
        if not isinstance(item, dict) or item.get("outcome") not in ("pass", "fail", "unresolved"):
            raise ValueError("Observação inválida no oráculo.")
        key = frozenset(conditions(item.get("conditions")))
        if not key <= universe:
            raise ValueError("Observação com condição desconhecida.")
        value = (item["outcome"], _label(item.get("failure_id")) if item["outcome"] == "fail" else None)
        if key in observed and observed[key] != value:
            raise ValueError("O oráculo contém resultados contraditórios para o mesmo conjunto.")
        observed[key] = value
    wanted = ("fail", failure)
    if observed.get(frozenset(initial)) != wanted:
        raise ValueError("O conjunto original precisa de uma falha observada com o mesmo failure_id.")

    matching = [key for key, value in observed.items() if value == wanted]
    minimum_size = min(map(len, matching))
    minima = [key for key in matching if len(key) == minimum_size]
    selected = min(minima, key=lambda key: tuple(i for i, name in enumerate(initial) if name in key))
    current = tuple(name for name in initial if name in selected)

    # No smaller recorded set reproduces this failure. Missing or inconclusive
    # outcomes still prevent certifying the individual removals.
    unresolved = []
    for name in current:
        result = observed.get(selected - {name})
        if result is None or result[0] == "unresolved":
            unresolved.append({"remove": name, "status": "absent" if result is None else "unresolved"})
    certified = not unresolved
    details = unresolved[:32]
    return {"failure_id": failure, "original": list(initial), "reduced": list(current),
            "oracle": "recorded_outcomes", "oracle_queries": len(current), "observations": len(observed),
            "one_minimal": certified, "minimality": "one_minimal" if certified else "unconfirmed",
            "unresolved_neighbors": len(unresolved), "unresolved_neighbor_details": details,
            "unresolved_neighbor_details_omitted": len(unresolved) - len(details),
            "minimum_observed_count": len(minima)}
