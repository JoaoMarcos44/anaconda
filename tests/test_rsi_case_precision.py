"""Keep precision for every paired case without exposing its identity or score."""
import json
from unittest.mock import patch

import pytest

from anaconda_harness import i18n, ledger, rsi
from anaconda_harness.rsi_history import RunSummary
from tests.test_rsi import args_cycle, call, environment, journal
from tests.test_rsi_decisions import trial
from tests.test_rsi_local_preview import PRODUCTION_DIFF, preview
from tests.test_rsi_pairing import entry
from tests.test_rsi_strict_acceptance import measurement, run_measurements


PRIVATE_ID = "synthetic-precision-private-case-"
PRIVATE_ERROR = "synthetic-private-precision-error"
PRIVATE_PRECISION = 0.713579133
NO_TRANSITIONS = {"completed": 0, "lost": 0, "new_failures": 0, "recovered": 0}
OPTIONS = [
    pytest.param({}, id="defaults"),
    pytest.param({"preserve_complete": False, "no_new_failures": False}, id="legacy-options-false"),
]


def private_measurement(rows, *, reverse=False):
    data = measurement(rows)
    for index, case in enumerate(data["casos"]):
        case["id"] = f"{PRIVATE_ID}{index:02}"
        arm = case["bracos"][rsi.ARM]
        if "erro" in arm:
            arm["erro"] = PRIVATE_ERROR
    if reverse:
        data["casos"].reverse()
    return data


def paired_measurements():
    before = private_measurement([
        (0.75, PRIVATE_PRECISION, 100, False), (0.5, 0.2, 100, False),
        (0.5, 0.5, 100, False), (0.0, 0.0, 0, True),
    ])
    after = private_measurement([
        (0.75, 0.4, 90, False), (0.5, 0.9, 90, False),
        (0.5, 0.5, 90, False), (0.0, 0.0, 0, True),
    ], reverse=True)
    return before, after


@pytest.mark.parametrize("options", OPTIONS)
def test_individual_precision_loss_rejects_and_is_recorded_without_private_details(trial, options):
    before, after = paired_measurements()
    report = run_measurements(trial, before, after, **options)
    cycle, = report.cycles
    entries = journal(trial.profile)
    start, = [item["dados"] for item in entries if item["tipo"] == "inicio"]
    recorded, = [item["dados"] for item in entries if item["tipo"] == "ciclo"]
    record = ledger.patch_record(trial.profile, cycle.patch_id)

    assert cycle.candidate.precision > report.base.precision
    assert rsi.Guard().decide(report.base, cycle.candidate)[0] is True
    assert cycle.state == recorded["estado"] == record["estado"] == "REJEITADO"
    assert cycle.reasons == (rsi.CASE_PRECISION_LOST,)
    assert recorded["motivos"] == record["desfechos"]["motivos"] == [rsi.CASE_PRECISION_LOST]
    assert cycle.reason_code == "case_precision_lost"
    assert cycle.case_changes == recorded["mudancas_casos"] == NO_TRANSITIONS
    assert record["desfechos"]["mudancas_casos"] == NO_TRANSITIONS
    assert [item["estado"] for item in record["transicoes"]] == ["PROPOSTO", "REJEITADO"]
    assert start["preservar_precisao_por_caso"] is True
    assert record["desfechos"]["preservar_precisao_por_caso"] is True
    assert rsi.verify_journal(rsi.journal_path(trial.profile)) == len(entries)

    status_args = ["rsi", "status", "--ledger-dir", str(trial.profile), "--run", "latest"]
    code, status_json, error, _ = call([*status_args, "--format", "json"])
    assert code == 0 and not error
    summary = json.loads(status_json)["run"]
    assert summary["preserve_case_precision"] is True
    assert summary["recent"][0]["reason"] == "case_precision_lost"
    assert summary["recent"][0]["case_changes"] == NO_TRANSITIONS
    code, status_text, error, _ = call([*status_args, "--format", "text"])
    assert code == 0 and not error and "case_precision_lost" in status_text

    outputs = (trial.generate.call_args.args[0], json.dumps(entries, ensure_ascii=False),
               json.dumps(ledger.patches(trial.profile), ensure_ascii=False), status_json, status_text)
    for output in outputs:
        assert PRIVATE_ID not in output and PRIVATE_ERROR not in output
        assert str(PRIVATE_PRECISION) not in output
        assert '"precisao_relevantes"' not in output


@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "improved"])
def test_reordered_cases_without_precision_loss_are_accepted(trial, changed):
    before = private_measurement([(0.75, 0.8, 100, False), (0.5, 0.2, 100, False),
                                  (0.5, 0.4, 100, False)])
    scores = (0.9, 0.3, 0.5) if changed else (0.8, 0.2, 0.4)
    after = private_measurement([(0.75, scores[0], 90, False), (0.5, scores[1], 90, False),
                                 (0.5, scores[2], 90, False)], reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.case_changes == NO_TRANSITIONS


@pytest.mark.parametrize("before,after,reason,guard_accepts", [
    ([(1, 0.8, 100, False), (0.5, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(0.75, 0.5, 100, False), (1, 0.8, 100, False), (1, 0.8, 100, False)],
     "COMPLETE_CASE_LOST", True),
    ([(0.75, 0.8, 100, False), (0.5, 0.5, 100, False), (0, 0, 0, False), (0, 0, 0, True)],
     [(0.75, 0.5, 100, False), (0.5, 0.9, 100, False), (0, 0, 0, True), (0, 0, 0, False)],
     "NEW_CASE_FAILURE", True),
    ([(1, 0.8, 100, False), (0.75, 0.5, 100, False), (0.25, 0.5, 100, False)],
     [(1, 0.5, 100, False), (0.5, 0.8, 100, False), (0.75, 0.8, 100, False)],
     "CASE_RECALL_LOST", True),
    ([(1, 0.8, 100, False), (0.5, 0.5, 100, False)],
     [(1, 0.5, 90, False), (0.5, 0.5, 90, False)], "LOWER_PRECISION", False),
    ([(1, 0.8, 100, False), (0.75, 0.5, 100, False)],
     [(1, 0.5, 100, False), (0.5, 0.9, 100, False)], "LOWER_RECALL", False),
    ([(0.75, 0.8, 100, False), (0.5, 0.2, 100, False)],
     [(0.75, 0.2, 100, False), (0.5, 0.8, 100, False)], "NO_IMPROVEMENT", False),
], ids=["complete-loss", "new-failure", "case-recall", "mean-precision", "mean-recall", "no-gain"])
def test_existing_reasons_precede_individual_precision_loss(trial, before, after, reason, guard_accepts):
    report = run_measurements(trial, measurement(before), measurement(after),
                              preserve_complete=False, no_new_failures=False)
    cycle, = report.cycles
    assert rsi.Guard().decide(report.base, cycle.candidate)[0] is guard_accepts
    assert cycle.state == "REJEITADO" and cycle.reasons == (getattr(rsi, reason),)


def test_later_candidate_is_compared_to_original_baseline(trial):
    before, regression = paired_measurements()
    improved = private_measurement([
        (0.75, PRIVATE_PRECISION, 90, False), (0.5, 0.3, 90, False),
        (0.5, 0.6, 90, False), (0.0, 0.0, 0, True),
    ], reverse=True)
    first, second = run_measurements(trial, before, regression, improved).cycles
    assert first.state == "REJEITADO" and first.reasons == (rsi.CASE_PRECISION_LOST,)
    assert second.state == "VALIDADO" and second.reasons == ()
    assert ledger.patch_record(trial.profile, first.patch_id)["estado"] == "REJEITADO"
    assert ledger.patch_record(trial.profile, second.patch_id)["estado"] == "VALIDADO"
    retry = trial.generate.call_args_list[1].args[0]
    assert rsi.CASE_PRECISION_LOST in retry
    assert PRIVATE_ID not in retry and PRIVATE_ERROR not in retry and str(PRIVATE_PRECISION) not in retry


def test_single_legacy_case_without_id_can_improve(trial):
    before = measurement([(0.5, 0.5, 100, False)])
    after = measurement([(0.5, 0.75, 90, False)])
    del before["casos"][0]["id"]
    del after["casos"][0]["id"]
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.case_changes == NO_TRANSITIONS


@pytest.mark.parametrize("value", [False, 0, 1, "true", None, [True], {"ok": True}])
def test_history_only_reports_the_rule_when_explicitly_enabled(value):
    summary = RunSummary(None, 1)
    summary.add(entry(0, "inicio", {"preservar_precisao_por_caso": value}))
    assert "preserve_case_precision" not in summary.result()


def test_history_without_the_new_rule_remains_readable():
    summary = RunSummary(None, 1)
    summary.add(entry(0, "inicio"))
    assert "preserve_case_precision" not in summary.result()


def test_request_states_the_mandatory_rule_without_individual_scores():
    before, _ = paired_measurements()
    request = rsi.metrics_request(before)
    assert request == rsi.metrics_request(before, preserve_complete=False, no_new_failures=False)
    assert "A precisão de cada caso precisa ser igual ou superior à da base." in request
    assert PRIVATE_ID not in request and PRIVATE_ERROR not in request and str(PRIVATE_PRECISION) not in request


@pytest.mark.parametrize("language,expected", [
    ("pt", "o candidato reduziu a precisão de um caso da base"),
    ("en", "the candidate reduced precision for a baseline case"),
])
def test_precision_rejection_reason_is_translated(language, expected):
    with i18n.using(language):
        assert i18n.tr(rsi.CASE_PRECISION_LOST) == expected


@pytest.mark.parametrize("language,message", [
    ("pt", "A precisão de nenhum caso pode diminuir."),
    ("en", "Precision must not decrease for any case."),
])
def test_cycle_preview_reports_the_rule_in_json_and_text(environment, language, message):
    args = args_cycle(environment, "--max-output", "1000", "--preview")
    with i18n.using(language), patch.object(rsi, "execute_cycle") as execute:
        code, output, error, prompts = call([*args, "--format", "json"])
        assert code == 0 and not error and not prompts
        assert json.loads(output)["preserve_case_precision"] is True
        code, output, error, prompts = call([*args, "--format", "text"])
        assert code == 0 and not error and not prompts and message in output
        execute.assert_not_called()


@pytest.mark.parametrize("language,message", [
    ("pt", "A precisão de nenhum caso pode diminuir."),
    ("en", "Precision must not decrease for any case."),
])
def test_local_diff_preview_reports_the_rule_in_json_and_text(preview, language, message):
    with i18n.using(language):
        code, captured, _ = preview(PRODUCTION_DIFF.encode())
        assert code == 0 and json.loads(captured.out)["preserve_case_precision"] is True
        code, captured, _ = preview(PRODUCTION_DIFF.encode(), extra=("--format", "text"))
        assert code == 0 and message in captured.out
