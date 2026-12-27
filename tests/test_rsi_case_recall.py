"""Exercise mandatory per-case essential recall checks without exposing case data."""
from copy import deepcopy
import json
from statistics import fmean
from unittest.mock import patch

import pytest

from anaconda_harness import i18n, ledger, rsi
from anaconda_harness.rsi_history import RunSummary
from tests.test_rsi import ab, args_cycle, call, environment, journal
from tests.test_rsi_decisions import trial
from tests.test_rsi_local_preview import PRODUCTION_DIFF, preview
from tests.test_rsi_pairing import BASE as HISTORY_BASE, CANDIDATE as HISTORY_CANDIDATE, CHANGES, entry


PRIVATE_ID = "synthetic-recall-private-case-"
PRIVATE_ERROR = "synthetic-private-recall-error"
PRIVATE_RECALL = 0.613579133
NO_TRANSITIONS = {"completed": 0, "lost": 0, "new_failures": 0, "recovered": 0}


def measurement(recalls, *, size=1000, failed=(), reverse=False, anonymous=False):
    """Make valid A/B aggregates while controlling paired scores independently."""
    data = ab(0, 0.0, 0.5, size, cases=len(recalls))
    for index, (case, recall) in enumerate(zip(data["casos"], recalls, strict=True)):
        if anonymous:
            assert len(recalls) == 1
            del case["id"]
        else:
            case["id"] = f"{PRIVATE_ID}{index:02}"
        arm = case["bracos"]["anaconda"]
        arm.update(completo=recall == 1, recall_essenciais=recall)
        if index in failed:
            arm["erro"] = PRIVATE_ERROR
    for overall in (data["agregados"]["geral"]["anaconda"],
                    data["agregados"]["por_linguagem"]["py"]["anaconda"]):
        overall.update(completos=sum(recall == 1 for recall in recalls),
                       recall_essenciais_medio=fmean(recalls), falhas=len(failed))
    if reverse:
        data["casos"].reverse()
    return data


def run_measurements(trial, before, after, **options):
    trial.evaluate.side_effect = [deepcopy(before), deepcopy(after)]
    return rsi.execute_cycle(
        trial.profile.parent / "repo", trial.profile.parent / "dev",
        generate_patch=trial.generate, evaluate=trial.evaluate, approve_patch=trial.review,
        budget=rsi.Budget(1, 10_000, 1.0, 60), data_dir=trial.profile, **options,
    )


def run_summary(profile):
    summary = RunSummary(None, 1)
    for item in journal(profile):
        summary.add(item)
    return summary.result()


@pytest.mark.parametrize("legacy", [None, False, True], ids=["default", "legacy-false", "legacy-true"])
def test_partial_recall_loss_blocks_an_improved_average(trial, legacy):
    before = measurement([1.0] * 5 + [PRIVATE_RECALL, 0.25, 0.5, 0.5, 0.5], failed=(9,))
    after = measurement([1.0] * 5 + [0.5, 0.75, 0.5, 0.5, 0.5], size=900, failed=(9,), reverse=True)
    options = {} if legacy is None else {"preserve_complete": legacy, "no_new_failures": legacy}
    report = run_measurements(trial, before, after, **options)
    cycle, = report.cycles
    entries = journal(trial.profile)
    start, = [item["dados"] for item in entries if item["tipo"] == "inicio"]
    recorded, = [item["dados"] for item in entries if item["tipo"] == "ciclo"]
    patch_record = ledger.patch_record(trial.profile, cycle.patch_id)

    assert rsi.Guard().decide(report.base, cycle.candidate)[0] is True
    assert cycle.case_changes == recorded["mudancas_casos"] == NO_TRANSITIONS
    assert patch_record["desfechos"]["mudancas_casos"] == NO_TRANSITIONS
    summary = run_summary(trial.profile)
    assert summary["recent"][0]["case_changes"] == NO_TRANSITIONS
    for key in ("preservar_recall_por_caso", "preservar_completos", "sem_novas_falhas", "preservar_precisao"):
        assert start[key] is True
        assert patch_record["desfechos"][key] is True
    for key in ("preserve_case_recall", "preserve_complete", "no_new_failures", "preserve_precision"):
        assert summary[key] is True
    assert cycle.state == recorded["estado"] == patch_record["estado"] == "REJEITADO"
    assert cycle.reasons == (rsi.CASE_RECALL_LOST,)
    assert cycle.reason_code == summary["recent"][0]["reason"] == "case_recall_lost"

    outputs = (trial.generate.call_args.args[0], json.dumps(entries, ensure_ascii=False),
               json.dumps(ledger.patches(trial.profile), ensure_ascii=False), json.dumps(summary))
    for output in outputs:
        assert PRIVATE_ID not in output and PRIVATE_ERROR not in output
        assert str(PRIVATE_RECALL) not in output
        assert '"recall_essenciais"' not in output and '"missing_lines"' not in output


def test_reordered_improved_cases_remain_accepted(trial):
    before = measurement([1.0] * 5 + [0.25, 0.5, 0.75, 0.5, 0.5])
    after = measurement([1.0] * 5 + [0.30, 0.5, 0.75, 0.55, 0.5], size=900, reverse=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.case_changes == NO_TRANSITIONS


@pytest.mark.parametrize("before_recall,after_recall,rejected", [
    (0.5, 0.5, False),
    (0.5000000004, 0.5, True),
    (0.5000000000000001, 0.5, True),
    (0.5, 0.5000000000000001, False),
    (0.50000000051, 0.50000000049, True),
], ids=["equal", "rounded-tie", "one-ulp-loss", "one-ulp-gain", "crosses-rounding-boundary"])
def test_byte_savings_cannot_hide_a_recall_loss_even_if_rounded_scores_tie(
        trial, before_recall, after_recall, rejected):
    before = measurement([1.0] * 5 + [before_recall] + [0.5] * 4)
    after = measurement([1.0] * 5 + [after_recall] + [0.5] * 4, size=900)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.case_changes == NO_TRANSITIONS
    assert cycle.state == ("REJEITADO" if rejected else "VALIDADO")
    assert cycle.reasons == ((rsi.CASE_RECALL_LOST,) if rejected else ())


@pytest.mark.parametrize("preserve_complete", [False, True])
def test_complete_case_loss_is_never_hidden_by_rounding_and_existing_rule_takes_precedence(
        trial, preserve_complete):
    before = measurement([1.0] * 5 + [0.5] * 5)
    after = measurement([0.9999999999] + [1.0] * 5 + [0.5] * 4, size=900)
    report = run_measurements(trial, before, after, preserve_complete=preserve_complete)
    cycle, = report.cycles
    assert rsi.Guard().decide(report.base, cycle.candidate)[0] is True
    assert cycle.case_changes == {"completed": 1, "lost": 1, "new_failures": 0, "recovered": 0}
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.COMPLETE_CASE_LOST,)


def test_existing_failure_rule_precedes_the_new_recall_rule(trial):
    before = measurement([1.0] * 5 + [0.75, 0.25, 0.5, 0.5, 0.5], failed=(9,))
    after = measurement([1.0] * 5 + [0.5, 0.75, 0.5, 0.5, 0.5], size=900, failed=(8,))
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.case_changes == {"completed": 0, "lost": 0, "new_failures": 1, "recovered": 1}
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.NEW_CASE_FAILURE,)


def test_aggregate_guard_precedes_the_new_recall_rule(trial):
    before = measurement([1.0] * 5 + [0.75, 0.5, 0.5, 0.5, 0.5])
    after = measurement([1.0] * 5 + [0.5, 0.5, 0.5, 0.5, 0.5], size=900)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.LOWER_RECALL,)


def test_changed_case_identity_is_rejected_without_disclosing_it(trial):
    before = measurement([1.0] * 5 + [0.5] * 5)
    after = measurement([1.0] * 5 + [0.75] + [0.5] * 4, size=900)
    after["casos"][0]["id"] = "synthetic-unexpected-private-case"
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "REJEITADO" and cycle.candidate is None
    outputs = json.dumps(journal(trial.profile)) + json.dumps(ledger.patches(trial.profile))
    assert PRIVATE_ID not in outputs and "synthetic-unexpected-private-case" not in outputs


def test_single_legacy_case_without_id_can_improve(trial):
    before = measurement([0.5], anonymous=True)
    after = measurement([0.75], size=900, anonymous=True)
    cycle, = run_measurements(trial, before, after).cycles
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.case_changes == NO_TRANSITIONS


def test_request_states_all_mandatory_rules_without_individual_scores():
    data = measurement([1.0] * 5 + [PRIVATE_RECALL, 0.25, 0.5, 0.5, 0.5])
    default = rsi.metrics_request(data)
    assert default == rsi.metrics_request(data, preserve_complete=False, no_new_failures=False)
    assert "O recall essencial de cada caso precisa ser igual ou superior ao da base." in default
    assert "A precisão média não pode diminuir." in default
    assert PRIVATE_ID not in default and str(PRIVATE_RECALL) not in default


def test_known_recall_rejection_is_translated():
    with i18n.using("en"):
        assert i18n.tr(rsi.CASE_RECALL_LOST) == "the candidate reduced essential recall for a baseline case"
    with i18n.using("pt"):
        assert i18n.tr(rsi.CASE_RECALL_LOST) == "o candidato reduziu o recall essencial de um caso da base"


def test_old_journal_keeps_the_original_four_case_counts():
    summary = RunSummary(None, 1)
    for item in [entry(0, "inicio"), entry(1, "base", {"metricas": HISTORY_BASE}),
                 entry(2, "ciclo", {"estado": "VALIDADO", "metricas_base": HISTORY_BASE,
                                     "metricas_candidato": HISTORY_CANDIDATE, "mudancas_casos": CHANGES})]:
        summary.add(item)
    result = summary.result()
    assert "preserve_case_recall" not in result
    assert "preserve_precision" not in result
    assert result["recent"][0]["case_changes"] == CHANGES


@pytest.mark.parametrize("value", [0, 1, "true", None, [True], {"ok": True}])
def test_history_requires_an_explicit_boolean_to_show_the_rule(value):
    summary = RunSummary(None, 1)
    summary.add(entry(0, "inicio", {"preservar_recall_por_caso": value, "preservar_precisao": value}))
    assert "preserve_case_recall" not in summary.result()
    assert "preserve_precision" not in summary.result()


def test_scores_are_compared_to_the_baseline_on_every_attempt(trial):
    before = measurement([1.0, 0.75, 0.25])
    regression = measurement([1.0, 0.5, 0.75], reverse=True)
    improved = measurement([1.0, 0.75, 0.5], size=900)
    trial.evaluate.side_effect = [before, regression, improved]
    report = rsi.execute_cycle(
        trial.profile.parent / "repo", trial.profile.parent / "dev",
        generate_patch=trial.generate, evaluate=trial.evaluate, approve_patch=trial.review,
        budget=rsi.Budget(2, 10_000, 1.0, 60), data_dir=trial.profile,
    )
    first, second = report.cycles
    assert first.reasons == (rsi.CASE_RECALL_LOST,)
    assert second.state == "VALIDADO" and second.reasons == ()
    retry = trial.generate.call_args_list[1].args[0]
    assert rsi.CASE_RECALL_LOST in retry and PRIVATE_ID not in retry


@pytest.mark.parametrize("language", ["pt", "en"])
def test_cycle_preview_and_execution_apply_every_rule_by_default(environment, language):
    report = rsi.Report(rsi.Metrics(5, 0.8, 0.5, 1000), (), "max_ciclos", 0, 0.0)
    args = args_cycle(environment, "--max-output", "1000")
    with i18n.using(language), patch.object(rsi, "execute_cycle", return_value=report) as execute:
        code, output, error, prompts = call([*args, "--preview", "--format", "json"])
        assert code == 0 and not error and not prompts
        for key in ("preserve_case_recall", "preserve_complete", "no_new_failures", "preserve_precision"):
            assert json.loads(output)[key] is True
        execute.assert_not_called()
        code, _, error, _ = call([*args, "--authorized"], ["RSI"])
    assert code == 0 and not error
    assert execute.call_args.kwargs["preserve_complete"] is True
    assert execute.call_args.kwargs["no_new_failures"] is True


def test_local_diff_preview_reports_the_rules_by_default_without_running_it(preview):
    code, captured, _ = preview(PRODUCTION_DIFF.encode())
    assert code == 0
    for key in ("preserve_case_recall", "preserve_complete", "no_new_failures", "preserve_precision"):
        assert json.loads(captured.out)[key] is True


@pytest.mark.parametrize("language, message", [
    ("pt", "O recall essencial de nenhum caso pode diminuir."),
    ("en", "Essential recall must not decrease for any case."),
])
def test_local_preview_explains_the_active_rule(preview, language, message):
    with i18n.using(language):
        code, captured, _ = preview(PRODUCTION_DIFF.encode(), extra=("--format", "text"))
    assert code == 0 and message in captured.out
