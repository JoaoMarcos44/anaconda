"""Summarize runs and measurements from an already-verified RSI journal."""
from collections import deque
from copy import deepcopy
from datetime import datetime
import math
import re
import sys

from .rsi_budget import valid_prompt_budget
from .rsi_measurements import valid_count
from .rsi_reasons import REJECTION_CODES


_STOPS = {"prazo", "max_ciclos", "max_tokens", "max_custo_usd", "medicao_instavel",
          "max_tokens_previsto", "max_custo_previsto"}
_ERRORS = {"Exception", "RuntimeError", "ValueError", "TypeError", "OSError", "TimeoutError",
           "KeyboardInterrupt", "SystemExit", "AssertionError", "AttributeError", "KeyError",
           "LookupError", "MemoryError", "OverflowError", "PermissionError", "FileNotFoundError",
           "NotADirectoryError", "IsADirectoryError", "UnicodeError", "UnicodeDecodeError",
           "IntegrityViolation", "InconsistentMetrics", "CaseMismatch", "PromptBudgetMismatch", "UnstableMeasurement",
           "ProviderError", "LedgerError"}
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                   r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?\Z")


def _number(value, *, integer=False, positive=False, maximum=None):
    if type(value) not in ((int,) if integer else (int, float)):
        return None
    try:
        if not math.isfinite(value) or value < 0 or (positive and value == 0):
            return None
    except OverflowError:
        return None
    if maximum is not None and value > maximum:
        return None
    return value


def _fields(data, specifications):
    if not isinstance(data, dict):
        return None
    result = {}
    for key, options in specifications.items():
        value = _number(data.get(key), **options)
        if value is not None:
            result[key] = value
    return result or None


_BUDGET_FIELDS = {
    "max_ciclos": {"integer": True, "positive": True},
    "max_tokens": {"integer": True, "positive": True},
    "max_custo_usd": {"positive": True},
    "prazo_s": {"positive": True},
}
_METRIC_FIELDS = {
    "completos": {"integer": True}, "recall_essencial": {"maximum": 1},
    "precisao": {"maximum": 1}, "bytes": {"integer": True},
    "falhas": {"integer": True}, "casos": {"integer": True},
}


def complete_metrics(data) -> dict | None:
    """Filter a recorded measurement and require all six metrics within range."""
    metrics = _fields(data, _METRIC_FIELDS)
    if (metrics is None or len(metrics) != len(_METRIC_FIELDS)
            or metrics["completos"] > metrics["casos"] or metrics["falhas"] > metrics["casos"]):
        return None
    return metrics


def metric_delta(baseline, candidate) -> dict | None:
    """Compare complete aggregate metrics for the same nonempty set of cases."""
    baseline = complete_metrics(baseline)
    candidate = complete_metrics(candidate)
    if not baseline or not candidate or not baseline["casos"] or baseline["casos"] != candidate["casos"]:
        return None
    return {
        "completos": candidate["completos"] - baseline["completos"],
        "recall_essencial": round(round(candidate["recall_essencial"], 9)
                                  - round(baseline["recall_essencial"], 9), 9),
        "precisao": round(round(candidate["precisao"], 9) - round(baseline["precisao"], 9), 9),
        "bytes": candidate["bytes"] - baseline["bytes"],
        "falhas": candidate["falhas"] - baseline["falhas"],
    }


def _case_changes(values, base, delta):
    """Expose counts only when both transitions reconcile with the recorded totals."""
    keys = {"completed", "lost", "new_failures", "recovered"}
    if not delta or not isinstance(values, dict) or values.keys() != keys:
        return None
    if any(_number(v, integer=True) is None for v in values.values()):
        return None
    for metric, added, removed in (("completos", "completed", "lost"), ("falhas", "new_failures", "recovered")):
        if (values[added] - values[removed] != delta[metric] or values[removed] > base[metric]
                or values[added] > base["casos"] - base[metric]):
            return None
    return dict(values)


def _hex(value, sizes):
    if (type(value) is str and len(value) in sizes
            and all(char in "0123456789abcdef" for char in value)):
        return value
    return None


def _date(value):
    if type(value) is not str or len(value) > 35 or not _DATE.fullmatch(value):
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def _patch_id(value):
    if type(value) is str and value.startswith("patch_") and _hex(value[6:], (32,)):
        return value
    return None


def _attempt(record, start_hash, cycle):
    """Use the sealed run link. For older records require a matching journal predecessor."""
    transitions = record["transicoes"]
    if not transitions or not isinstance(transitions[0], dict) or transitions[0].get("estado") != "PROPOSTO":
        return None
    initial = transitions[0]
    outcomes = record["desfechos"] if isinstance(record["desfechos"], dict) else {}
    if "rsi_inicio_sha256" in initial:
        if initial["rsi_inicio_sha256"] != start_hash:
            return None
    elif (cycle is None or outcomes.get("origem") != "rsi"
          or outcomes.get("diario_anterior") != cycle["previous"]):
        return None
    receipt = record["recibo_provedor"] if isinstance(record["recibo_provedor"], dict) else {}
    calls = receipt.get("provider_calls")
    if cycle is not None:
        tokens, cost = cycle["tokens"], cycle["cost_usd"]
        calls = cycle.get("provider_calls", calls)
    else:
        # A provider failure can have a partial receipt, or the journal write may have been interrupted.
        usage = outcomes.get("uso") if isinstance(outcomes.get("uso"), dict) else {}
        total = None if receipt.get("usage_source") == "assistant_message" else usage.get("total_tokens")
        tokens = _number(outcomes.get("tokens", total), integer=True)
        cost = _number(outcomes.get("custo_usd", receipt.get("estimated_cost_usd")))
    state = record["estado"]
    return {
        "patch_id": record["id"], "cycle_seq": cycle["seq"] if cycle else None,
        "state": state if state in ("PROPOSTO", "VALIDADO", "REJEITADO", "APLICADO", "DESCARTADO") else None,
        "tokens": tokens, "cost_usd": cost, "provider_calls": _number(calls, integer=True),
    }


def measurement_identity(data: dict) -> dict:
    """Keep the digests and, when available, the measured A/B prompt limit."""
    budget = data.get("orcamento_bytes")
    return {
        "commit": _hex(data.get("commit"), (40, 64)),
        "manifest_sha256": _hex(data.get("manifesto_sha256"), (64,)),
        "evaluator_sha256": _hex(data.get("avaliador_sha256"), (64,)),
        "reference_sha256": _hex(data.get("referencias_sha256"), (64,)),
        **({"budget_bytes": budget} if valid_prompt_budget(budget) else {}),
    }


class RunSummary:
    """Aggregate the selected run; add() only receives verified journal entries."""

    def __init__(self, start: int | None, limit: int, *, inspect_attempts: bool = False):
        if start is not None and (type(start) is not int or start < 0):
            raise ValueError("start must be a non-negative sequence number or None")
        if type(limit) is not int or limit < 0 or limit > sys.maxsize:
            raise ValueError("limit must be a non-negative integer")
        self._start = start
        self._recent = deque(maxlen=limit)
        self._summary = None
        self._active = False
        self._start_hash = None
        self._cycles = {} if inspect_attempts else None

    def add(self, entry: dict) -> None:
        if not isinstance(entry, dict):
            return
        kind = entry.get("tipo")
        data = entry.get("dados")
        data = data if isinstance(data, dict) else {}
        seq = _number(entry.get("seq"), integer=True)
        if kind == "inicio":
            self._active = False
            if seq is None or (self._start is not None and seq != self._start):
                return
            self._recent.clear()
            if self._cycles is not None:
                self._cycles.clear()
                self._start_hash = _hex(entry.get("hash"), (64,))
            self._summary = {
                "start_seq": seq, "state": "incomplete", "started_at": _date(entry.get("em")),
                "ended_at": None, "commit": None, "manifest_sha256": None, "evaluator_sha256": None,
                "budget": _fields(data.get("orcamento"), _BUDGET_FIELDS), "baseline": None,
                "cycles": 0, "recorded_cycles": 0, "validated": 0, "rejected": 0,
                "tokens": None, "cost_usd": None,
                "stop": None, "error": None,
            }
            self._active = True
            if valid_count(data.get("medicoes")):
                self._summary["measurements"] = data["medicoes"]
            if data.get("fonte") == "local_diff" and (digest := _hex(data.get("diff_sha256"), (64,))):
                self._summary.update(source="local_diff", diff_sha256=digest)
            if data.get("preservar_completos") is True:
                self._summary["preserve_complete"] = True
            if data.get("sem_novas_falhas") is True:
                self._summary["no_new_failures"] = True
            if data.get("preservar_recall_por_caso") is True:
                self._summary["preserve_case_recall"] = True
            if data.get("preservar_precisao") is True:
                self._summary["preserve_precision"] = True
            if data.get("preservar_precisao_por_caso") is True:
                self._summary["preserve_case_precision"] = True
            if data.get("preservar_recall_relevante_por_caso") is True:
                self._summary["preserve_case_relevant_recall"] = True
            if data.get("provar_novos_testes") is True:
                self._summary["prove_new_tests"] = True
            if data.get("exigir_red_green") is True:
                self._summary["require_red_green"] = True
        elif not self._active:
            return
        elif kind == "base":
            self._summary.pop("budget_bytes", None)
            self._summary.update(measurement_identity(data))
            if self._summary["reference_sha256"] is None:
                del self._summary["reference_sha256"]
            self._summary["baseline"] = _fields(data.get("metricas"), _METRIC_FIELDS)
        elif kind == "ciclo" and seq is not None:
            state = data.get("estado")
            state = state if type(state) is str and state in ("VALIDADO", "REJEITADO") else None
            self._summary["recorded_cycles"] += 1
            self._summary["cycles"] = self._summary["recorded_cycles"]
            if state == "VALIDADO":
                self._summary["validated"] += 1
            elif state == "REJEITADO":
                self._summary["rejected"] += 1
            if not self._recent.maxlen and self._cycles is None:
                return
            patch_id = _patch_id(data.get("patch_id"))
            usage = {"tokens": _number(data.get("tokens"), integer=True), "cost_usd": _number(data.get("custo_usd"))}
            if self._cycles is not None and patch_id:
                # A repeated ID is ambiguous. Never choose one cycle's charges arbitrarily.
                self._cycles[patch_id] = None if patch_id in self._cycles else {
                    "seq": seq, "previous": entry["anterior"], **usage,
                    **({"provider_calls": _number(data["chamadas_provedor"], integer=True)}
                       if "chamadas_provedor" in data else {}),
                }
            base = _fields(data.get("metricas_base"), _METRIC_FIELDS)
            candidate = _fields(data.get("metricas_candidato"), _METRIC_FIELDS)
            delta = metric_delta(base, candidate) if base is not None and base == self._summary["baseline"] else None
            changes = _case_changes(data.get("mudancas_casos"), base, delta)
            reasons = data.get("motivos")
            reason = None
            if state == "REJEITADO" and isinstance(reasons, list) and reasons and isinstance(reasons[0], str):
                reason = REJECTION_CODES.get(reasons[0])
            self._recent.append({
                "seq": seq, "patch_id": patch_id, "state": state, **usage,
                "candidate": candidate, "delta": delta,
                **({"reason": reason} if reason else {}),
                **({"case_changes": changes} if changes else {}),
            })
        elif kind in ("fim", "abortado"):
            self._active = False
            self._summary["state"] = "finished" if kind == "fim" else "aborted"
            self._summary["ended_at"] = _date(entry.get("em"))
            cycles = _number(data.get("ciclos"), integer=True)
            if cycles is not None:
                self._summary["cycles"] = cycles
            self._summary["tokens"] = _number(data.get("tokens"), integer=True)
            self._summary["cost_usd"] = _number(data.get("custo_usd"))
            if kind == "fim":
                stop = data.get("parada")
                self._summary["stop"] = stop if type(stop) is str and stop in _STOPS else None
            elif "erro" in data:
                error = data["erro"]
                self._summary["error"] = error if type(error) is str and error in _ERRORS else "Exception"

    def result(self) -> dict | None:
        if self._summary is None:
            return None
        return deepcopy({**self._summary, "recent": list(self._recent)})

    def attempts(self, records) -> dict:
        """Pair the entire run, keeping only the requested page of current patch states."""
        recent = deque(maxlen=self._recent.maxlen)
        total = matched = 0
        for record in records:
            patch_id = _patch_id(record["id"])
            if not patch_id or record["commit_base"] != self._summary["commit"]:
                continue
            attempt = _attempt(record, self._start_hash, self._cycles.get(patch_id))
            if attempt is not None:
                recent.append(attempt)
                total += 1
                matched += attempt["cycle_seq"] is not None
        return {"total": total, "with_cycle": matched, "without_cycle": total - matched,
                "unmatched_cycles": self._summary["recorded_cycles"] - matched, "recent": list(recent)}


class RunIndex:
    """Keep a bounded page of run summaries while visiting verified entries once."""

    def __init__(self, limit: int, *, before: int | None = None):
        if type(limit) is not int or limit < 0 or limit > sys.maxsize:
            raise ValueError("limit must be a non-negative integer")
        if before is not None and (type(before) is not int or before < 0):
            raise ValueError("before must be a non-negative sequence number or None")
        self._before = before
        self._runs = deque(maxlen=limit)
        self._active = False
        self._total_runs = 0
        self._eligible = 0

    def add(self, entry: dict) -> None:
        if not isinstance(entry, dict):
            return
        if entry.get("tipo") == "inicio":
            self._active = False
            seq = _number(entry.get("seq"), integer=True)
            if seq is None:
                return
            self._total_runs += 1
            if self._before is None or seq < self._before:
                self._eligible += 1
                if self._runs.maxlen:
                    self._runs.append(RunSummary(seq, 0))
                    self._active = True
        if self._active:
            self._runs[-1].add(entry)

    def result(self) -> dict:
        runs = []
        for selected in reversed(self._runs):
            summary = selected.result()
            summary.pop("recent")
            runs.append(summary)
        next_before = runs[-1]["start_seq"] if runs and self._eligible > len(runs) else None
        return {"runs": runs, "total_runs": self._total_runs, "next_before": next_before}
