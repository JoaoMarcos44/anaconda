"""Offline red/blue exercises for Python context selection. All fixture text is static."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from . import purple_costs
from .conversation import ChatSettings, Conversation, GitScope
from .experiment_calls import call_destinations, line_selected
from .experiment_data import fixture_repository
from .integrity import digest
from .local_tools import _read_json
from .paired_controls import score_controls
from .purple_scenarios import CALLER as _CALLER, TARGET as _TARGET, Scenario as _Scenario, scenarios_for
from .snapshot import inventory

PROTOCOL = "anaconda-python-purple-v1"
_QUERIES = {"search": "checkout", "calls": "calls:checkout", "callers": "callers:total"}
_BUDGETS = (2400, 3050, 5400)


def catalog(suite="core") -> dict:
    scenarios = scenarios_for(suite)
    return {
        "protocol": PROTOCOL, "prerequisites": ["Git", "Anaconda"],
        "cleanup": "Temporary repositories and profiles are removed after the exercise.",
        "scenarios": {k: {"red": v.red, "blue": v.blue} for k, v in scenarios.items()},
    }


def _observe(folder, scenario: _Scenario, source, budgets, counter, *, extras=None):
    """Run the same read-only probes on each control, without seeing its expected outcome."""
    files = {
        _TARGET: "def total(): return 17\n", "shop/other.py": "def total(): return 99\n",
        _CALLER: source, **dict(scenario.extras if extras is None else extras),
    }
    line, = (i for i, text in enumerate(source.splitlines(), 1) if scenario.anchor in text)
    folder.mkdir()
    repo = folder / "repo"
    commit = fixture_repository(repo, files, PROTOCOL + " [skip ci]")
    destinations = call_destinations(inventory(repo, "."), commit, len(files), _CALLER, line, _QUERIES)
    previews = {}
    required = ((_CALLER, 1), *scenario.proof)
    for budget in budgets:
        view = Conversation().preview(scenario.question, ChatSettings(budget=budget),
                                      GitScope(repo, ".", folder / "profile"), count_tokens=counter)
        selected = dict(view.lines_by_path)
        if view.commit != commit or not line_selected(selected, _TARGET, 1) or view.prompt_bytes > budget:
            raise ValueError("Medição inconclusiva por falta de cobertura da definição.")
        visible = line_selected(selected, _CALLER, line)
        row = {
            "selected_lines": selected, "prompt_bytes": view.prompt_bytes, "caller": visible,
            "missing_lines": [(p, n) for p, n in required if visible and not line_selected(selected, p, n)],
        }
        if scenario.excluded:
            row["extra_lines"] = [(p, n) for p, n in scenario.excluded if visible and line_selected(selected, p, n)]
        if counter:
            row["prompt_tokens"] = view.prompt_tokens
        previews[str(budget)] = row
    return {
        "commit": commit, "caller_line": line, "call": source.splitlines()[line - 1].strip(),
        "required_lines": [{"path": p, "line": n, "text": files[p].splitlines()[n - 1]} for p, n in required],
        "destinations": destinations, "previews": previews,
    }


_SIGNALS = {
    "missed": "missed calls", "false_positives": "false positives", "incomplete_evidence": "incomplete evidence",
    "extra_evidence": "unnecessary lines",
}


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
        if "pair_costs" in report:
            lines.extend(purple_costs.text_rows(report, name))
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
    for key, label in _SIGNALS.items():
        if group.get(key):
            yield f"  {label}  {', '.join(group[key])}"
    for change, signals in comparison.get("changes", {}).get(name, {}).items():
        action = "Fixed" if change == "recoveries" else "New"
        for key, ids in signals.items():
            yield f"  {action} {_SIGNALS[key]}  {', '.join(ids)}"
    if delta := comparison.get("cost_delta", {}).get(name):
        yield "  change  " + "  ".join(f"{n:+} {k.removeprefix('prompt_')}" for k, n in delta.items())
    if exceeded := comparison.get("exceeded", {}).get(name):
        yield "  Over limit  " + ", ".join(k.removeprefix("prompt_") for k in exceeded)


def _changes(before, after):
    """Compare individual scenario IDs. Equal totals can hide a lost and a recovered case."""
    changes = {}
    for key, current, other in (("regressions", after, before), ("recoveries", before, after)):
        diff = {}
        for signal in _SIGNALS:
            ids = set(current.get(signal, ())) - set(other.get(signal, ()))
            if signal in ("incomplete_evidence", "extra_evidence"):
                # A missing caller makes its supporting lines impossible to assess.
                ids.difference_update(other["missed"])
            if ids:
                diff[signal] = sorted(ids)
        if diff:
            changes[key] = diff
    return changes


def _measure(folder, scenarios, budgets, counter):
    """Use distinct repositories for both variants, reusing each commit across budgets."""
    measured, manifest = {}, {}
    for i, (name, scenario) in enumerate(scenarios.items()):
        controls = {
            "positive": _observe(folder / str(i * 2), scenario, scenario.positive, budgets, counter),
            "negative": _observe(folder / str(i * 2 + 1), scenario, scenario.negative, budgets, counter,
                                 extras=scenario.negative_extras),
        }
        measured[name] = controls
        manifest[name] = {"question": scenario.question, "proof": scenario.proof,
                          "controls": {k: (v["commit"], v["caller_line"]) for k, v in controls.items()}}
        if scenario.excluded:
            manifest[name]["excluded"] = scenario.excluded
    return measured, digest({"queries": _QUERIES, "scenarios": manifest, "target": [_TARGET, 1]})


def _score(measured, costs):
    expected, pairs = {}, {}
    groups = {name: {} for name in _QUERIES}
    groups.update({name: {} for name in costs})
    incomplete = {name: set() for name in costs}
    extra = {}
    for name, controls in measured.items():
        pairs[name] = {"finding": "caller"}
        for role, observed in controls.items():
            key = f"{name}_{role}"
            pairs[name][role] = key
            expected[key] = {"caller"} if role == "positive" else set()
            for group, destinations in observed["destinations"].items():
                groups[group][key] = {"caller"} if (_TARGET, 1) in destinations else set()
            for budget, preview in observed["previews"].items():
                group = "prompt_" + budget
                groups[group][key] = {"caller"} if preview["caller"] else set()
                if role == "positive":
                    if preview["missing_lines"]:
                        incomplete[group].add(name)
                    if "extra_lines" in preview:
                        flagged = extra.setdefault(group, [])
                        if preview["extra_lines"]:
                            flagged.append(name)
    scored = score_controls({"pairs": pairs}, expected, groups)
    metrics = ("tp", "tn", "fp", "fn", "precision", "recall", "missed", "false_positives")
    results = {name: {k: row[k] for k in metrics} for name, row in scored.items()}
    for name, rows in costs.items():
        results[name].update(purple_costs.totals(rows), incomplete_evidence=sorted(incomplete[name]))
        if name in extra:
            results[name]["extra_evidence"] = sorted(extra[name])
    return results


def _evaluate(folder, suite, scenarios, budgets, counter, method, breakdown):
    measured, fingerprint = _measure(folder, scenarios, budgets, counter)
    costs = purple_costs.by_pair(measured, budgets, counter is not None)
    results = _score(measured, costs)
    changes = []
    for a, b in zip(budgets, budgets[1:]):
        diff = _changes(results[f"prompt_{a}"], results[f"prompt_{b}"])
        if diff:
            changes.append({"from_bytes": a, "to_bytes": b, **diff})
    failing = {k for group in results.values() for field in _SIGNALS for k in group.get(field, ())}
    command = "anaconda-experiment purple-team" + (f" --suite {suite}" if suite != "core" else "")
    options = "".join(f" --budget-bytes {n}" for n in budgets) + (" --count-tokens" if counter else "")
    if breakdown:
        options += " --breakdown"
    report = {
        "protocol": PROTOCOL, "mode": "offline_context", "synthetic": True, "model_calls": 0,
        "inputs_sha256": fingerprint,
        "scenarios": list(scenarios), "budgets": budgets, "groups": results, "budget_changes": changes,
        "status": "failed" if failing else "passed",
        "replay": {k: f"{command} --scenario {k}{options}" for k in sorted(failing)},
    }
    if suite != "core":
        report["suite"] = suite
    if counter:
        report.update(token_method=method, tokens_estimated=method == "bytes/4")
    if breakdown:
        report["pair_costs"] = costs
    if len(scenarios) == 1:
        (name, scenario), = scenarios.items()
        report["evidence"] = {
            "red": scenario.red, "blue": scenario.blue, "question": scenario.question,
            "queries": _QUERIES, "caller_path": _CALLER, "target": [_TARGET, 1], "controls": measured[name],
        }
        if scenario.excluded:
            report["evidence"]["excluded_lines"] = [{"path": p, "line": n} for p, n in scenario.excluded]
    return report


def _reference(path):
    """Check the saved report before running any fixtures."""
    try:
        saved = _read_json(path)
        if not isinstance(saved, dict):
            raise ValueError
        stamp = saved.pop("report_sha256")
        if stamp != digest(saved):
            raise ValueError
        saved["report_sha256"] = stamp
        return saved
    except (KeyError, ValueError, RecursionError, OverflowError):
        raise ValueError("Relatório de referência inválido ou alterado.") from None


def _check_settings(saved, suite, scenarios, budgets, method):
    """Check the run settings before creating temporary repositories."""
    estimated = None if method is None else method == "bytes/4"
    if (saved.get("protocol") != PROTOCOL or saved.get("mode") != "offline_context"
            or saved.get("suite") != (None if suite == "core" else suite)
            or saved.get("scenarios") != list(scenarios) or saved.get("budgets") != budgets
            or saved.get("token_method") != method
            or saved.get("tokens_estimated") is not estimated):
        raise ValueError("Referência incompatível. Confira o protocolo, cenários, orçamentos e método de contagem.")


def _compare(saved, report):
    # The input digest includes the actual fixture commits and cannot be checked in advance.
    groups = saved.get("groups")
    if (saved.get("inputs_sha256") != report["inputs_sha256"] or not isinstance(groups, dict)
            or groups.keys() != report["groups"].keys()):
        raise ValueError("Referência incompatível. Confira as entradas e os grupos de comparação.")

    changes, delta = {}, {}
    for name, current in report["groups"].items():
        prior = groups[name]
        if not isinstance(prior, dict) or prior.keys() != current.keys():
            raise ValueError("Grupo de referência inválido.")
        for key in _SIGNALS:
            ids = prior.get(key, [])
            if (not isinstance(ids, list) or any(i not in report["scenarios"] for i in ids)
                    or sorted(set(ids)) != ids):
                raise ValueError("Controles de referência inválidos.")
        if diff := _changes(prior, current):
            changes[name] = diff
        for metric in ("prompt_bytes", "prompt_tokens"):
            if metric in current:
                if type(prior[metric]) is not int or prior[metric] < 0:
                    raise ValueError("Custo de referência inválido.")
                delta.setdefault(name, {})[metric] = current[metric] - prior[metric]
    comparison = {"baseline_sha256": saved["report_sha256"], "changes": changes, "cost_delta": delta}
    if "pair_costs" in report:
        comparison["pair_cost_delta"] = purple_costs.changes(saved["pair_costs"], report["pair_costs"])
    return comparison


def run(scenario=None, budgets=None, count_tokens=False, baseline: Path | None = None, *, suite="core",
        max_byte_growth=None, max_token_growth=None, breakdown=False,
        max_pair_byte_growth=None, max_pair_token_growth=None):
    limits = purple_costs.limits(max_byte_growth, max_token_growth, baseline)
    pairs = purple_costs.limits(max_pair_byte_growth, max_pair_token_growth, baseline, pair=True)
    breakdown = breakdown or bool(pairs)
    scenarios = scenarios_for(suite)
    if scenario is not None:
        if scenario not in scenarios:
            raise ValueError(f"Cenário desconhecido. Consulte purple-team --suite {suite} --list.")
        scenarios = {scenario: scenarios[scenario]}
    budgets = sorted(_BUDGETS if budgets is None else budgets)
    if not 1 <= len(budgets) <= 8 or len(set(budgets)) != len(budgets):
        raise ValueError("Use de um a oito orçamentos distintos.")
    previous = _reference(baseline) if baseline is not None else None
    counter = method = None
    needs_tokens = max_token_growth is not None or max_pair_token_growth is not None
    if count_tokens or needs_tokens:
        from .experiment_tokens import token_counter

        counter, method = token_counter()
        if needs_tokens and method == "bytes/4":
            prefix = "--max-pair" if max_pair_token_growth is not None else "--max"
            raise ValueError(f"{prefix}-token-growth exige contagem local de tokens. Use {prefix}-byte-growth para bytes.")
    if previous is not None:
        _check_settings(previous, suite, scenarios, budgets, method)
        if breakdown or "pair_costs" in previous:
            purple_costs.check_reference(previous, budgets, scenarios, counter is not None)
    with TemporaryDirectory(prefix="anaconda-purple-") as tmp:
        report = _evaluate(Path(tmp), suite, scenarios, budgets, counter, method, breakdown)
    if previous is not None:
        report["comparison"] = _compare(previous, report)
        purple_costs.check_growth(report, limits, pairs)
    report["report_sha256"] = digest(report)
    return report
