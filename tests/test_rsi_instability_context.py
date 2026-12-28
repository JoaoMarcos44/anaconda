"""Stop at the first inconsistent repetition and identify it without disclosing any case."""
from contextlib import nullcontext
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, i18n, rsi, rsi_commands
from tests.test_rsi import CASE_SECRET, environment
from tests.test_rsi_baseline import accepted, arguments, baseline
from tests.test_rsi_decisions import trial
from tests.test_rsi_local_case_details import _assert_private, _command, improved_details, local_details
from tests.test_rsi_repeated_measurements import PRIVATE, assert_private, measurement, run, skip_suite


def different(first, cause):
    data = deepcopy(first)
    if cause == "result_changed":
        # A change at case level can leave the aggregate totals identical.
        for row, value in zip(data["casos"], (0.25, 0.75)):
            row["bracos"]["anaconda"]["precisao_relevantes"] = value
        assert first["agregados"] == data["agregados"]
    elif cause == "reference_changed":
        data["agregados"]["geral"]["arquivo_alvo"]["bytes_total"] += 1
    elif cause == "invalid_result":
        data["agregados"]["geral"]["anaconda"]["bytes_total"] -= 1
    elif cause == "evaluation_failed":
        return RuntimeError(PRIVATE)
    elif cause == "outside_worktree":
        return rsi.OutsideWorktree(PRIVATE)
    else:
        raise AssertionError(cause)
    return data


def prepare(baseline, monkeypatch, index, cause):
    base = measurement()
    evaluate = Mock(side_effect=[base] * (index - 1) + [different(base, cause), base])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "with_worktree", lambda root, commit: nullcontext(root))
    accepted(monkeypatch, baseline.repo)
    return evaluate


@pytest.mark.parametrize("index", [2, 3, 4, 5])
@pytest.mark.parametrize("cause", ["result_changed", "reference_changed", "invalid_result", "evaluation_failed"])
@pytest.mark.parametrize("language,command,flag", [("en", "baseline", "--measurements"), ("pt", "base", "--medicoes")])
def test_location_and_cause_of_a_failed_repetition_are_public_but_the_inputs_are_not(
    baseline, monkeypatch, capsys, index, cause, language, command, flag,
):
    evaluate = prepare(baseline, monkeypatch, index, cause)
    with i18n.using(language):
        assert rsi.main_cli(arguments(baseline.repo, baseline.dev, command, flag, "5")) == 1
    out, err = capsys.readouterr()
    value = json.loads(out)
    assert value["status"] == "failed" and value["reason"] == "unstable_measurement"
    assert value.get("instability") == {"observation": index, "cause": cause}
    assert set(value) == {"status", "reason", "message", "instability"}
    assert evaluate.call_count == index
    assert PRIVATE not in out + err and CASE_SECRET not in out + err
    baseline.unexpected.assert_not_called()
    assert not baseline.profile.exists()


@pytest.mark.parametrize("language,expected", [
    ("pt", "A medição 3 não pôde ser concluída."),
    ("en", "Measurement 3 could not be completed."),
])
def test_text_names_the_first_failed_repetition_in_the_selected_language(
    baseline, monkeypatch, capsys, language, expected,
):
    evaluate = prepare(baseline, monkeypatch, 3, "evaluation_failed")
    with i18n.using(language):
        assert rsi.main_cli(["baseline", "--repo", str(baseline.repo), "--dev-set", str(baseline.dev),
                             "--measurements", "5", "--format", "text"]) == 1
    out, err = capsys.readouterr()
    assert expected in out and evaluate.call_count == 3
    assert PRIVATE not in out + err and CASE_SECRET not in out + err


@pytest.mark.parametrize("cause", ["result_changed", "reference_changed", "invalid_result", "evaluation_failed",
                                    "outside_worktree", "apply_failed"])
def test_candidate_observation_numbers_restart_after_a_valid_baseline(trial, monkeypatch, cause):
    suite = skip_suite(monkeypatch)
    base, candidate = measurement(), measurement(candidate=True)
    if cause == "apply_failed":
        trial.apply.side_effect = [[], [], ["git apply --check falhou no worktree descartável"]]
        bad = candidate
    else:
        bad = different(candidate, cause)
    trial.evaluate.side_effect = [base] * 4 + [candidate, candidate, bad, candidate]
    result = run(trial, 4, cycles=3)
    assert result.stop == "medicao_instavel"
    cycle, = result.cycles
    assert cycle.reason_code == "unstable_measurement" and cycle.candidate is cycle.case_changes is None
    detail = getattr(cycle, "instability", None)
    assert detail is not None and detail.to_record() == {"observation": 3, "cause": cause}
    assert trial.evaluate.call_count == (6 if cause == "apply_failed" else 7)
    trial.generate.assert_called_once()
    trial.review.assert_called_once()
    suite.assert_called_once()
    journal = rsi.journal_path(trial.profile).read_text(encoding="utf-8")
    assert '"instability"' not in journal and '"observation"' not in journal
    assert_private(trial, result)


@pytest.mark.parametrize("stage", ["baseline", "candidate"])
def test_local_diff_does_not_report_partial_results(improved_details, capsys, stage):
    item = improved_details
    prefix = [item.baseline] * 3 if stage == "candidate" else []
    initial = item.candidate if stage == "candidate" else item.baseline
    item.evaluate.side_effect = prefix + [initial, RuntimeError(PRIVATE), initial]
    assert cli.main(_command(item.repo, item.dataset, item.profile, item.diff, "evaluate-diff",
                             "--measurements", "3", "--show-cases", "10")) == 1
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert report["reason"] == "unstable_measurement" and report["status"] == ("rejected" if prefix else "failed")
    assert report.get("instability") == {"observation": 2, "cause": "evaluation_failed"}
    assert "case_details" not in report and report.get("candidate") is report.get("case_changes") is None
    assert report.get("delta") is None
    assert item.evaluate.call_count == len(prefix) + 2
    assert PRIVATE not in out + err
    _assert_private(item, out + err)


@pytest.mark.parametrize("count", [1, 2, 5])
def test_stable_measurements_leave_the_existing_result_unchanged(baseline, monkeypatch, capsys, count):
    evaluate = prepare(baseline, monkeypatch, count + 1, "evaluation_failed")
    assert rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", "--measurements", str(count))) == 0
    out, _ = capsys.readouterr()
    result = json.loads(out)
    assert result["status"] == "measured" and "instability" not in result and evaluate.call_count == count


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("cause,english,portuguese", [
    ("result_changed", "Measurement 2 produced different results.",
     "A medição 2 produziu resultados diferentes."),
    ("reference_changed", "The reference results changed in measurement 2.",
     "Os resultados de referência mudaram na medição 2."),
    ("invalid_result", "Measurement 2 returned inconsistent metrics.",
     "A medição 2 retornou métricas inconsistentes."),
    ("evaluation_failed", "Measurement 2 could not be completed.",
     "A medição 2 não pôde ser concluída."),
    ("outside_worktree", "The evaluator could not load the confirmed worktree for measurement 2.",
     "O avaliador não conseguiu carregar a cópia de trabalho confirmada para a medição 2."),
    ("apply_failed", "The patch did not pass the application checks for measurement 2.",
     "O patch não passou nas verificações de aplicação da medição 2."),
])
def test_local_rejection_includes_a_localized_explanation(
    improved_details, capsys, language, cause, english, portuguese,
):
    item = improved_details
    if cause == "apply_failed":
        rsi._apply_checked.side_effect = [[], ["git apply --check falhou no worktree descartável"]]
        second = item.candidate
    elif cause == "result_changed":
        second = deepcopy(item.candidate)
        left, right = (row["bracos"]["anaconda"] for row in second["casos"][:2])
        left["bytes"] += 1
        right["bytes"] -= 1
    else:
        second = different(item.candidate, cause)
    item.evaluate.side_effect = [item.baseline] * 2 + [item.candidate, second]
    with i18n.using(language):
        code = cli.main(_command(item.repo, item.dataset, item.profile, item.diff, "evaluate-diff",
                                 "--measurements", "2", "--show-cases", "10", output="text"))
    out, err = capsys.readouterr()
    assert code == 1 and not err
    assert (english if language == "en" else portuguese) in out.splitlines()
    assert PRIVATE not in out
    _assert_private(item, out)


@pytest.mark.parametrize("language,notice", [
    ("en", "Measurement 2 could not be completed."),
    ("pt", "A medição 2 não pôde ser concluída."),
])
def test_cycle_reports_baseline_instability_before_generation(trial, monkeypatch, capsys, language, notice):
    trial.evaluate.side_effect = [measurement(), RuntimeError(PRIVATE)]
    monkeypatch.setattr(rsi_commands, "cycle", lambda args: run(trial, 2))
    root = trial.profile.parent
    with i18n.using(language):
        code = rsi.main_cli(["cycle", "--repo", str(root / "repo"), "--dev-set", str(root / "dev"),
                             "--scope", ".", "--authorized", "--measurements", "2"])
    out, err = capsys.readouterr()
    assert code == 1 and notice in err.splitlines()
    assert PRIVATE not in out + err and CASE_SECRET not in out + err
    trial.generate.assert_not_called()


def test_timeout_after_an_incomplete_repetition_takes_precedence(trial, monkeypatch):
    skip_suite(monkeypatch)
    elapsed = 0

    def evaluate(*_):
        nonlocal elapsed
        if trial.evaluate.call_count == 4:
            elapsed = 60
            raise RuntimeError(PRIVATE)
        return measurement(candidate=trial.evaluate.call_count > 2)

    trial.evaluate.side_effect = evaluate
    report = run(trial, 2, cycles=3, clock=lambda: elapsed)
    cycle, = report.cycles
    assert report.stop == "prazo" and cycle.reason_code == "deadline"
    assert getattr(cycle, "instability", None) is None and cycle.candidate is None
    assert_private(trial, report)


def test_unknown_instability_keeps_the_generic_message(capsys):
    original = rsi.UnstableMeasurement()
    assert str(original) == rsi.UNSTABLE_MEASUREMENT
    assert getattr(original, "instability", None) is None
    assert rsi_commands.status_error("json", "failed", str(original), reason="unstable_measurement") == 1
    out, _ = capsys.readouterr()
    assert set(json.loads(out)) == {"status", "message", "reason"}


def test_instability_cannot_carry_arbitrary_text_or_impossible_repetition_numbers(trial):
    trial.evaluate.side_effect = [measurement(), RuntimeError(PRIVATE)]
    with pytest.raises(rsi.UnstableMeasurement) as caught:
        run(trial, 2)
    issue = getattr(caught.value, "instability", None)
    assert issue is not None and issue.to_record() == {"observation": 2, "cause": "evaluation_failed"}
    assert PRIVATE not in str(caught.value)
    for number in (0, 1, 6, True, 2.0, "2", None):
        with pytest.raises(ValueError):
            rsi.Instability(number, issue.cause)
    for cause in (PRIVATE, None, {}, 42):
        with pytest.raises(ValueError) as error:
            rsi.Instability(2, cause)
        assert PRIVATE not in str(error.value)
    assert rsi.UnstableMeasurement(PRIVATE).instability is None
