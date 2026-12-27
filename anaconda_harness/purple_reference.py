"""Validate the internal consistency of a saved offline report before comparing measurements."""
from __future__ import annotations

import re

from . import purple_costs
from .bounded_io import private_file_errors
from .integrity import digest
from .local_tools import _read_json
from .paired_controls import classification
from .purple_scenarios import SIGNALS, select_scenarios

PROTOCOL = "anaconda-python-purple-v1"
QUERIES = {"search": "checkout", "calls": "calls:checkout", "callers": "callers:total"}


@private_file_errors()
def read(path, expected=None, *, source="--baseline"):
    flag = "--baseline-sha256" if source == "--baseline" else "--report-sha256"
    if expected is not None and (path is None or not isinstance(expected, str)
                                 or not re.fullmatch("[a-fA-F0-9]{64}", expected)):
        required = "--from-report ou --repeat" if path is None and source != "--baseline" else source
        raise ValueError(f"{flag} exige {required} e 64 dígitos hexadecimais.")
    if path is None:
        return None
    try:
        saved = _read_json(path)
        if not isinstance(saved, dict):
            raise ValueError
        stamp = saved.pop("report_sha256")
        if stamp != digest(saved):
            raise ValueError
    except (KeyError, ValueError, RecursionError, OverflowError):
        raise ValueError(f"Relatório de {source} inválido ou alterado.") from None
    if expected is not None and expected.lower() != stamp:
        raise ValueError(f"O report_sha256 de {source} diverge de {flag}.")
    saved["report_sha256"] = stamp
    return saved


def settings(report, breakdown, *, source="--from-report"):
    """A stored candidate must be an original measurement with known catalog IDs and options."""
    if "comparison" in report:
        raise ValueError(f"{source} exige uma medição original gerada sem --baseline.")
    suite = report.get("suite", "core")
    names, budgets = report.get("scenarios"), report.get("budgets")
    method = report.get("token_method")
    if (not isinstance(suite, str) or not isinstance(names, list) or not isinstance(budgets, list)
            or not 1 <= len(budgets) <= 8 or any(type(n) is not int or not 0 < n < 2**63 for n in budgets)
            or budgets != sorted(set(budgets)) or method not in (None, "bytes/4", "tiktoken:cl100k_base")):
        raise ValueError("Configuração inválida no relatório salvo.")
    scenarios = select_scenarios(suite, names)
    fields = {"protocol", "mode", "synthetic", "model_calls", "inputs_sha256", "scenarios", "budgets",
              "groups", "budget_changes", "status", "replay", "report_sha256"}
    if suite != "core":
        fields.add("suite")
    if method is not None:
        fields.update(("token_method", "tokens_estimated"))
    if "pair_costs" in report:
        fields.add("pair_costs")
    if len(scenarios) == 1:
        fields.add("evidence")
    elif "observations" in report:
        fields.add("observations")
    if report.keys() != fields:
        raise ValueError("Campos incompatíveis no relatório salvo.")
    validate(report, suite, scenarios, budgets, method, breakdown)
    return suite, scenarios, budgets, method


def _check_group(row, scenarios, budget, count_tokens, exclusions):
    invalid = "Grupo de referência inválido. Confira os controles, as contagens e os custos."
    if not isinstance(row, dict):
        raise ValueError(invalid)
    for key in SIGNALS:
        ids = row.get(key, [])
        if (not isinstance(ids, list) or any(not isinstance(i, str) or i not in scenarios for i in ids)
                or sorted(set(ids)) != ids):
            raise ValueError(invalid)
    # A pair may miss its positive and select its negative at the same time.
    missed = set(row.get("missed", ()))
    metrics = classification(len(scenarios), missed, row.get("false_positives", ()))
    fields = metrics.keys() | {"missed", "false_positives"}
    if any(type(row.get(k)) is not type(value) or row.get(k) != value for k, value in metrics.items()):
        raise ValueError(invalid)
    if budget is not None:
        fields.update(("prompt_bytes", "incomplete_evidence"))
        if exclusions:
            fields.add("extra_evidence")
        if count_tokens:
            fields.add("prompt_tokens")
        # Line evidence can be scored only when the positive caller was selected.
        if (missed.intersection(row.get("incomplete_evidence", ()))
                or missed.intersection(row.get("extra_evidence", ()))
                or not exclusions.issuperset(row.get("extra_evidence", ()))):
            raise ValueError(invalid)
        if (type(row.get("prompt_bytes")) is not int or not 0 < row["prompt_bytes"] <= 2 * budget * len(scenarios)
                or count_tokens and (type(row.get("prompt_tokens")) is not int or row["prompt_tokens"] < 0)):
            raise ValueError(invalid)
    if row.keys() != fields:
        raise ValueError(invalid)


def failed_scenarios(results):
    return {k for group in results.values() for field in SIGNALS for k in group.get(field, ())}


def replay(results, suite, budgets, count_tokens, breakdown):
    """Build replay commands exclusively from catalog IDs, checked settings and failed signals."""
    failing = failed_scenarios(results)
    command = "anaconda-experiment purple-team" + (f" --suite {suite}" if suite != "core" else "")
    options = "".join(f" --budget-bytes {n}" for n in budgets) + (" --count-tokens" if count_tokens else "")
    if breakdown:
        options += " --breakdown"
    return {k: f"{command} --scenario {k}{options}" for k in sorted(failing)}


def validate(saved, suite, scenarios, budgets, method, breakdown):
    """Validate all fields used by the comparison before creating any repositories."""
    estimated = None if method is None else method == "bytes/4"
    if (saved.get("protocol") != PROTOCOL or saved.get("mode") != "offline_context"
            or saved.get("synthetic") is not True or type(saved.get("model_calls")) is not int or saved["model_calls"]
            or saved.get("suite") != (None if suite == "core" else suite)
            or saved.get("scenarios") != list(scenarios) or saved.get("budgets") != budgets
            or any(type(b) is not int for b in saved["budgets"])
            or saved.get("token_method") != method or saved.get("tokens_estimated") is not estimated
            or not isinstance(saved.get("inputs_sha256"), str) or not re.fullmatch("[a-f0-9]{64}", saved["inputs_sha256"])):
        raise ValueError("Referência incompatível. Confira o protocolo, cenários, orçamentos e método de contagem.")
    if breakdown or "pair_costs" in saved:
        purple_costs.check_reference(saved, budgets, scenarios, method is not None)
    groups = saved.get("groups")
    prompts = {f"prompt_{n}": n for n in budgets}
    if not isinstance(groups, dict) or groups.keys() != QUERIES.keys() | prompts.keys():
        raise ValueError("Referência incompatível. Confira os grupos de comparação.")
    exclusions = {name for name, scenario in scenarios.items() if scenario.excluded}
    for name, row in groups.items():
        _check_group(row, scenarios, prompts.get(name), method is not None, exclusions)
    if saved.get("budget_changes") != budget_changes(groups, budgets):
        raise ValueError("Mudanças entre orçamentos inválidas na referência.")
    commands = replay(groups, suite, budgets, method is not None, "pair_costs" in saved)
    if saved.get("replay") != commands:
        raise ValueError("Repetição incompatível com os controles de referência.")
    comparison = saved.get("comparison", {})
    if not isinstance(comparison, dict):
        raise ValueError("Comparação inválida na referência.")
    failed = commands or comparison.get("exceeded") or comparison.get("pairs_exceeded")
    if saved.get("status") != ("failed" if failed else "passed"):
        raise ValueError("Resultado incompatível com os controles de referência.")


def _changes(before, after):
    """Compare individual scenario IDs. Equal totals can hide a lost and a recovered case."""
    changes = {}
    for key, current, other in (("regressions", after, before), ("recoveries", before, after)):
        diff = {}
        for signal in SIGNALS:
            ids = set(current.get(signal, ())) - set(other.get(signal, ()))
            if signal in ("incomplete_evidence", "extra_evidence"):
                # A missing caller makes its supporting lines impossible to assess.
                ids.difference_update(other["missed"])
            if ids:
                diff[signal] = sorted(ids)
        if diff:
            changes[key] = diff
    return changes


def budget_changes(groups, budgets):
    changes = []
    for a, b in zip(budgets, budgets[1:]):
        diff = _changes(groups[f"prompt_{a}"], groups[f"prompt_{b}"])
        if diff:
            changes.append({"from_bytes": a, "to_bytes": b, **diff})
    return changes


def compare(saved, report, *, original_sha256=None):
    # The input digest includes the actual fixture commits and cannot be checked in advance.
    if saved["inputs_sha256"] != report["inputs_sha256"]:
        raise ValueError("Referência incompatível. Confira as entradas e os grupos de comparação.")

    changes, delta = {}, {}
    for name, current in report["groups"].items():
        prior = saved["groups"][name]
        if diff := _changes(prior, current):
            changes[name] = diff
        for metric in ("prompt_bytes", "prompt_tokens"):
            if metric in current:
                delta.setdefault(name, {})[metric] = current[metric] - prior[metric]
    # Refer to the file that was validated, even when the comparison only uses a single pair from it.
    comparison = {"baseline_sha256": original_sha256 or saved["report_sha256"], "changes": changes, "cost_delta": delta}
    if "pair_costs" in report:
        comparison["pair_cost_delta"] = purple_costs.changes(saved["pair_costs"], report["pair_costs"])
    return comparison
