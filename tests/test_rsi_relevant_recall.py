"""Preserve each available relevant-line recall without exposing case data."""
import json
import math
from unittest.mock import Mock, patch

import pytest

from anaconda_harness import i18n, ledger, rsi
from anaconda_harness.rsi_history import RunSummary
from tests.test_rsi import args_cycle, call, environment, journal
from tests.test_rsi_cases import draft, write_rows
from tests.test_rsi_checked_line_counts import local_command, measurement as checked_measurement
from tests.test_rsi_decisions import trial
from tests.test_rsi_local_preview import PRODUCTION_DIFF, preview
from tests.test_rsi_pairing import entry
from tests.test_rsi_strict_acceptance import measurement, run_measurements


PRIVATE_ID = "synthetic-relevant-recall-private-case-"
PRIVATE_ERROR = "synthetic-relevant-recall-private-error"
PRIVATE_SCORE = 0.613579133
MISSING = object()
NO_TRANSITIONS = {"completed": 0, "lost": 0, "new_failures": 0, "recovered": 0}
OPTIONS = [
    pytest.param({}, id="defaults"),
    pytest.param({"preserve_complete": False, "no_new_failures": False}, id="legacy-options-false"),
]


def measured(rows, relevant, *, reverse=False):
    data = measurement(rows)
    for index, (case, score) in enumerate(zip(data["casos"], relevant, strict=True)):
        case["id"] = f"{PRIVATE_ID}{index:02}"
        arm = case["bracos"][rsi.ARM]
        if score is not MISSING:
            arm["recall_relevantes"] = score
        if "erro" in arm:
            arm["erro"] = PRIVATE_ERROR
    if reverse:
        data["casos"].reverse()
    return data


def summary(profile):
    result = RunSummary(None, 1)
    for event in journal(profile):
        result.add(event)
    return result.result()


def paired_measurements():
    before = measured([
        (1, 0.5, 100, False), (0.5, 0.5, 100, False),
        (0.5, 0.5, 100, False), (0, 0, 0, True),
    ], [PRIVATE_SCORE, 0.25, 0.5, 0.0])
    after = measured([
        (1, 0.5, 90, False), (0.75, 0.5, 90, False),
        (0.5, 0.5, 90, False), (0, 0, 0, True),
    ], [0.5, 0.75, 0.5, 0.0], reverse=True)
    return before, after


@pytest.mark.parametrize("options", OPTIONS)
def test_relevant_recall_loss_rejects_global_gain_and_records_only_safe_data(trial, options):
    before, after = paired_measurements()
    report = run_measurements(trial, before, after, **options)
    cycle, = report.cycles
    entries = journal(trial.profile)
    start, = [event["dados"] for event in entries if event["tipo"] == "inicio"]
    recorded, = [entry["dados"] for entry in entries if entry["tipo"] == "ciclo"]
    record = ledger.patch_record(trial.profile, cycle.patch_id)

    assert cycle.candidate.essential_recall > report.base.essential_recall
    assert rsi.Guard().decide(report.base, cycle.candidate)[0] is True
    assert cycle.state == recorded["estado"] == record["estado"] == "REJEITADO"
    assert cycle.reasons == (rsi.CASE_RELEVANT_RECALL_LOST,)
    assert recorded["motivos"] == record["desfechos"]["motivos"] == list(cycle.reasons)
    assert cycle.reason_code == "case_relevant_recall_lost"
    assert start["preservar_recall_relevante_por_caso"] is True
    assert record["desfechos"]["preservar_recall_relevante_por_caso"] is True
    assert cycle.case_changes == recorded["mudancas_casos"] == NO_TRANSITIONS
    assert record["desfechos"]["mudancas_casos"] == NO_TRANSITIONS
    assert [event["estado"] for event in record["transicoes"]] == ["PROPOSTO", "REJEITADO"]
    assert rsi.verify_journal(rsi.journal_path(trial.profile)) == len(entries)

    status = summary(trial.profile)
    assert status["preserve_case_relevant_recall"] is True
    assert status["recent"][0]["reason"] == "case_relevant_recall_lost"
    assert status["recent"][0]["case_changes"] == NO_TRANSITIONS
    args = ["rsi", "status", "--ledger-dir", str(trial.profile), "--run", "latest"]
    code, status_json, error, _ = call([*args, "--format", "json"])
    assert code == 0 and not error
    assert json.loads(status_json)["run"]["recent"][0]["reason"] == "case_relevant_recall_lost"
    code, status_text, error, _ = call([*args, "--format", "text"])
    assert code == 0 and not error and "case_relevant_recall_lost" in status_text

    outputs = (trial.generate.call_args.args[0], json.dumps(entries, ensure_ascii=False),
               json.dumps(ledger.patches(trial.profile), ensure_ascii=False),
               json.dumps(status), status_json, status_text)
    for output in outputs:
        assert PRIVATE_ID not in output and PRIVATE_ERROR not in output
        assert str(PRIVATE_SCORE) not in output and '"recall_relevantes"' not in output


@pytest.mark.parametrize("after_score,rejected", [
    (0.5, False),
    (math.nextafter(0.5, 0.0), True),
    (math.nextafter(0.5, 1.0), False),
    (0.4999999996, True),
    (0.5000000004, False),
], ids=["equal", "one-ulp-loss", "one-ulp-gain", "rounded-loss", "rounded-gain"])
def test_relevant_recall_uses_unrounded_values(trial, after_score, rejected):
    before = measured([(1, 0.5, 100, False), (0.5, 0.5, 100, False)], [0.5, 0.25])
    after = measured([(1, 0.5, 90, False), (0.5, 0.5, 90, False)],
                     [after_score, 0.25], reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == ("REJEITADO" if rejected else "VALIDADO")
    assert cycle.reasons == ((rsi.CASE_RELEVANT_RECALL_LOST,) if rejected else ())
    assert cycle.case_changes == NO_TRANSITIONS


def test_reordering_pairs_scores_by_id_even_when_unequal(trial):
    before = measured([(1, 0.5, 100, False), (0.5, 0.5, 100, False)], [0.25, 0.75])
    after = measured([(1, 0.5, 90, False), (0.5, 0.5, 90, False)],
                     [0.25, 0.75], reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "VALIDADO" and cycle.reasons == ()


@pytest.mark.parametrize("value", [
    pytest.param(MISSING, id="missing"), pytest.param(None, id="null"),
    pytest.param(False, id="boolean"), pytest.param("0.5", id="string"),
    pytest.param(-0.01, id="negative"), pytest.param(1.01, id="above-one"),
    pytest.param(float("nan"), id="nan"), pytest.param(float("inf"), id="infinity"),
    pytest.param(10**400, id="huge-integer"), pytest.param([0.5], id="list"),
    pytest.param({"private": PRIVATE_ERROR}, id="object"),
])
def test_missing_or_invalid_candidate_score_rejects_without_candidate_metrics(trial, value):
    before = measured([(1, 0.5, 100, False), (0.5, 0.5, 100, False)], [0.75, 0.25])
    after = measured([(1, 0.5, 90, False), (0.75, 0.5, 90, False)], [value, 0.5], reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    recorded, = [event["dados"] for event in journal(trial.profile) if event["tipo"] == "ciclo"]
    record = ledger.patch_record(trial.profile, cycle.patch_id)

    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.METRICS_INCONSISTENT,)
    assert cycle.reason_code == "inconsistent_metrics" and cycle.candidate is None
    assert cycle.case_changes is None
    assert recorded["metricas_candidato"] is record["desfechos"]["metricas_candidato"] is None
    assert recorded["motivos"] == record["desfechos"]["motivos"] == [rsi.METRICS_INCONSISTENT]
    assert summary(trial.profile)["recent"][0]["reason"] == "inconsistent_metrics"
    assert PRIVATE_ERROR not in json.dumps(recorded, ensure_ascii=False)


@pytest.mark.parametrize("reverse", [False, True], ids=["original-order", "reversed"])
@pytest.mark.parametrize("before_rows,after_rows,before_scores,after_scores,reason", [
    ([(1, 0.5, 100, False), (0.5, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(0.75, 0.5, 100, False), (1, 0.5, 100, False), (1, 0.5, 100, False)],
     [0.75, 0.25, 0.5], [0.5, 0.75, 0.5], "COMPLETE_CASE_LOST"),
    ([(0, 0, 0, False), (0, 0, 0, True), (0.5, 0.5, 100, False)],
     [(0, 0, 0, True), (0, 0, 0, False), (0.75, 0.5, 100, False)],
     [0, 0, 0.75], [0, 0, 0.5], "NEW_CASE_FAILURE"),
    ([(1, 0.5, 100, False), (0.75, 0.5, 100, False), (0.25, 0.5, 100, False)],
     [(1, 0.5, 100, False), (0.5, 0.5, 100, False), (0.75, 0.5, 100, False)],
     [0.75, 0.25, 0.5], [0.5, 0.75, 0.5], "CASE_RECALL_LOST"),
], ids=["complete-case", "new-failure", "essential-recall"])
def test_existing_case_rejections_take_priority_over_relevant_recall(
        trial, reverse, before_rows, after_rows, before_scores, after_scores, reason):
    before = measured(before_rows, before_scores)
    after = measured(after_rows, after_scores, reverse=reverse)
    report = run_measurements(trial, before, after, preserve_complete=False, no_new_failures=False)
    cycle, = report.cycles
    assert rsi.Guard().decide(report.base, cycle.candidate)[0] is True
    assert cycle.state == "REJEITADO" and cycle.reasons == (getattr(rsi, reason),)


@pytest.mark.parametrize("before_rows,after_rows,reason", [
    ([(0, 0, 0, False), (0.5, 0.5, 100, False)],
     [(0, 0, 0, True), (0.75, 0.5, 90, False)], "MORE_FAILURES"),
    ([(1, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(0.75, 0.5, 90, False), (0.75, 0.5, 90, False)], "FEWER_COMPLETE"),
    ([(1, 0.5, 100, False), (0.75, 0.5, 100, False)],
     [(1, 0.5, 90, False), (0.5, 0.5, 90, False)], "LOWER_RECALL"),
    ([(1, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(1, 0.4, 90, False), (0.75, 0.4, 90, False)], "LOWER_PRECISION"),
    ([(1, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(1, 0.5, 100, False), (0.5, 0.5, 100, False)], "NO_IMPROVEMENT"),
], ids=["more-failures", "fewer-complete", "lower-recall", "lower-precision", "no-gain"])
def test_aggregate_rejection_precedes_relevant_recall_loss(trial, before_rows, after_rows, reason):
    before = measured(before_rows, [0, 0.75])
    after = measured(after_rows, [0, 0.5], reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "REJEITADO" and cycle.reasons == (getattr(rsi, reason),)


@pytest.mark.parametrize("after_rows", [
    [(1, 0.5, 100, False), (1, 0.5, 100, False)],
    [(1, 0.5, 100, False), (0.75, 0.5, 100, False)],
    [(1, 0.5, 100, False), (0.5, 0.75, 100, False)],
    [(1, 0.5, 90, False), (0.5, 0.5, 90, False)],
], ids=["more-complete", "essential-recall", "precision", "fewer-bytes"])
def test_existing_strict_gains_remain_valid_when_relevant_recall_does_not_drop(trial, after_rows):
    before = measured([(1, 0.5, 100, False), (0.5, 0.5, 100, False)], [0.5, 0.25])
    after = measured(after_rows, [0.75, 0.5], reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "VALIDADO" and cycle.reasons == ()


def test_relevant_recall_gain_alone_is_not_a_strict_improvement(trial):
    rows = [(1, 0.5, 100, False), (0.5, 0.5, 100, False)]
    before = measured(rows, [0.5, 0.25])
    after = measured(rows, [0.75, 0.5], reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.NO_IMPROVEMENT,)


@pytest.mark.parametrize("before_scores,after_scores", [
    ([MISSING, MISSING], [MISSING, MISSING]),
    ([MISSING, MISSING], [0.5, 0.75]),
    ([MISSING, 0.75], [0.1, 0.75]),
    ([0.25, MISSING], [0.5, MISSING]),
], ids=["old-both", "added-by-candidate", "partial-baseline", "partial-both"])
def test_legacy_and_partially_available_scores_preserve_existing_acceptance(trial, before_scores, after_scores):
    before = measured([(1, 0.5, 100, False), (0.5, 0.5, 100, False)], before_scores)
    after = measured([(1, 0.5, 90, False), (0.5, 0.5, 90, False)], after_scores, reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "VALIDADO" and cycle.reasons == ()


@pytest.mark.parametrize("before_score,after_score,rejected", [
    (MISSING, MISSING, False), (0.75, 0.75, False), (0.75, 0.5, True),
], ids=["old-without-score", "equal-score", "score-loss"])
def test_single_legacy_case_without_id_is_still_compared(trial, before_score, after_score, rejected):
    before = measured([(0.5, 0.5, 100, False)], [before_score])
    after = measured([(0.5, 0.5, 90, False)], [after_score])
    del before["casos"][0]["id"]
    del after["casos"][0]["id"]
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == ("REJEITADO" if rejected else "VALIDADO")
    assert cycle.reasons == ((rsi.CASE_RELEVANT_RECALL_LOST,) if rejected else ())


def test_rejected_loss_allows_a_later_gain_against_the_original_baseline(trial):
    before, regression = paired_measurements()
    improved = measured([
        (1, 0.5, 90, False), (0.75, 0.5, 90, False),
        (0.5, 0.5, 90, False), (0, 0, 0, True),
    ], [PRIVATE_SCORE, 0.5, 0.5, 0.0], reverse=True)
    first, second = run_measurements(trial, before, regression, improved).cycles
    assert first.state == "REJEITADO" and first.reasons == (rsi.CASE_RELEVANT_RECALL_LOST,)
    assert second.state == "VALIDADO" and second.reasons == ()
    assert ledger.patch_record(trial.profile, first.patch_id)["estado"] == "REJEITADO"
    assert ledger.patch_record(trial.profile, second.patch_id)["estado"] == "VALIDADO"
    request = trial.generate.call_args_list[1].args[0]
    assert rsi.CASE_RELEVANT_RECALL_LOST in request
    assert PRIVATE_ID not in request and PRIVATE_ERROR not in request and str(PRIVATE_SCORE) not in request


@pytest.mark.parametrize("reverse", [False, True])
def test_missing_relevant_recall_invalidates_all_metrics_even_with_an_earlier_loss(trial, reverse):
    before = measured([(1, 0.5, 100, False), (0.5, 0.5, 100, False)], [1, 0.25])
    after = measured([(0.75, 0.5, 90, False), (1, 0.5, 90, False)], [0.75, MISSING], reverse=reverse)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.reason_code == "inconsistent_metrics"
    assert cycle.candidate is None and cycle.case_changes is None


@pytest.mark.parametrize("reverse", [False, True])
def test_precision_loss_precedes_relevant_recall_loss(trial, reverse):
    before = measured([(1, 0.5, 100, False), (0.5, 0.5, 100, False)], [0.75, 0.25])
    after = measured([(1, 0.75, 90, False), (0.75, 0.25, 90, False)], [0.5, 0.5], reverse=reverse)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.reason_code == "case_precision_lost"


@pytest.mark.parametrize("value", [MISSING, False, 0, 1, "true", None, [True], {"ok": True}])
def test_history_does_not_attribute_the_new_rule_to_legacy_or_invalid_records(value):
    run = RunSummary(None, 1)
    data = {} if value is MISSING else {"preservar_recall_relevante_por_caso": value}
    run.add(entry(0, "inicio", data))
    assert "preserve_case_relevant_recall" not in run.result()


def test_request_discloses_the_rule_without_revealing_the_measured_values():
    baseline, _ = paired_measurements()
    request = rsi.metrics_request(baseline)
    assert "O recall das linhas relevantes de cada caso medido na base não pode diminuir." in request
    assert PRIVATE_ID not in request and str(PRIVATE_SCORE) not in request


@pytest.mark.parametrize("language,rule,reason", [
    ("pt", "O recall das linhas relevantes de nenhum caso medido na base pode diminuir.",
     "o candidato reduziu o recall das linhas relevantes de um caso da base"),
    ("en", "Relevant-line recall must not decrease for any case measured in the baseline.",
     "the candidate reduced relevant-line recall for a baseline case"),
])
def test_previews_show_the_rule_before_execution_and_translate_the_reason(environment, preview, language, rule, reason):
    args = args_cycle(environment, "--max-output", "1000", "--preview")
    with i18n.using(language), patch.object(rsi, "execute_cycle") as execute:
        code, output, error, prompts = call([*args, "--format", "json"])
        assert code == 0 and not error and not prompts
        assert json.loads(output)["preserve_case_relevant_recall"] is True
        code, output, error, prompts = call([*args, "--format", "text"])
        assert code == 0 and not error and not prompts and rule in output
        code, captured, _ = preview(PRODUCTION_DIFF.encode())
        assert code == 0 and json.loads(captured.out)["preserve_case_relevant_recall"] is True
        code, captured, _ = preview(PRODUCTION_DIFF.encode(), extra=("--format", "text"))
        assert code == 0 and rule in captured.out
        assert i18n.tr(rsi.CASE_RELEVANT_RECALL_LOST) == reason
        execute.assert_not_called()


@pytest.mark.parametrize("language,output_format", [("en", "json"), ("en", "text"), ("pt", "text")])
def test_local_report_prioritizes_relevant_line_loss_over_an_earlier_gain(
        environment, draft, monkeypatch, language, output_format):
    repo, _, profile = environment
    folder, cases, _ = draft
    write_rows(folder / "casos.jsonl", cases[::-1])
    rsi.seal_dataset(folder)
    before = checked_measurement((2 / 3, 1.0))
    after = checked_measurement((2 / 3, 1.0), reverse=True)
    before["casos"][0]["bracos"]["anaconda"].update(linhas=3, recall_relevantes=0.75)
    after["casos"][1]["bracos"]["anaconda"].update(linhas=2, recall_relevantes=0.5)
    after["casos"][0]["bracos"]["anaconda"]["bytes"] = 75
    after["agregados"]["geral"]["anaconda"]["bytes_total"] = 175
    evaluate = Mock(side_effect=[before, after])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "_test_candidate", Mock(return_value=[]))
    monkeypatch.setattr(rsi, "_apply_checked", Mock(return_value=[]))
    command, reply = local_command(repo, folder, profile, "--show-cases")
    command[command.index("--format") + 1] = output_format
    with i18n.using(language):
        code, out, err, _ = call([*command, "1"], [reply])
    assert code == 1 and evaluate.call_count == 2
    if output_format == "json":
        report = json.loads(out)
        assert report["reason"] == "case_relevant_recall_lost"
        assert report["preserve_case_relevant_recall"] is True
        change, = report["case_details"]
        assert change["line"] == 2
        assert change["baseline"]["relevant_recall"] == 0.75
        assert change["candidate"]["relevant_recall"] == 0.5
    elif language == "en":
        assert "Relevant-line recall 75.00%" in out and "Relevant-line recall 50.00%" in out
    else:
        assert "Recall das linhas relevantes 75,00%" in out and "Recall das linhas relevantes 50,00%" in out
        assert "Relevant-line recall" not in out
    records = json.dumps(journal(profile)) + json.dumps(ledger.patches(profile))
    assert '"relevant_recall"' not in records and '"case_details"' not in records
    for private in ("private-", "src/a.py", "src/b.py", "main.go"):
        assert private not in out + err + records
