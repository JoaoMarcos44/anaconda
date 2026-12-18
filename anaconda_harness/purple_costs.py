"""Sum the two previews of each scenario and compare costs at matching budgets."""
from __future__ import annotations


def _metrics(count_tokens):
    return ("prompt_bytes", "prompt_tokens") if count_tokens else ("prompt_bytes",)


def by_pair(measured, budgets, count_tokens):
    costs = {}
    for budget in budgets:
        rows = costs[f"prompt_{budget}"] = {}
        for name, controls in measured.items():
            previews = [control["previews"][str(budget)] for control in controls.values()]
            rows[name] = {key: sum(p[key] for p in previews) for key in _metrics(count_tokens)}
    return costs


def totals(rows):
    return {key: sum(row[key] for row in rows.values()) for key in next(iter(rows.values()))}


def check_reference(saved, budgets, scenarios, count_tokens):
    """Reject incomplete or inconsistent breakdowns before creating any repositories."""
    invalid = "Detalhamento de custos inválido. Gere a referência com --breakdown."
    costs = saved.get("pair_costs")
    groups = saved.get("groups")
    if (not isinstance(costs, dict) or costs.keys() != {f"prompt_{n}" for n in budgets}
            or not isinstance(groups, dict)):
        raise ValueError(invalid)
    metrics = set(_metrics(count_tokens))
    for budget in budgets:
        rows = costs[f"prompt_{budget}"]
        group = groups.get(f"prompt_{budget}")
        if not isinstance(group, dict) or not isinstance(rows, dict) or rows.keys() != scenarios.keys():
            raise ValueError(invalid)
        for row in rows.values():
            if (not isinstance(row, dict) or row.keys() != metrics
                    or any(type(n) is not int or n < 0 for n in row.values())
                    or row["prompt_bytes"] > 2 * budget):
                raise ValueError(invalid)
        for key, total in totals(rows).items():
            if type(group.get(key)) is not int or group[key] != total:
                raise ValueError(invalid)


def changes(before, after):
    return {
        budget: {name: {key: n - before[budget][name][key] for key, n in row.items()}
                 for name, row in rows.items()}
        for budget, rows in after.items()
    }


def limits(byte_growth, token_growth, baseline, *, pair=False):
    result = {key: n for key, n in (("prompt_bytes", byte_growth), ("prompt_tokens", token_growth))
              if n is not None}
    if result and (baseline is None or any(type(n) is not int or n < 0 for n in result.values())):
        prefix = "--max-pair" if pair else "--max"
        raise ValueError(f"{prefix}-byte-growth e {prefix}-token-growth exigem --baseline e limites inteiros não negativos.")
    return result


def _excess(changes, thresholds):
    return {name: keys for name, row in changes.items()
            if (keys := [key for key, limit in thresholds.items() if row[key] > limit])}


def check_growth(report, aggregate, pairs):
    """A saving at another budget or on another pair cannot cancel a checked increase."""
    comparison = report["comparison"]
    if aggregate:
        comparison["limits"] = aggregate
        comparison["exceeded"] = _excess(comparison["cost_delta"], aggregate)
    if pairs:
        comparison["pair_limits"] = pairs
        comparison["pairs_exceeded"] = {
            budget: over for budget, rows in comparison["pair_cost_delta"].items()
            if (over := _excess(rows, pairs))
        }
    if comparison.get("exceeded") or comparison.get("pairs_exceeded"):
        report["status"] = "failed"


def text_rows(report, budget):
    """Show all costs on the first run and only changed pairs when comparing."""
    comparison = report.get("comparison", {})
    costs = comparison.get("pair_cost_delta", report.get("pair_costs", {}))
    rows = costs.get(budget, {})
    exceeded = comparison.get("pairs_exceeded", {}).get(budget, {})

    def order(name):
        row = rows[name]
        return name not in exceeded, -row.get("prompt_tokens", 0), -row["prompt_bytes"], name

    label = "Pair change" if comparison else "Pair"
    sign = "+" if comparison else ""
    for name in sorted(rows, key=order):
        row = rows[name]
        if comparison and not any(row.values()):
            continue
        metrics = "  ".join(f"{n:{sign}} {k.removeprefix('prompt_')}" for k, n in row.items())
        line = f"  {label}  {name}  {metrics}"
        if name in exceeded:
            line += "  Over limit  " + ", ".join(k.removeprefix("prompt_") for k in exceeded[name])
        yield line
