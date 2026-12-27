"""Validate individual measured prompt sizes when an explicit budget is requested."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock, sentinel

import pytest

from anaconda_harness import rsi, rsi_commands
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
ARMS = ("anaconda", "arquivo_alvo", "todos_arquivos", "grep_janela")


class IntSubclass(int):
    pass


def _measurement(rows, budget=100):
    cases = []
    for index, (context_bytes, prompt_bytes) in enumerate(rows):
        metrics = {"recall_essenciais": 1.0, "precisao_relevantes": 1.0,
                   "completo": True, "bytes": context_bytes}
        arms = {name: metrics.copy() for name in ARMS}
        if prompt_bytes is not MISSING:
            arms["anaconda"]["bytes_prompt"] = prompt_bytes
        cases.append({"id": f"{PRIVATE}-{index}", "linguagem": "python", "bracos": arms})
    aggregate = {"casos": len(cases), "completos": len(cases), "falhas": 0,
                 "bytes_total": sum(context for context, _ in rows),
                 "recall_essenciais_medio": 1.0, "precisao_relevantes_media": 1.0}
    return {"orcamento_bytes": budget, "casos": cases, "private_diagnostic": PRIVATE,
            "agregados": {"geral": {name: aggregate.copy() for name in ARMS}}}


def _evaluator(monkeypatch, data, budget, checked=None):
    evaluate_with_ab = Mock(return_value=data)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate_with_ab)
    return rsi_commands._evaluator_for(checked, budget), evaluate_with_ab


def _invoke(evaluate):
    return evaluate(sentinel.evaluator, sentinel.worktree, sentinel.dev_set)


@pytest.mark.parametrize("budget,context,size", [
    (1, 0, 0),
    (1, 0, 1),
    (100, 20, 20),
    (100, 20, 21),
    (100, 20, 99),
    (100, 20, 100),
    (2**31 - 1, 2**31 - 1, 2**31 - 1),
])
def test_accepts_inclusive_prompt_size_boundaries(monkeypatch, budget, context, size):
    data = _measurement([(context, size)], budget)
    original = deepcopy(data)
    evaluate, evaluate_with_ab = _evaluator(monkeypatch, data, budget)
    assert _invoke(evaluate) == original
    assert data == original
    evaluate_with_ab.assert_called_once_with(sentinel.evaluator, sentinel.worktree, sentinel.dev_set,
                                             budget_bytes=budget)


@pytest.mark.parametrize("budget,context,size", [
    pytest.param(100, 20, None, id="null"),
    pytest.param(1, 1, True, id="true-in-range"),
    pytest.param(1, 0, False, id="false-in-range"),
    pytest.param(100, 20, 20.0, id="float-in-range"),
    pytest.param(100, 20, float("nan"), id="nan"),
    pytest.param(100, 20, "20", id="numeric-string"),
    pytest.param(100, 20, PRIVATE, id="private-string"),
    pytest.param(100, 20, [PRIVATE], id="list"),
    pytest.param(100, 20, {"private": PRIVATE}, id="object"),
    pytest.param(100, 20, IntSubclass(20), id="integer-subclass"),
    pytest.param(100, 0, -1, id="negative"),
    pytest.param(100, 20, 19, id="below-context"),
    pytest.param(100, 20, 101, id="above-budget"),
])
def test_rejects_invalid_prompt_size_without_exposing_input(monkeypatch, budget, context, size):
    data = _measurement([(context, size)], budget)
    evaluate, evaluate_with_ab = _evaluator(monkeypatch, data, budget)
    with pytest.raises(rsi.PromptBudgetMismatch) as exc:
        _invoke(evaluate)
    assert PRIVATE not in str(exc.value)
    assert PRIVATE not in repr(exc.value)
    assert PRIVATE not in repr(exc.value.args)
    evaluate_with_ab.assert_called_once_with(sentinel.evaluator, sentinel.worktree, sentinel.dev_set,
                                             budget_bytes=budget)


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("size", [19, 101], ids=["below-context", "above-budget"])
def test_checks_each_individual_anaconda_measurement(monkeypatch, position, size):
    rows = [(20, 20), (20, 50), (20, 100)]
    rows[position] = (20, size)
    data = _measurement(rows)
    checked = SimpleNamespace(matches=Mock(return_value=True))
    evaluate, _ = _evaluator(monkeypatch, data, 100, checked)
    with pytest.raises(rsi.PromptBudgetMismatch):
        _invoke(evaluate)


@pytest.mark.parametrize("line", [
    None, {}, [], PRIVATE, {"bytes_prompt": 5}, {"bytes_prompt": 5, "bytes": True},
    {"bytes_prompt": 5, "bytes": -1}, {"bytes_prompt": 5, "bytes": PRIVATE},
])
def test_reported_size_requires_a_real_context_measurement(monkeypatch, line):
    data = _measurement([(1, 5)])
    data["casos"][0]["bracos"]["anaconda"] = line
    evaluate, _ = _evaluator(monkeypatch, data, 100)
    with pytest.raises(rsi.PromptBudgetMismatch) as exc:
        _invoke(evaluate)
    assert PRIVATE not in str(exc.value)


@pytest.mark.parametrize("rows", [
    [(20, MISSING)],
    [(20, MISSING), (30, MISSING)],
    [(20, 20), (30, MISSING), (15, 100)],
], ids=["one-legacy-case", "all-legacy-cases", "mixed-cases"])
def test_missing_prompt_size_remains_compatible(monkeypatch, rows):
    data = _measurement(rows)
    original = deepcopy(data)
    evaluate, _ = _evaluator(monkeypatch, data, 100)
    assert _invoke(evaluate) == original
    assert data == original


@pytest.mark.parametrize("other_arm", ARMS[1:])
@pytest.mark.parametrize("size", [None, True, 101, PRIVATE], ids=["null", "boolean", "over-limit", "text"])
def test_prompt_sizes_on_other_arms_do_not_change_acceptance(monkeypatch, other_arm, size):
    data = _measurement([(20, 50)])
    data["casos"][0]["bracos"][other_arm]["bytes_prompt"] = size
    original = deepcopy(data)
    evaluate, _ = _evaluator(monkeypatch, data, 100)
    assert _invoke(evaluate) == original
    assert data == original


@pytest.mark.parametrize("check_cases", [False, True])
def test_no_explicit_budget_keeps_legacy_behavior(monkeypatch, check_cases):
    data = _measurement([(20, PRIVATE)])
    checked = SimpleNamespace(matches=Mock(return_value=True), validate_scores=Mock()) if check_cases else None
    evaluate, evaluate_with_ab = _evaluator(monkeypatch, data, None, checked)
    assert _invoke(evaluate) == data
    evaluate_with_ab.assert_called_once_with(sentinel.evaluator, sentinel.worktree, sentinel.dev_set)
    if checked is not None:
        checked.matches.assert_called_once_with(data)
        checked.validate_scores.assert_called_once_with(data)


def test_baseline_cli_rejects_invalid_prompt_size_without_private_input(baseline, monkeypatch, capsys):
    data = measurement(budget=1234)
    data["casos"][-1]["bracos"]["anaconda"]["bytes_prompt"] = PRIVATE
    evaluate = Mock(return_value=data)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, baseline.repo)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", "--budget-bytes", "1234"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "failed" and report["reason"] == "budget_mismatch"
    assert "metrics" not in report
    assert PRIVATE not in out + err and CASE_SECRET not in out + err
    assert_evaluator_calls(evaluate, 1234, 1)
    baseline.unexpected.assert_not_called()


def test_local_cli_rejects_invalid_candidate_prompt_size(local_run):
    before = measurement(5, 1234)
    candidate = measurement(6, 1234)
    candidate["casos"][-1]["bracos"]["anaconda"]["bytes_prompt"] = PRIVATE
    evaluate = Mock(side_effect=[before, candidate])
    code, report = local_run.run(evaluate, extra=("--budget-bytes", "1234"))
    assert code == 1 and report["status"] == "rejected" and report["reason"] == "budget_mismatch"
    assert report.get("candidate") is None
    assert_evaluator_calls(evaluate, 1234, 2)
    local_run.suite.assert_called_once()
