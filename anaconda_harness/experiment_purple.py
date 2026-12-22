"""Offline red/blue exercises for Python context selection. All fixture text is static."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from . import purple_costs, purple_reference
from .conversation import ChatSettings, Conversation, GitScope, source_budget
from .experiment_calls import call_destinations
from .experiment_data import fixture_repository
from .integrity import digest
from .paired_controls import score_controls
from .purple_evidence import Control, fingerprint, observations
from .purple_reference import PROTOCOL as PROTOCOL, QUERIES as _QUERIES
from .purple_report import format_text as format_text
from .purple_scenarios import (
    CALLER as _CALLER, TARGET as _TARGET, scenarios_for, select_scenarios,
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


def _observe(folder, control, settings, counter):
    """Run the same read-only probes on each control, without seeing its expected outcome."""
    folder.mkdir()
    repo = folder / "repo"
    commit = fixture_repository(repo, control.files, PROTOCOL + " [skip ci]")
    destinations = call_destinations(inventory(repo, "."), commit, len(control.files), _CALLER, control.line, _QUERIES)
    previews = {}
    for config in settings:
        view = Conversation().preview(control.scenario.question, config, GitScope(repo, ".", folder / "profile"),
                                      count_tokens=counter)
        if view.commit != commit:
            raise ValueError("Medição inconclusiva por divergência do commit.")
        previews[str(config.budget)] = control.preview(dict(view.lines_by_path), config.budget, view.prompt_bytes,
                                                        view.prompt_tokens if counter else None)
    return control.observation(commit, destinations, previews)


def _settings(scenarios, budgets):
    """Reject impossible budgets before initializing a counter or creating synthetic repositories."""
    settings = [ChatSettings(budget=n) for n in budgets]
    for name, case in scenarios.items():
        if source_budget(settings[0], case.question) <= 0:
            raise ValueError(f"O orçamento de {budgets[0]} bytes não deixa espaço para o código em {name}.")
    return settings


def _measure(folder, scenarios, settings, counter):
    """Use distinct repositories for both variants, reusing each commit across budgets."""
    measured = {}
    for i, (name, scenario) in enumerate(scenarios.items()):
        measured[name] = {
            role: _observe(folder / str(i * 2 + j), Control.create(scenario, role), settings, counter)
            for j, role in enumerate(("positive", "negative"))
        }
    return measured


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


def _summarize(measured, suite, scenarios, budgets, method, breakdown, *, keep_evidence=False):
    costs = purple_costs.by_pair(measured, budgets, method is not None)
    results = _score(measured, costs)
    changes = purple_reference.budget_changes(results, budgets)
    replay = purple_reference.replay(results, suite, budgets, method is not None, breakdown)
    report = {
        "protocol": PROTOCOL, "mode": "offline_context", "synthetic": True, "model_calls": 0,
        "inputs_sha256": fingerprint(scenarios, measured),
        "scenarios": list(scenarios), "budgets": budgets, "groups": results, "budget_changes": changes,
        "status": "failed" if replay else "passed", "replay": replay,
    }
    if suite != "core":
        report["suite"] = suite
    if method is not None:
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
    elif keep_evidence:
        report["observations"] = observations(scenarios, measured)
    return report


def _check_evidence(report, suite, scenarios, budgets, method):
    """Rebuild every recorded pair before accepting the report or extracting any one pair."""
    multiple = len(scenarios) > 1
    if multiple and "observations" not in report:
        return None
    try:
        if multiple:
            controls = report["observations"]["controls"]
        else:
            controls = {next(iter(scenarios)): report["evidence"]["controls"]}
        measured = {}
        for name, scenario in scenarios.items():
            measured[name] = {
                role: Control.create(scenario, role).restore(controls[name][role], budgets, method is not None)
                for role in ("positive", "negative")
            }
        rebuilt = _summarize(measured, suite, scenarios, budgets, method, "pair_costs" in report,
                             keep_evidence=multiple)
        if "comparison" in report:
            # A prior cost limit can change the status without changing the raw observations.
            rebuilt.update(comparison=report["comparison"], status=report["status"])
        if digest(rebuilt) != report["report_sha256"]:
            raise ValueError
        return measured
    except (KeyError, TypeError, ValueError, IndexError):
        raise ValueError("Evidência incompatível com os controles do relatório salvo.") from None


def _repeat_counter(method):
    """A different vocabulary would make the new measurement incomparable."""
    if method is None:
        return None
    from .experiment_tokens import estimate_tokens, token_counter

    if method == "bytes/4":
        return estimate_tokens
    counter, actual = token_counter()
    if actual != method:
        raise ValueError("--repeat exige tiktoken e o vocabulário cl100k_base no cache local para repetir esta contagem.")
    return counter


def _restore_selection(saved, source, breakdown, *, failed_only=False, selected=None):
    """Validate all original controls before focusing on any subset. Never run saved command text."""
    suite, scenarios, budgets, method = purple_reference.settings(
        saved, breakdown and source != "--repeat", source=source,
    )
    measured = _check_evidence(saved, suite, scenarios, budgets, method)
    if failed_only:
        selected = purple_reference.failed_scenarios(saved["groups"])
        if not selected:
            raise ValueError("Nenhum cenário com falha. Remova --failed-only para incluir todos.")
    if selected is not None:
        if any(not isinstance(name, str) or name not in scenarios for name in selected):
            raise ValueError(f"Cenário da seleção ausente em {source}.")
        if measured is None and source != "--repeat":
            raise ValueError(f"{source} sem linhas por par. Gere uma nova medição com --keep-evidence.")
        scenarios = select_scenarios(suite, selected)
    if measured is not None and list(scenarios) != saved["scenarios"]:
        # Rebuild the subset with its own totals and input digest from the original observations.
        subset = {name: measured[name] for name in scenarios}
        saved = _summarize(subset, suite, scenarios, budgets, method, "pair_costs" in saved, keep_evidence=True)
        saved["report_sha256"] = digest(saved)
    return suite, scenarios, budgets, method, saved


def run(scenario=None, budgets=None, count_tokens=False, baseline: Path | None = None, *, suite=None,
        max_byte_growth=None, max_token_growth=None, breakdown=False,
        max_pair_byte_growth=None, max_pair_token_growth=None, baseline_sha256=None,
        from_report: Path | None = None, report_sha256=None, repeat: Path | None = None, failed_only=False,
        keep_evidence=False, inspect=None):
    limits = purple_costs.limits(max_byte_growth, max_token_growth, baseline)
    pairs = purple_costs.limits(max_pair_byte_growth, max_pair_token_growth, baseline, pair=True)
    breakdown = breakdown or bool(pairs)
    needs_tokens = max_token_growth is not None or max_pair_token_growth is not None
    if failed_only and repeat is None and from_report is None:
        raise ValueError("--failed-only exige --repeat ou --from-report.")
    if failed_only and inspect is not None:
        raise ValueError("Escolha --failed-only ou --inspect.")
    if repeat is not None and from_report is not None:
        raise ValueError("Escolha --from-report ou --repeat.")
    if inspect is not None and from_report is None:
        raise ValueError("--inspect exige --from-report.")
    if keep_evidence and (from_report is not None or baseline is not None):
        raise ValueError("--keep-evidence exige uma nova medição sem --baseline ou --from-report.")
    source, path = ("--repeat", repeat) if repeat is not None else ("--from-report", from_report)
    if path is not None and (suite is not None or scenario is not None or budgets is not None or count_tokens):
        raise ValueError(f"{source} já define o conjunto, os cenários, os orçamentos e a contagem de tokens.")
    saved = purple_reference.read(path, report_sha256, source=source)
    previous = purple_reference.read(baseline, baseline_sha256)
    counter = method = report = None
    if saved is not None:
        suite, scenarios, budgets, method, saved = _restore_selection(
            saved, source, breakdown, failed_only=failed_only, selected=[inspect] if inspect is not None else None,
        )
        breakdown = breakdown or "pair_costs" in saved
        keep_evidence = keep_evidence or "observations" in saved
        if from_report is not None:
            report = saved
            report.pop("report_sha256")
    else:
        suite = "core" if suite is None else suite
        scenarios = select_scenarios(suite, scenario)
        budgets = sorted(_BUDGETS if budgets is None else budgets)
        if not 1 <= len(budgets) <= 8 or len(set(budgets)) != len(budgets):
            raise ValueError("Use de um a oito orçamentos distintos.")
    if report is None:
        settings = _settings(scenarios, budgets)
        if repeat is None and (count_tokens or needs_tokens):
            from .experiment_tokens import token_counter

            counter, method = token_counter()
    if needs_tokens and method in (None, "bytes/4"):
        prefix = "--max-pair" if max_pair_token_growth is not None else "--max"
        raise ValueError(f"{prefix}-token-growth exige contagem local de tokens. Use {prefix}-byte-growth para bytes.")
    if previous is not None:
        original_sha256 = previous["report_sha256"]
        # Compare the candidate's IDs, even when the reference failed on different pairs.
        project_baseline = (inspect is not None or failed_only) and previous.get("scenarios") != list(scenarios)
        if project_baseline:
            *_, previous = _restore_selection(previous, "--baseline", breakdown, selected=scenarios)
        purple_reference.validate(previous, suite, scenarios, budgets, method, breakdown)
        if not project_baseline:
            _check_evidence(previous, suite, scenarios, budgets, method)
    if report is None:
        if repeat is not None:
            counter = _repeat_counter(method)
        with TemporaryDirectory(prefix="anaconda-purple-") as tmp:
            measured = _measure(Path(tmp), scenarios, settings, counter)
        report = _summarize(measured, suite, scenarios, budgets, method, breakdown, keep_evidence=keep_evidence)
        # Older aggregate reports lack the individual commits needed for a subset fingerprint.
        if (saved is not None and report["scenarios"] == saved["scenarios"]
                and report["inputs_sha256"] != saved["inputs_sha256"]):
            raise ValueError("As entradas de --repeat mudaram desde a medição salva.")
    if previous is not None:
        report["comparison"] = purple_reference.compare(previous, report, original_sha256=original_sha256)
        purple_costs.check_growth(report, limits, pairs)
    report["report_sha256"] = digest(report)
    return report
