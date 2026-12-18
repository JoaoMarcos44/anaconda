"""Offline red/blue exercises for Python context selection. All fixture text is static."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from . import purple_costs, purple_reference
from .conversation import ChatSettings, Conversation, GitScope
from .experiment_calls import call_destinations, line_selected
from .experiment_data import fixture_repository
from .integrity import digest
from .paired_controls import score_controls
from .purple_reference import PROTOCOL as PROTOCOL, QUERIES as _QUERIES
from .purple_report import format_text as format_text
from .purple_scenarios import (
    CALLER as _CALLER, TARGET as _TARGET, Scenario as _Scenario, scenarios_for, select_scenarios,
)
from .snapshot import inventory

_BUDGETS = (2400, 3050, 5400)


def catalog(suite="core") -> dict:
    scenarios = scenarios_for(suite)
    return {
        "protocol": PROTOCOL, "prerequisites": ["Git", "Anaconda"],
        "cleanup": "Temporary repositories and profiles are removed after the exercise.",
        "scenarios": {k: {"red": v.red, "blue": v.blue} for k, v in scenarios.items()},
    }


def _observe(folder, scenario: _Scenario, source, settings, counter, *, extras=None):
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
    for config in settings:
        budget = config.budget
        view = Conversation().preview(scenario.question, config, GitScope(repo, ".", folder / "profile"),
                                      count_tokens=counter)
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


def _measure(folder, scenarios, budgets, counter):
    """Use distinct repositories for both variants, reusing each commit across budgets."""
    settings = [ChatSettings(budget=n) for n in budgets]
    measured, manifest = {}, {}
    for i, (name, scenario) in enumerate(scenarios.items()):
        controls = {
            "positive": _observe(folder / str(i * 2), scenario, scenario.positive, settings, counter),
            "negative": _observe(folder / str(i * 2 + 1), scenario, scenario.negative, settings, counter,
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
    changes = purple_reference.budget_changes(results, budgets)
    replay = purple_reference.replay(results, suite, budgets, counter is not None, breakdown)
    report = {
        "protocol": PROTOCOL, "mode": "offline_context", "synthetic": True, "model_calls": 0,
        "inputs_sha256": fingerprint,
        "scenarios": list(scenarios), "budgets": budgets, "groups": results, "budget_changes": changes,
        "status": "failed" if replay else "passed", "replay": replay,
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


def run(scenario=None, budgets=None, count_tokens=False, baseline: Path | None = None, *, suite="core",
        max_byte_growth=None, max_token_growth=None, breakdown=False,
        max_pair_byte_growth=None, max_pair_token_growth=None, baseline_sha256=None):
    limits = purple_costs.limits(max_byte_growth, max_token_growth, baseline)
    pairs = purple_costs.limits(max_pair_byte_growth, max_pair_token_growth, baseline, pair=True)
    breakdown = breakdown or bool(pairs)
    scenarios = select_scenarios(suite, scenario)
    budgets = sorted(_BUDGETS if budgets is None else budgets)
    if not 1 <= len(budgets) <= 8 or len(set(budgets)) != len(budgets):
        raise ValueError("Use de um a oito orçamentos distintos.")
    previous = purple_reference.read(baseline, baseline_sha256)
    counter = method = None
    needs_tokens = max_token_growth is not None or max_pair_token_growth is not None
    if count_tokens or needs_tokens:
        from .experiment_tokens import token_counter

        counter, method = token_counter()
        if needs_tokens and method == "bytes/4":
            prefix = "--max-pair" if max_pair_token_growth is not None else "--max"
            raise ValueError(f"{prefix}-token-growth exige contagem local de tokens. Use {prefix}-byte-growth para bytes.")
    if previous is not None:
        purple_reference.validate(previous, suite, scenarios, budgets, method, breakdown)
    with TemporaryDirectory(prefix="anaconda-purple-") as tmp:
        report = _evaluate(Path(tmp), suite, scenarios, budgets, counter, method, breakdown)
    if previous is not None:
        report["comparison"] = purple_reference.compare(previous, report)
        purple_costs.check_growth(report, limits, pairs)
    report["report_sha256"] = digest(report)
    return report
