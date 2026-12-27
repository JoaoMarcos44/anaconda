"""Enforce the per-case context limit when older evaluators omit prompt sizes."""

import json
from unittest.mock import Mock

import pytest

from anaconda_harness import rsi
from anaconda_harness.rsi_metrics import matches_prompt_budget
from tests.test_rsi_prompt_budget import (
    CASE_SECRET,
    PRIVATE,
    accepted,
    arguments,
    assert_evaluator_calls,
    baseline,
    environment,
    local_run,
    measurement,
)


MISSING = object()
MAX_BUDGET = 2**31 - 1


def _line(context, prompt=MISSING):
    line = {} if context is MISSING else {"bytes": context}
    if prompt is not MISSING:
        line["bytes_prompt"] = prompt
    return {"bracos": {"anaconda": line}}


def _data(budget, *cases):
    return {"orcamento_bytes": budget, "casos": list(cases)}


@pytest.mark.parametrize("budget", [1, 100, MAX_BUDGET])
@pytest.mark.parametrize("with_prompt", [False, True], ids=["legacy", "measured"])
@pytest.mark.parametrize("over_limit", [False, True], ids=["at-limit", "one-byte-over"])
def test_context_limit_is_inclusive_with_and_without_prompt_size(budget, with_prompt, over_limit):
    context = budget + int(over_limit)
    prompt = context if with_prompt else MISSING
    data = _data(budget, _line(context, prompt))
    assert matches_prompt_budget(data, budget) is not over_limit


@pytest.mark.parametrize("position", [0, 1, 2])
def test_legacy_context_over_limit_is_rejected_in_every_case(position):
    cases = [_line(1, 1), _line(100), _line(20, 100)]
    cases[position] = _line(101)
    assert not matches_prompt_budget(_data(100, *cases), 100)


def test_context_limit_is_per_case_not_the_sum():
    data = _data(100, _line(0), _line(100), _line(100, 100))
    assert matches_prompt_budget(data, 100)


def test_one_byte_limit_does_not_accept_one_hundred_bytes_per_case():
    data = measurement(budget=1)
    assert all(case["bracos"]["anaconda"]["bytes"] == 100 for case in data["casos"])
    assert not matches_prompt_budget(data, 1)


@pytest.mark.parametrize("context", [
    pytest.param(MISSING, id="missing"),
    pytest.param(None, id="null"),
    pytest.param(True, id="true"),
    pytest.param(False, id="false"),
    pytest.param(-1, id="negative"),
    pytest.param(20.0, id="float"),
    pytest.param(float("nan"), id="nan"),
    pytest.param("20", id="string"),
    pytest.param([], id="list"),
    pytest.param({}, id="object"),
])
def test_legacy_context_requires_a_nonnegative_integer(context):
    assert not matches_prompt_budget(_data(100, _line(context)), 100)


@pytest.mark.parametrize("context", [None, 20.0, [], {}], ids=["null", "float", "list", "object"])
def test_measured_prompt_still_requires_valid_context(context):
    assert not matches_prompt_budget(_data(100, _line(context, 20)), 100)


def _measurement_with_context(complete, context, prompt=MISSING):
    data = measurement(complete, 1234)
    line = data["casos"][-1]["bracos"]["anaconda"]
    delta = context - line["bytes"]
    line["bytes"] = context
    if prompt is not MISSING:
        line["bytes_prompt"] = prompt
    data["agregados"]["geral"]["anaconda"]["bytes_total"] += delta
    data["agregados"]["por_linguagem"]["py"]["anaconda"]["bytes_total"] += delta
    return data


@pytest.mark.parametrize("with_prompt", [False, True], ids=["legacy", "measured"])
@pytest.mark.parametrize("over_limit", [False, True], ids=["at-limit", "one-byte-over"])
def test_baseline_cli_enforces_each_context_limit(baseline, monkeypatch, capsys, with_prompt, over_limit):
    context = 1234 + int(over_limit)
    prompt = context if with_prompt else MISSING
    evaluate = Mock(return_value=_measurement_with_context(5, context, prompt))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, baseline.repo)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", "--budget-bytes", "1234"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    if over_limit:
        assert code == 1 and report["status"] == "failed" and report["reason"] == "budget_mismatch"
        assert "metrics" not in report
    else:
        assert code == 0 and report["status"] == "measured" and report["budget_bytes"] == 1234
    assert PRIVATE not in out + err and CASE_SECRET not in out + err
    assert_evaluator_calls(evaluate, 1234, 1)
    baseline.unexpected.assert_not_called()


@pytest.mark.parametrize("stage", ["baseline", "candidate"])
def test_local_cli_rejects_legacy_context_over_limit(local_run, stage):
    before = _measurement_with_context(5, 1235) if stage == "baseline" else measurement(5, 1234)
    candidate = _measurement_with_context(6, 1235) if stage == "candidate" else measurement(6, 1234)
    evaluate = Mock(side_effect=[before, candidate])
    code, report = local_run.run(evaluate, extra=("--budget-bytes", "1234"))
    assert code == 1 and report["reason"] == "budget_mismatch"
    assert report["status"] == ("failed" if stage == "baseline" else "rejected")
    assert report.get("candidate") is None
    assert_evaluator_calls(evaluate, 1234, 1 if stage == "baseline" else 2)
    if stage == "baseline":
        local_run.suite.assert_not_called()
    else:
        local_run.suite.assert_called_once()
