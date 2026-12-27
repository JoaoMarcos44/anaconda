"""Compare two RSI measurements while visiting already-verified journal entries."""
from .rsi_history import _hex, _number, _patch_id, complete_metrics, measurement_identity, metric_delta


class Comparison:
    """Select two run baselines or candidate measurements in a single pass."""

    def __init__(self, left: int, right: int):
        if any(type(seq) is not int or seq < 0 for seq in (left, right)):
            raise ValueError("sequences must be non-negative integers")
        self._left = left
        self._right = right
        self._found = {}
        self._run = None

    def add(self, entry: dict) -> None:
        if not isinstance(entry, dict):
            return
        kind = entry.get("tipo")
        seq = _number(entry.get("seq"), integer=True)
        data = entry.get("dados")
        data = data if isinstance(data, dict) else {}
        if kind == "inicio":
            self._run = {"start_seq": seq, "bases": 0} if seq is not None else None
            if self._run is not None and data.get("fonte") == "local_diff":
                self._run["local_diff"] = _hex(data.get("diff_sha256"), (64,))
        elif kind == "base" and self._run is not None:
            self._run["bases"] += 1
            if self._run["bases"] == 1:
                self._run["identity"] = measurement_identity(data)
                self._run["baseline"] = complete_metrics(data.get("metricas"))
        if seq in (self._left, self._right):
            if kind in ("inicio", "base"):
                self._found[seq] = {"seq": seq, "kind": "baseline", "run": self._run}
            elif kind == "ciclo":
                state = data.get("estado")
                state = state if type(state) is str and state in ("VALIDADO", "REJEITADO") else None
                self._found[seq] = {
                    "seq": seq, "kind": "candidate", "run": self._run,
                    "had_base": self._run is not None and self._run["bases"] > 0,
                    "repeated": complete_metrics(data.get("metricas_base")),
                    "metrics": complete_metrics(data.get("metricas_candidato")),
                    "patch_id": _patch_id(data.get("patch_id")), "state": state,
                    "diff_sha256": _hex(data.get("diff_sha256"), (64,)),
                }
        if kind in ("fim", "abortado"):
            self._run = None

    def result(self) -> dict:
        selected = [self._found.get(self._left), self._found.get(self._right)]
        if any(item is None for item in selected):
            return {"reason": "not_found"}
        for item in selected:
            run = item["run"]
            if run is None or not run["bases"] or (item["kind"] == "candidate" and not item["had_base"]):
                return {"reason": "missing_baseline"}
            if run["bases"] != 1:
                return {"reason": "ambiguous_baseline"}
            if (None in run["identity"].values()
                    or (item["kind"] == "candidate" and item["state"] is None)):
                return {"reason": "missing_identity"}
        first, second = (item["run"]["identity"] for item in selected)
        for key, reason in (("manifest_sha256", "manifest_mismatch"),
                            ("evaluator_sha256", "evaluator_mismatch"),
                            ("budget_bytes", "budget_mismatch"),
                            ("reference_sha256", "reference_mismatch")):
            # Older journals bind the prompt budget only through the reference digest.
            if key == "budget_bytes" and (key not in first or key not in second):
                continue
            if first[key] != second[key]:
                return {"reason": reason}
        endpoints = []
        for item in selected:
            run = item["run"]
            baseline = run["baseline"]
            if baseline is None:
                return {"reason": "missing_metrics"}
            metrics = baseline
            if item["kind"] == "candidate":
                if item["repeated"] != baseline:
                    return {"reason": "baseline_mismatch"}
                metrics = item["metrics"]
                if metrics is None:
                    return {"reason": "missing_metrics"}
                if metrics["casos"] != baseline["casos"]:
                    return {"reason": "cases_mismatch"}
            if not baseline["casos"]:
                return {"reason": "cases_mismatch"}
            endpoint = {"seq": item["seq"], "start_seq": run["start_seq"], "kind": item["kind"],
                        **run["identity"], "metrics": dict(metrics)}
            if item["kind"] == "candidate":
                endpoint.update({"patch_id": item["patch_id"], "state": item["state"]})
                if digest := item["diff_sha256"]:
                    endpoint["diff_sha256"] = digest
                    if digest == run.get("local_diff"):
                        endpoint["source"] = "local_diff"
            endpoints.append(endpoint)
        delta = metric_delta(endpoints[0]["metrics"], endpoints[1]["metrics"])
        if delta is None:
            return {"reason": "cases_mismatch"}
        return {"from": endpoints[0], "to": endpoints[1], "delta": delta}
