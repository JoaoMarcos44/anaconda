"""CLI controls for repeated, private RSI measurements."""
from contextlib import nullcontext
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, i18n, profile_cli, rsi, rsi_cli
from tests.test_rsi import CASE_SECRET, ab, environment
from tests.test_rsi_baseline import accepted, arguments, baseline
from tests.test_rsi_focus import planning
from tests.test_rsi_local_case_details import (
    EXPECTED, _assert_private, _command, improved_details, local_details,
)
from tests.test_rsi_local_preview import PRODUCTION_DIFF


PRIVATE = "synthetic-private-measurement"


COMMANDS = [
    ("en", "baseline", "--measurements", ("--repo", "repo", "--dev-set", "dev")),
    ("pt", "base", "--medicoes", ("--repo", "repo", "--dev-set", "dev")),
    ("en", "evaluate-diff", "--measurements",
     ("--repo", "repo", "--dev-set", "dev", "--scope", ".", "--diff-file", "patch")),
    ("pt", "avaliar-diff", "--medicoes",
     ("--repo", "repo", "--dev-set", "dev", "--scope", ".", "--diff-file", "patch")),
    ("en", "cycle", "--measurements", ()),
    ("pt", "ciclo", "--medicoes", ()),
]


@pytest.mark.parametrize("language,action,flag,required", COMMANDS)
@pytest.mark.parametrize("value", [None, "1", "2", "3", "4", "5"])
def test_measurement_count_defaults_to_one_and_accepts_decimal_range(language, action, flag, required, value):
    options = [] if value is None else [flag, value]
    with i18n.using(language):
        args = rsi_cli.parse_args([action, *required, *options], max_output=10, usd_per_mtok=1)
    assert type(args.measurements) is int
    assert args.measurements == (1 if value is None else int(value))


@pytest.mark.parametrize("language,action,flag,required", COMMANDS)
@pytest.mark.parametrize("value", ["0", "6", "100", "-1", "+1", "1.0", "2e0", " 2", "abc"])
def test_invalid_measurement_count_stops_at_cli_parsing(
    monkeypatch, capsys, language, action, flag, required, value,
):
    blocked = Mock(side_effect=AssertionError("invalid measurement count reached execution"))
    monkeypatch.setattr(rsi, "evaluate_with_ab", blocked)
    monkeypatch.setattr(rsi, "execute_cycle", blocked)
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", blocked)
    monkeypatch.setattr(profile_cli, "unlocked", blocked)
    with i18n.using(language), pytest.raises(SystemExit) as caught:
        cli.main(["rsi", action, *required, f"{flag}={value}"])
    capsys.readouterr()
    assert caught.value.code == 2
    blocked.assert_not_called()


@pytest.mark.parametrize("language,action,flag,count", [
    ("en", "evaluate-diff", "--measurements", 2),
    ("pt", "avaliar-diff", "--medicoes", 5),
])
def test_local_preview_reports_measurements_without_execution(
    environment, tmp_path, monkeypatch, capsys, language, action, flag, count,
):
    repo, dev, profile = environment
    diff = tmp_path / "candidate.diff"
    diff.write_bytes(PRODUCTION_DIFF.encode("utf-8"))
    blocked = Mock(side_effect=AssertionError("preview must not evaluate or contact a provider"))
    monkeypatch.setattr(rsi, "evaluate_with_ab", blocked)
    monkeypatch.setattr(rsi, "execute_cycle", blocked)
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    monkeypatch.setattr(rsi, "implementation_generator", blocked)
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", blocked)
    with i18n.using(language):
        code = cli.main(_command(repo, dev, profile, diff, action, "--preview", flag, str(count)))
    out, err = capsys.readouterr()
    assert code == 0
    report = json.loads(out)
    assert report["status"] == "preview" and report["measurements"] == count
    assert report["provider_calls"] == 0
    assert CASE_SECRET not in out + err
    blocked.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("language,action,flag,count", [
    ("en", "cycle", "--measurements", 2),
    ("pt", "ciclo", "--medicoes", 5),
])
def test_cycle_preview_reports_measurements_without_execution(
    planning, monkeypatch, capsys, language, action, flag, count,
):
    repo, profile, prepare, _ = planning
    evaluate = Mock(side_effect=AssertionError("preview must not evaluate"))
    generator = Mock(side_effect=AssertionError("preview must not start a provider"))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "implementation_generator", generator)
    with i18n.using(language):
        code = cli.main(["rsi", action, "--repo", str(repo), "--scope", "pkg",
                         "--ledger-dir", str(profile), "--preview", "--format", "json", flag, str(count)])
    out, err = capsys.readouterr()
    assert code == 0 and not err
    report = json.loads(out)
    assert report["status"] == "preview" and report["measurements"] == count
    prepare.assert_called_once()
    evaluate.assert_not_called()
    generator.assert_not_called()
    rsi.implementation.send.assert_not_called()
    rsi.execute_cycle.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("language,action,flag", [
    ("en", "cycle", "--measurements"), ("pt", "ciclo", "--medicoes"),
])
def test_authorized_cycle_passes_measurement_count_to_execution(
    planning, tmp_path, monkeypatch, capsys, language, action, flag,
):
    repo, profile, _, _ = planning
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "case.txt").write_text("synthetic", encoding="utf-8")
    rsi.seal_dataset(dev)
    base = rsi.Metrics.from_ab(ab(5, 0.8, 0.5, 1000))
    execution = Mock(return_value=rsi.Report(base, (), "max_ciclos", 0, 0.0))
    monkeypatch.setattr(rsi, "execute_cycle", execution)
    monkeypatch.setattr(rsi, "implementation_generator", Mock(return_value=Mock()))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", Mock(return_value="RSI"))
    with i18n.using(language):
        code = cli.main(["rsi", action, "--authorized", "--repo", str(repo), "--dev-set", str(dev),
                         "--scope", "pkg", "--ledger-dir", str(profile), flag, "3"])
    capsys.readouterr()
    assert code == 0
    execution.assert_called_once()
    assert execution.call_args.kwargs["measurements"] == 3
    rsi.implementation.send.assert_not_called()


@pytest.mark.parametrize("language,action,option,count", [
    ("en", "baseline", (), 1),
    ("pt", "base", ("--medicoes", "1"), 1),
    ("en", "baseline", ("--measurements", "2"), 2),
    ("pt", "base", ("--medicoes", "5"), 5),
])
def test_stable_baseline_runs_requested_measurements_and_reports_them(
    baseline, monkeypatch, capsys, language, action, option, count,
):
    repo, dev = baseline.repo, baseline.dev
    evaluate = Mock(wraps=baseline.fake.evaluate)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "with_worktree", lambda root, _commit: nullcontext(root))
    accepted(monkeypatch, repo)
    with i18n.using(language):
        code = rsi.main_cli(arguments(repo, dev, action, "--deadline", "60", *option))
    out, err = capsys.readouterr()
    assert code == 0
    report = json.loads(out)
    assert report["status"] == "measured"
    assert report.get("measurements", 1) == count
    assert report["metrics"] == rsi.Metrics.from_ab(ab(5, 0.8, 0.5, 1000)).to_record()
    assert evaluate.call_count == count
    assert CASE_SECRET not in out + err
    baseline.unexpected.assert_not_called()
    assert not baseline.profile.exists()


@pytest.mark.parametrize("language,action,flag", [
    ("en", "baseline", "--measurements"), ("pt", "base", "--medicoes"),
])
def test_unstable_baseline_returns_safe_reason_without_private_data(
    baseline, monkeypatch, capsys, language, action, flag,
):
    first = ab(5, 0.8, 0.5, 1000)
    first["casos"][0]["defeito"] = PRIVATE
    second = deepcopy(first)
    second["casos"][0]["bracos"]["anaconda"]["precisao_relevantes"] = 0.25
    second["casos"][1]["bracos"]["anaconda"]["precisao_relevantes"] = 0.75
    assert first["agregados"] == second["agregados"]
    evaluate = Mock(side_effect=[first, second])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "with_worktree", lambda root, _commit: nullcontext(root))
    accepted(monkeypatch, baseline.repo)
    with i18n.using(language):
        code = rsi.main_cli(arguments(baseline.repo, baseline.dev, action, flag, "2"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "failed"
    assert report["reason"] == "unstable_measurement"
    assert "case_details" not in report
    assert CASE_SECRET not in out + err and PRIVATE not in out + err
    assert evaluate.call_count == 2
    baseline.unexpected.assert_not_called()
    assert not baseline.profile.exists()


@pytest.mark.parametrize("language,action,flag,show", [
    ("en", "evaluate-diff", "--measurements", "--show-cases"),
    ("pt", "avaliar-diff", "--medicoes", "--mostrar-casos"),
])
def test_reordered_repetitions_preserve_the_single_baseline_candidate_comparison(
    improved_details, capsys, language, action, flag, show,
):
    trial = improved_details
    base = deepcopy(trial.baseline)
    candidate = deepcopy(trial.candidate)
    base_reordered, candidate_reordered = deepcopy(base), deepcopy(candidate)
    base_reordered["casos"].reverse()
    candidate_reordered["casos"].reverse()
    trial.evaluate.side_effect = [base, base_reordered, deepcopy(base),
                                  candidate, candidate_reordered, deepcopy(candidate)]
    with i18n.using(language):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                                 action, show, "100", flag, "3"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 0 and report["status"] == "validated"
    assert report["case_details"] == [EXPECTED[line] for line in (2, 3, 6, 12)]
    assert report["baseline"] == rsi.Metrics.from_ab(base).to_record()
    assert report["candidate"] == rsi.Metrics.from_ab(candidate).to_record()
    assert trial.evaluate.call_count == 6
    _assert_private(trial, out + err)


@pytest.mark.parametrize("language,action,flag,show", [
    ("en", "evaluate-diff", "--measurements", "--show-cases"),
    ("pt", "avaliar-diff", "--medicoes", "--mostrar-casos"),
])
def test_unstable_local_baseline_exposes_no_case_details(
    local_details, capsys, language, action, flag, show,
):
    trial = local_details
    first, second = deepcopy(trial.baseline), deepcopy(trial.baseline)
    rows = {row["id"]: row["bracos"]["anaconda"] for row in second["casos"]}
    left, right = rows["private-case-three"], rows["private-case-four"]
    left["bytes"], right["bytes"] = right["bytes"], left["bytes"]
    assert first["agregados"] == second["agregados"]
    trial.evaluate.side_effect = [first, second]
    with i18n.using(language):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                                 action, show, "100", flag, "2"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "failed"
    assert report["reason"] == "unstable_measurement" and "case_details" not in report
    assert trial.evaluate.call_count == 2
    rsi._test_candidate.assert_not_called()
    rsi._apply_checked.assert_not_called()
    _assert_private(trial, out + err)


@pytest.mark.parametrize("language,action,flag,show", [
    ("en", "evaluate-diff", "--measurements", "--show-cases"),
    ("pt", "avaliar-diff", "--medicoes", "--mostrar-casos"),
])
def test_unstable_local_candidate_never_shows_a_partial_comparison(
    improved_details, capsys, language, action, flag, show,
):
    trial = improved_details
    base = deepcopy(trial.baseline)
    first, second = deepcopy(trial.candidate), deepcopy(trial.candidate)
    rows = {row["id"]: row["bracos"]["anaconda"] for row in second["casos"]}
    left, right = rows["private-case-three"], rows["private-case-four"]
    left["bytes"], right["bytes"] = right["bytes"], left["bytes"]
    assert first["casos"] != second["casos"] and first["agregados"] == second["agregados"]
    trial.evaluate.side_effect = [base, deepcopy(base), first, second]
    with i18n.using(language):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                                 action, show, "100", flag, "2"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected"
    assert report["reason"] == "unstable_measurement" and report["stop"] == "medicao_instavel"
    assert report["measurements"] == 2 and report["baseline"] == rsi.Metrics.from_ab(base).to_record()
    assert "case_details" not in report and report["candidate"] is report["case_changes"] is None
    assert trial.evaluate.call_count == 4
    rsi._test_candidate.assert_called_once()
    _assert_private(trial, out + err)
