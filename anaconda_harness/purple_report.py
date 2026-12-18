"""Present measured Purple Team results without changing their scores or digests."""
from __future__ import annotations

from itertools import groupby

from . import purple_costs
from .purple_scenarios import SIGNALS
from .purple_summary import budget_notes


def format_text(report: dict) -> str:
    """Summarize a catalog or a completed run without changing its evidence or hash."""
    scenarios = report["scenarios"]
    if "groups" not in report:
        lines = [f"Requires {', '.join(report['prerequisites'])}. {report['cleanup']}"]
        for name, case in scenarios.items():
            lines.extend([name, "  Red   " + case["red"], "  Blue  " + case["blue"]])
        return "\n".join(lines)

    selection = scenarios[0] if len(scenarios) == 1 else f"{len(scenarios)} pairs"
    lines = [f"Purple Team | {report.get('suite', 'core')} | {selection} | {report['status']} | "
             f"{report['model_calls']} model calls"]
    if "evidence" in report:
        evidence = report["evidence"]
        lines.extend(["Red   " + evidence["red"], "Blue  " + evidence["blue"]])
        for role, case in evidence["controls"].items():
            lines.append(f"{role}  {evidence['caller_path']}:{case['caller_line']}  {case['call']}")
    if "token_method" in report:
        label = "Estimated tokens" if report["tokens_estimated"] else "Token count"
        lines.append(f"{label}  {report['token_method']}")
    comparison = report.get("comparison", {})
    if comparison:
        lines.append("Baseline  " + comparison["baseline_sha256"][:12])
        for key, label in (("limits", "per budget"), ("pair_limits", "per pair and budget")):
            if limits := comparison.get(key):
                lines.append(f"Allowed growth {label}  " + "  ".join(
                    f"{n} {k.removeprefix('prompt_')}" for k, n in limits.items()))
    extra = "  Extra" if any("extra_evidence" in group for group in report["groups"].values()) else ""
    tokens = "  Tokens" if "token_method" in report else ""
    lines.append(f"Check          TP  FP  FN  TN  Incomplete{extra}   Bytes{tokens}")
    for name, group in report["groups"].items():
        lines.extend(_text_group(name, group, comparison))
        if "evidence" in report and "prompt_bytes" in group:
            lines.extend(_preview_lines(report["evidence"], name.removeprefix("prompt_")))
        if "pair_costs" in report:
            lines.extend(purple_costs.text_rows(report, name))
    lines.extend(budget_notes(report))
    if report["replay"]:
        lines.extend(["Replay with full evidence", *report["replay"].values()])
    return "\n".join(lines)


def _text_group(name, group, comparison):
    counts = "".join(f"{group[k]:4}" for k in ("tp", "fp", "fn", "tn"))
    row = f"{name:<13}{counts}"
    if "prompt_bytes" in group:
        row += f"{len(group['incomplete_evidence']):12}"
        if "extra_evidence" in group:
            row += f"{len(group['extra_evidence']):7}"
        row += f"{group['prompt_bytes']:8}"
        if "prompt_tokens" in group:
            row += f"{group['prompt_tokens']:8}"
    yield row
    for key, label in SIGNALS.items():
        if group.get(key):
            yield f"  {label}  {', '.join(group[key])}"
    for change, signals in comparison.get("changes", {}).get(name, {}).items():
        action = "Fixed" if change == "recoveries" else "New"
        for key, ids in signals.items():
            yield f"  {action} {SIGNALS[key]}  {', '.join(ids)}"
    if delta := comparison.get("cost_delta", {}).get(name):
        yield "  change  " + "  ".join(f"{n:+} {k.removeprefix('prompt_')}" for k, n in delta.items())
    if exceeded := comparison.get("exceeded", {}).get(name):
        yield "  Over limit  " + ", ".join(k.removeprefix("prompt_") for k in exceeded)


def _ranges(numbers):
    # Consecutive line numbers have the same difference from their position.
    runs = []
    for _, items in groupby(enumerate(sorted(set(numbers))), key=lambda entry: entry[1] - entry[0]):
        group = [n for _, n in items]
        runs.append(str(group[0]) if len(group) == 1 else f"{group[0]}-{group[-1]}")
    return ",".join(runs)


def _locations(paths):
    return "  ".join(f"{path} (full)" if numbers is None else f"{path}:{_ranges(numbers)}"
                     for path, numbers in paths.items())


def preview_rows(evidence, budget):
    """Keep cost and line ranges identical in each presentation."""
    for role, control in evidence["controls"].items():
        view = control["previews"][budget]
        cost = f"{view['prompt_bytes']} bytes"
        if "prompt_tokens" in view:
            cost += f"  {view['prompt_tokens']} tokens"
        locations = _locations(view["selected_lines"])
        notes = []
        for key, label in (("missing_lines", "Missing"), ("extra_lines", "Unnecessary")):
            paths = {}
            for path, n in view.get(key, ()):
                paths.setdefault(path, []).append(n)
            if paths:
                notes.append((label, _locations(paths)))
        yield role, cost, locations, notes


def _preview_lines(evidence, budget):
    for role, cost, locations, notes in preview_rows(evidence, budget):
        yield f"  {role}  {cost}  {locations}"
        for label, paths in notes:
            yield f"    {label}  {paths}"
