"""Summarize observed budgets without changing the reusable measurement or its digest."""
from __future__ import annotations

from .purple_scenarios import SIGNALS, scenarios_for


def compact(report):
    """Retain failing IDs and cost limits, omitting successful pairs' rows and repeated commands."""
    issues, totals = {}, {}
    for name, group in report["groups"].items():
        if failures := {key: group[key] for key in SIGNALS if group.get(key)}:
            issues[name] = failures
        if "prompt_bytes" in group:
            totals[name.removeprefix("prompt_")] = {
                key: group[key] for key in ("prompt_bytes", "prompt_tokens") if key in group
            }
    comparison = report.get("comparison", {})
    blocked = issues.keys() | comparison.get("exceeded", {}).keys() | comparison.get("pairs_exceeded", {}).keys()
    # Search failures apply to every budget. Prompt failures apply only to the observed budget.
    passing = []
    if all(name.startswith("prompt_") for name in blocked):
        passing = [n for n in report["budgets"] if f"prompt_{n}" not in blocked]
    metric = "prompt_tokens" if report.get("tokens_estimated") is False else "prompt_bytes"
    lowest = min(passing, key=lambda n: (totals[str(n)][metric], n), default=None)
    suite = report.get("suite", "core")
    view = {
        "view": "anaconda-purple-summary-v1", "source_report_sha256": report["report_sha256"],
        "suite": suite, "pairs": len(report["scenarios"]), "synthetic": report["synthetic"],
        "model_calls": report["model_calls"], "status": report["status"], "cost_metric": metric,
        "passing_budgets": passing, "lowest_cost_budget": lowest, "totals": totals,
    }
    if report["scenarios"] != list(scenarios_for(suite)):
        view["scenarios"] = report["scenarios"]
    if "token_method" in report:
        view.update(token_method=report["token_method"], tokens_estimated=report["tokens_estimated"])
    if issues:
        view["issues"] = issues
    if comparison:
        view["comparison"] = {key: value for key, value in comparison.items() if key != "pair_cost_delta"}
        if over := comparison.get("pairs_exceeded"):
            view["comparison"]["over_limit_deltas"] = {
                group: {name: comparison["pair_cost_delta"][group][name] for name in pairs}
                for group, pairs in over.items()
            }
    return view


def budget_notes(report):
    """Use measured tokens when available. Never rank estimated tokens as metered usage."""
    if len(report["budgets"]) < 2:
        return
    view = compact(report)
    budget = view["lowest_cost_budget"]
    if budget is None:
        yield "No tested budget passed all search, evidence and cost checks."
        return
    choices = ", ".join(f"{n:,}" for n in view["passing_budgets"])
    yield f"Passing budgets in bytes per prompt  {choices}"
    metric = view["cost_metric"]
    total = view["totals"][str(budget)][metric]
    unit = metric.removeprefix("prompt_")
    yield (f"Lowest passing total  {total:,} {unit} across {2 * view['pairs']} previews "
           f"at {budget:,} bytes per prompt.")
