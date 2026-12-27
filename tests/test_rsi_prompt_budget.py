"""The optional A/B prompt budget is explicit, consistent and private."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import profile_cli, rsi, rsi_cases
from anaconda_harness.policy import ScopePolicy
from tests.test_rsi import BASE, CASE_SECRET, ab, environment
from tests.test_rsi_baseline import accepted, arguments, baseline, result
from tests.test_rsi_focus import planning
from tests.test_rsi_local_preview import PRODUCTION_DIFF, preview


MAX_BUDGET = 2**31 - 1
PRIVATE = "synthetic-private-evaluator-budget-data"
MISSING = object()
BAD_MEASURED_BUDGETS = [
    pytest.param(MISSING, id="missing"),
    pytest.param(None, id="null"),
    pytest.param(True, id="boolean-equal-to-one"),
    pytest.param(1.0, id="float-equal-to-one"),
    pytest.param("1", id="string"),
    pytest.param(0, id="zero"),
    pytest.param(2, id="different-integer"),
]


def measurement(complete=5, budget=MISSING, *, total_bytes=BASE["bytes"]):
    data = ab(complete, 0.85 if complete == 6 else BASE["recall"], BASE["precisao"], total_bytes)
    data["private_diagnostic"] = PRIVATE
    if budget is not MISSING:
        data["orcamento_bytes"] = budget
    return data


def assert_evaluator_calls(evaluate, budget, count):
    assert evaluate.call_count == count
    for invocation in evaluate.call_args_list:
        assert len(invocation.args) == 3
        assert invocation.kwargs == ({"budget_bytes": budget} if budget is not None else {})


@pytest.mark.parametrize("action,option,value", [
    ("base", "--budget-bytes", None),
    ("baseline", "--orcamento-bytes", ""),
    ("avaliar-diff", "--budget-bytes", "0"),
    ("evaluate-diff", "--orcamento-bytes", "-1"),
    ("ciclo", "--budget-bytes", "+1"),
    ("cycle", "--orcamento-bytes", "1.0"),
    ("base", "--orcamento-bytes", "1e3"),
    ("baseline", "--budget-bytes", "1_0"),
    ("avaliar-diff", "--orcamento-bytes", " 1"),
    ("evaluate-diff", "--budget-bytes", "1 "),
    ("ciclo", "--orcamento-bytes", "\u0661"),
    ("cycle", "--budget-bytes", "\uff11"),
    ("base", "--budget-bytes", str(2**31)),
    ("baseline", "--orcamento-bytes", "9" * 100),
    ("base", "--budget-bytes", "0" * 10 + "1"),
    ("avaliar-diff", "--budget-bytes", None),
    ("evaluate-diff", "--orcamento-bytes", "0"),
    ("ciclo", "--budget-bytes", str(2**31)),
    ("cycle", "--orcamento-bytes", " 1"),
])
def test_invalid_budget_is_a_usage_error_before_profile_or_execution(tmp_path, monkeypatch, capsys,
                                                                    action, option, value):
    blocked = Mock(side_effect=AssertionError("invalid budget must be rejected first"))
    for obj, name in (
        (rsi, "repository_root"), (rsi, "_verify_dev_set"), (profile_cli, "unlocked"),
        (rsi.implementation, "prepare"), (rsi.implementation, "send"),
        (rsi, "evaluate_with_ab"), (rsi, "execute_cycle"),
        (rsi.prompt_privacy, "read_line"),
    ):
        monkeypatch.setattr(obj, name, blocked)
    repo, dev, profile = (tmp_path / name for name in ("repo", "dev", "profile"))
    args = [action, "--repo", str(repo), "--dev-set", str(dev)]
    if action in ("avaliar-diff", "evaluate-diff"):
        args += ["--scope", ".", "--diff-file", str(tmp_path / "change.diff"), "--ledger-dir", str(profile)]
    elif action in ("ciclo", "cycle"):
        args += ["--scope", ".", "--authorized", "--ledger-dir", str(profile)]
    args += [option] if value is None else [f"{option}={value}"]
    try:
        code = rsi.main_cli(args)
    except SystemExit as exc:
        code = exc.code
    capsys.readouterr()
    assert code == 2
    blocked.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("action,option,budget", [
    ("base", "--orcamento-bytes", 1),
    ("baseline", "--budget-bytes", MAX_BUDGET),
    ("base", "--budget-bytes", 1234),
    ("baseline", "--orcamento-bytes", 1234),
])
@pytest.mark.parametrize("check_cases", [False, True])
def test_baseline_reports_and_passes_requested_budget(baseline, monkeypatch, capsys,
                                                      action, option, budget, check_cases):
    repo, dev = baseline.repo, baseline.dev
    evaluate = Mock(return_value=measurement(budget=budget, total_bytes=10 if budget == 1 else BASE["bytes"]))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    checked = SimpleNamespace(matches=Mock(return_value=True), validate_scores=Mock())
    monkeypatch.setattr(rsi_cases, "inspect_cases", Mock(return_value=checked))
    accepted(monkeypatch, repo)
    extra = [option, str(budget)] + (["--check-cases"] if check_cases else [])
    code = rsi.main_cli(arguments(repo, dev, action, *extra))
    data, _ = result(code, capsys, 0, "measured", private=[CASE_SECRET, PRIVATE])
    assert type(data["budget_bytes"]) is int and data["budget_bytes"] == budget
    assert data["metrics"]["bytes"] == (10 if budget == 1 else BASE["bytes"])
    assert_evaluator_calls(evaluate, budget, 1)
    if check_cases:
        checked.matches.assert_called_once()
        checked.validate_scores.assert_called_once_with(evaluate.return_value)
    baseline.unexpected.assert_not_called()


@pytest.mark.parametrize("returned", BAD_MEASURED_BUDGETS)
def test_baseline_rejects_missing_wrong_or_non_integer_evaluator_budget(baseline, monkeypatch, capsys, returned):
    evaluate = Mock(return_value=measurement(budget=returned, total_bytes=10))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, baseline.repo)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", "--budget-bytes", "1"))
    out, err = capsys.readouterr()
    assert code != 0
    report = json.loads(out)
    assert report["status"] == "failed" and report["reason"] == "budget_mismatch"
    assert "metrics" not in report
    assert CASE_SECRET not in out + err and PRIVATE not in out + err
    assert_evaluator_calls(evaluate, 1, 1)
    baseline.unexpected.assert_not_called()


def test_baseline_without_budget_keeps_legacy_call_and_output(baseline, monkeypatch, capsys):
    def legacy_evaluate(evaluator, worktree, dev_set):
        return measurement(budget=8192)

    evaluate = Mock(side_effect=legacy_evaluate)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, baseline.repo)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "base"))
    data, _ = result(code, capsys, 0, "measured", private=[CASE_SECRET, PRIVATE])
    assert "budget_bytes" not in data
    assert_evaluator_calls(evaluate, None, 1)


@pytest.mark.parametrize("action,option,budget", [
    ("avaliar-diff", "--orcamento-bytes", 1),
    ("evaluate-diff", "--budget-bytes", MAX_BUDGET),
    ("avaliar-diff", "--budget-bytes", 1234),
    ("evaluate-diff", "--orcamento-bytes", 1234),
])
def test_local_preview_reports_budget_without_evaluating(preview, action, option, budget):
    code, captured, _ = preview(PRODUCTION_DIFF.encode(), action=action, extra=(option, str(budget)))
    assert code == 0, captured
    data = json.loads(captured.out)
    assert data["status"] == "preview"
    assert type(data["budget_bytes"]) is int and data["budget_bytes"] == budget


def test_local_preview_without_budget_preserves_output(preview):
    code, captured, _ = preview(PRODUCTION_DIFF.encode())
    assert code == 0 and "budget_bytes" not in json.loads(captured.out)


@pytest.mark.parametrize("action,option,budget", [
    ("ciclo", "--orcamento-bytes", 1),
    ("cycle", "--budget-bytes", MAX_BUDGET),
    ("ciclo", "--budget-bytes", 1234),
    ("cycle", "--orcamento-bytes", 1234),
])
def test_cycle_preview_reports_budget_without_evaluating(planning, capsys, action, option, budget):
    repo, profile, prepare, _ = planning
    code = rsi.main_cli([action, "--repo", str(repo), "--scope", "pkg", "--ledger-dir", str(profile),
                         "--preview", "--format", "json", option, str(budget)])
    captured = capsys.readouterr()
    assert code == 0 and not captured.err
    data = json.loads(captured.out)
    assert data["status"] == "preview"
    assert type(data["budget_bytes"]) is int and data["budget_bytes"] == budget
    prepare.assert_called_once()
    rsi.execute_cycle.assert_not_called()
    rsi.implementation.send.assert_not_called()


def test_cycle_preview_without_budget_preserves_output(planning, capsys):
    repo, profile, _, _ = planning
    code = rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--ledger-dir", str(profile),
                         "--preview", "--format", "json"])
    assert code == 0 and "budget_bytes" not in json.loads(capsys.readouterr().out)


@pytest.fixture
def local_run(environment, monkeypatch, capsys):
    repo, dev, profile = environment
    diff = repo.parent / "candidate.diff"
    diff.write_bytes(PRODUCTION_DIFF.encode("utf-8"))
    read = Mock(return_value="EXECUTAR " + rsi._sha(PRODUCTION_DIFF)[:12])
    suite = Mock(return_value=[])
    send = Mock(side_effect=AssertionError("a local diff must not use a provider"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr(rsi, "_test_candidate", suite)
    monkeypatch.setattr(rsi.implementation, "send", send)

    def run(evaluate, action="evaluate-diff", extra=()):
        monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
        args = [action, "--repo", str(repo), "--dev-set", str(dev), "--scope", ".", "--target", "calc.py",
                "--diff-file", str(diff), "--ledger-dir", str(profile), "--format", "json", *extra]
        code = rsi.main_cli(args)
        out, err = capsys.readouterr()
        assert CASE_SECRET not in out + err and PRIVATE not in out + err
        send.assert_not_called()
        return code, json.loads(out)

    return SimpleNamespace(run=run, suite=suite, read=read)


@pytest.mark.parametrize("action,option", [
    ("avaliar-diff", "--orcamento-bytes"), ("evaluate-diff", "--budget-bytes"),
])
@pytest.mark.parametrize("check_cases", [False, True])
def test_local_result_and_both_measurements_use_same_budget(local_run, monkeypatch, action, option, check_cases):
    checked = SimpleNamespace(matches=Mock(return_value=True), validate_scores=Mock())
    monkeypatch.setattr(rsi_cases, "inspect_cases", Mock(return_value=checked))
    evaluate = Mock(side_effect=[measurement(5, 1234), measurement(6, 1234)])
    extra = [option, "1234"] + (["--check-cases"] if check_cases else [])
    code, data = local_run.run(evaluate, action, extra)
    assert code == 0 and data["status"] == "validated"
    assert type(data["budget_bytes"]) is int and data["budget_bytes"] == 1234
    assert data["baseline"]["completos"] == 5 and data["candidate"]["completos"] == 6
    assert_evaluator_calls(evaluate, 1234, 2)
    local_run.suite.assert_called_once()
    if check_cases:
        assert checked.matches.call_count == 2
        assert checked.validate_scores.call_count == 2
        assert checked.validate_scores.call_args_list == checked.matches.call_args_list


@pytest.mark.parametrize("returned", BAD_MEASURED_BUDGETS)
def test_local_stops_before_candidate_when_baseline_budget_is_invalid(local_run, returned):
    evaluate = Mock(return_value=measurement(budget=returned, total_bytes=10))
    code, data = local_run.run(evaluate, extra=("--budget-bytes", "1"))
    assert code == 1 and data["status"] == "failed" and data["reason"] == "budget_mismatch"
    assert data.get("candidate") is None
    assert_evaluator_calls(evaluate, 1, 1)
    local_run.suite.assert_not_called()


@pytest.mark.parametrize("returned", BAD_MEASURED_BUDGETS)
def test_local_does_not_accept_candidate_with_invalid_budget(local_run, returned):
    evaluate = Mock(side_effect=[measurement(5, 1, total_bytes=10), measurement(6, returned, total_bytes=10)])
    code, data = local_run.run(evaluate, extra=("--orcamento-bytes", "1"))
    assert code == 1 and data["status"] == "rejected" and data["reason"] == "budget_mismatch"
    assert data.get("candidate") is None
    assert_evaluator_calls(evaluate, 1, 2)
    local_run.suite.assert_called_once()


def test_local_without_budget_keeps_legacy_calls_and_output(local_run):
    count = 0

    def legacy_evaluate(evaluator, worktree, dev_set):
        nonlocal count
        count += 1
        return measurement(4 + count, 8192)

    evaluate = Mock(side_effect=legacy_evaluate)
    code, data = local_run.run(evaluate)
    assert code == 0 and data["status"] == "validated" and "budget_bytes" not in data
    assert_evaluator_calls(evaluate, None, 2)


@pytest.mark.parametrize("action,option", [
    ("ciclo", "--orcamento-bytes"), ("cycle", "--budget-bytes"),
])
def test_confirmed_cycle_passes_budget_to_both_measurements(environment, monkeypatch, capsys, action, option):
    repo, dev, profile = environment
    plan = SimpleNamespace(root=repo, commit=rsi._head(repo), targets=("calc.py",), neighbors=(),
                           prompt="synthetic prompt", policy=ScopePolicy(), estimated_tokens=1)
    evaluate = Mock(side_effect=[measurement(5, 1234), measurement(6, 1234)])
    generate = Mock(return_value=rsi.Proposal(PRODUCTION_DIFF, 1, 0.001))
    monkeypatch.setattr(rsi.implementation, "prepare", Mock(return_value=plan))
    monkeypatch.setattr(rsi.implementation, "send", Mock(side_effect=AssertionError("unexpected provider")))
    monkeypatch.setattr(rsi, "implementation_generator", Mock(return_value=generate))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "_test_candidate", Mock(return_value=[]))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", Mock(side_effect=[
        "RSI", "EXECUTAR " + rsi._sha(PRODUCTION_DIFF)[:12],
    ]))
    args = [action, "--repo", str(repo), "--dev-set", str(dev), "--scope", ".", "--target", "calc.py",
            "--ledger-dir", str(profile), "--authorized", "--max-cycles", "1", "--max-output", "2",
            option, "1234"]
    code = rsi.main_cli(args)
    out, err = capsys.readouterr()
    assert code == 0
    assert CASE_SECRET not in out + err and PRIVATE not in out + err
    assert_evaluator_calls(evaluate, 1234, 2)
    generate.assert_called_once()
    rsi.implementation.send.assert_not_called()


@pytest.mark.parametrize("limit", [None, 1, 3200, 2**31 - 1])
def test_budget_reaches_the_frozen_script_after_its_dataset_and_output(tmp_path, limit):
    from tests.test_rsi import _evaluator_fake, _worktree_fake

    dataset = tmp_path / "dados de teste"
    dataset.mkdir()
    (dataset / "example").write_text("fixture", encoding="utf-8")
    evaluator = _evaluator_fake(tmp_path, """
import json
from pathlib import Path
import sys
dataset, output = map(Path, sys.argv[1:3])
assert (dataset / "example").read_text(encoding="utf-8") == "fixture"
output.write_text(json.dumps({"options": sys.argv[3:]}), encoding="utf-8")
""")
    options = {} if limit is None else {"budget_bytes": limit}
    measurement = rsi.evaluate_with_ab(evaluator, _worktree_fake(tmp_path), dataset, **options)
    assert measurement == {"options": [] if limit is None else ["--budget-bytes", str(limit)]}


@pytest.mark.parametrize("limit", [0, -1, True, 3.5, "100", 2**31])
def test_evaluator_does_not_start_with_an_invalid_budget(tmp_path, monkeypatch, limit):
    def blocked(*args, **kwargs):
        pytest.fail("an invalid budget must never start a process")

    monkeypatch.setattr(rsi, "execute", blocked)
    with pytest.raises(ValueError):
        rsi.evaluate_with_ab(tmp_path / "evaluator.py", tmp_path, tmp_path, budget_bytes=limit)
