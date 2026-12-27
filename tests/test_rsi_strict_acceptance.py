"""Reject regressions in paired RSI measurements, even when aggregates improve."""
from copy import deepcopy
from statistics import fmean

import pytest

from anaconda_harness import ledger, rsi
from tests.test_rsi import ab
from tests.test_rsi_decisions import trial


DISABLED_OPTIONS = {"preserve_complete": False, "no_new_failures": False}
OPTIONS = [
    pytest.param({}, id="defaults"),
    pytest.param(DISABLED_OPTIONS, id="legacy-options-false"),
]


def measurement(rows):
    """Create consistent A/B data from (recall, precision, bytes, failed) rows."""
    data = ab(0, 0.0, 0.0, 0, cases=len(rows))
    for case, (recall, precision, size, failed) in zip(data["casos"], rows, strict=True):
        arm = case["bracos"][rsi.ARM]
        arm.update(recall_essenciais=recall, precisao_relevantes=precision,
                   bytes=size, completo=recall == 1)
        if failed:
            assert (recall, precision, size) == (0, 0, 0)
            arm["erro"] = "synthetic selection failure"
    totals = {
        "completos": sum(recall == 1 for recall, _, _, _ in rows),
        "recall_essenciais_medio": fmean(recall for recall, _, _, _ in rows),
        "precisao_relevantes_media": fmean(precision for _, precision, _, _ in rows),
        "bytes_total": sum(size for _, _, size, _ in rows),
        "falhas": sum(failed for _, _, _, failed in rows),
    }
    data["agregados"]["geral"][rsi.ARM].update(totals)
    data["agregados"]["por_linguagem"]["py"][rsi.ARM].update(totals)
    return data


def run_measurements(trial, *measurements, **options):
    trial.evaluate.side_effect = [deepcopy(data) for data in measurements]
    return rsi.execute_cycle(
        trial.profile.parent / "repo", trial.profile.parent / "dev",
        generate_patch=trial.generate, evaluate=trial.evaluate, approve_patch=trial.review,
        budget=rsi.Budget(len(measurements) - 1, 10_000, 1.0, 60), data_dir=trial.profile,
        **options,
    )


@pytest.mark.parametrize("options", OPTIONS)
@pytest.mark.parametrize("candidate_recall", [0.75, 1.0], ids=["higher-recall", "more-complete"])
def test_precision_loss_is_rejected_even_when_higher_priority_metrics_improve(trial, options, candidate_recall):
    before = measurement([(1.0, 0.5, 100, False), (0.5, 0.5, 100, False)])
    after = measurement([(1.0, 0.1, 100, False), (candidate_recall, 0.1, 100, False)])

    report = run_measurements(trial, before, after, **options)
    result, = report.cycles
    assert (report.base.precision, result.candidate.precision) == (0.5, 0.1)
    assert result.candidate.essential_recall > report.base.essential_recall
    assert result.state == "REJEITADO"
    assert result.reasons == (rsi.LOWER_PRECISION,)


@pytest.mark.parametrize("precision", [0.1, 0.4999999991, 0.49999999999999994])
def test_precision_loss_cannot_be_offset_by_fewer_bytes(trial, precision):
    before = measurement([(1.0, 0.5, 100, False), (0.5, 0.5, 100, False)])
    after = measurement([(1.0, precision, 50, False), (0.5, precision, 50, False)])
    result, = run_measurements(trial, before, after).cycles
    assert result.state == "REJEITADO"
    assert result.reasons == (rsi.LOWER_PRECISION,)


@pytest.mark.parametrize("options", OPTIONS)
@pytest.mark.parametrize("down,up", [
    (0.49999999999999994, 0.5),
    (0.25, 0.75),
    (0.25, 1.0),
], ids=["one-ulp-hidden-in-mean", "precision-swap", "mean-increases"])
def test_one_precision_loss_prevents_approval_even_when_the_mean_does_not_drop(trial, options, down, up):
    before = measurement([(1, 0.5, 100, False), (0.5, 0.5, 100, False)])
    after = measurement([(1, down, 95, False), (0.75, up, 95, False)])
    after["casos"].reverse()

    report = run_measurements(trial, before, after, **options)
    result, = report.cycles
    assert result.candidate.precision >= report.base.precision
    assert result.candidate.essential_recall > report.base.essential_recall
    assert result.candidate.bytes < report.base.bytes
    assert result.state == "REJEITADO" and result.reasons == (rsi.CASE_PRECISION_LOST,)


@pytest.mark.parametrize("anonymous", [False, True])
def test_small_precision_gain_alone_does_not_lower_the_required_margin(trial, anonymous):
    before = measurement([(0.5, 0.5, 100, False)])
    after = measurement([(0.5, 0.5000000001, 100, False)])
    if anonymous:
        for data in (before, after):
            del data["casos"][0]["id"]
    result, = run_measurements(trial, before, after).cycles
    assert result.state == "REJEITADO" and result.reasons == (rsi.NO_IMPROVEMENT,)


def test_reordered_cases_with_different_precision_and_no_loss_can_improve(trial):
    before = measurement([(1, 1.0, 100, False), (0.5, 0.25, 100, False)])
    after = measurement([(1, 1.0, 100, False), (0.5, 0.5, 100, False)])
    after["casos"].reverse()
    result, = run_measurements(trial, before, after).cycles
    assert result.state == "VALIDADO" and result.reasons == ()


@pytest.mark.parametrize("options", OPTIONS)
def test_new_failure_cannot_be_hidden_by_recovery_of_another_empty_selection(trial, options):
    before = measurement([(0.0, 0.0, 0, True), (0.0, 0.0, 0, False), (0.5, 0.5, 100, False)])
    after = measurement([(0.0, 0.0, 0, False), (0.0, 0.0, 0, True), (0.5, 1.0, 90, False)])
    after["casos"].reverse()

    report = run_measurements(trial, before, after, **options)
    result, = report.cycles
    assert report.base.failures == result.candidate.failures == 1
    assert result.candidate.precision > report.base.precision
    assert result.case_changes == {"completed": 0, "lost": 0, "new_failures": 1, "recovered": 1}
    assert result.state == "REJEITADO" and result.reasons == (rsi.NEW_CASE_FAILURE,)


@pytest.mark.parametrize("reported,actual,rejected", [
    (0.5, 0.49999999999999994, True),
    (0.49999999999999994, 0.5, False),
])
def test_rounded_aggregate_cannot_conceal_or_invent_a_measured_precision_loss(trial, reported, actual, rejected):
    before = measurement([(1.0, 0.5, 100, False), (0.5, 0.5, 100, False)])
    after = measurement([(1.0, actual, 100, False), (0.75, actual, 100, False)])
    after["agregados"]["geral"][rsi.ARM]["precisao_relevantes_media"] = reported
    after["agregados"]["por_linguagem"]["py"][rsi.ARM]["precisao_relevantes_media"] = reported
    result, = run_measurements(trial, before, after).cycles
    assert result.candidate.precision == actual
    assert result.state == ("REJEITADO" if rejected else "VALIDADO")
    assert result.reasons == ((rsi.LOWER_PRECISION,) if rejected else ())


@pytest.mark.parametrize("options", OPTIONS)
def test_partial_case_loss_cannot_be_hidden_by_a_higher_average(trial, options):
    before = measurement([(1.0, 0.5, 100, False), (0.75, 0.5, 100, False), (0.25, 0.5, 100, False)])
    after = measurement([(1.0, 0.5, 100, False), (0.5, 0.5, 100, False), (0.75, 0.5, 100, False)])
    after["casos"].reverse()

    report = run_measurements(trial, before, after, **options)
    result, = report.cycles
    assert result.candidate.essential_recall > report.base.essential_recall
    assert result.case_changes == {"completed": 0, "lost": 0, "new_failures": 0, "recovered": 0}
    assert result.state == "REJEITADO" and result.reasons == (rsi.CASE_RECALL_LOST,)


@pytest.mark.parametrize("options", OPTIONS)
def test_more_complete_cases_do_not_hide_partial_recall_loss(trial, options):
    before, after = ab(5, 0.8, 0.5, 1000), ab(6, 0.8, 0.5, 1000)
    report = run_measurements(trial, before, after, **options)
    result, = report.cycles
    assert (report.base.complete, result.candidate.complete) == (5, 6)
    assert report.base.essential_recall == result.candidate.essential_recall == 0.8
    assert result.case_changes == {"completed": 1, "lost": 0, "new_failures": 0, "recovered": 0}
    assert result.state == "REJEITADO" and result.reasons == (rsi.CASE_RECALL_LOST,)


@pytest.mark.parametrize("options", OPTIONS)
@pytest.mark.parametrize("first_recall", [0.75, 0.9999999999], ids=["ordinary-loss", "rounded-tie"])
def test_complete_case_loss_is_rejected_even_when_more_cases_become_complete(trial, options, first_recall):
    before = measurement([(1.0, 0.5, 100, False), (0.5, 0.5, 100, False), (0.5, 0.5, 100, False)])
    after = measurement([(first_recall, 0.5, 100, False), (1.0, 0.5, 100, False), (1.0, 0.5, 100, False)])

    report = run_measurements(trial, before, after, **options)
    result, = report.cycles
    assert (report.base.complete, result.candidate.complete) == (1, 2)
    assert result.case_changes == {"completed": 2, "lost": 1, "new_failures": 0, "recovered": 0}
    assert result.state == "REJEITADO" and result.reasons == (rsi.COMPLETE_CASE_LOST,)


def test_complete_loss_reason_precedes_a_new_failure(trial):
    before = measurement([(1.0, 0.5, 100, False), (0.5, 0.5, 100, False),
                          (0.5, 0.5, 100, False), (0.0, 0.0, 0, True), (0.0, 0.0, 0, False)])
    after = measurement([(0.75, 0.5, 100, False), (1.0, 0.5, 100, False),
                         (1.0, 0.5, 100, False), (0.0, 0.0, 0, False), (0.0, 0.0, 0, True)])
    result, = run_measurements(trial, before, after, **DISABLED_OPTIONS).cycles
    assert result.case_changes == {"completed": 2, "lost": 1, "new_failures": 1, "recovered": 1}
    assert result.state == "REJEITADO" and result.reasons == (rsi.COMPLETE_CASE_LOST,)


@pytest.mark.parametrize("before,after,reason", [
    ([(0, 0, 0, False), (1, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(0, 0, 0, True), (1, 0.5, 100, False), (0.75, 0.5, 100, False)], "MORE_FAILURES"),
    ([(1, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(0.5, 0.5, 100, False), (0.75, 0.5, 100, False)], "FEWER_COMPLETE"),
    ([(1, 0.5, 100, False), (0.75, 0.5, 100, False), (0.5, 0.5, 100, False)],
     [(1, 0.5, 100, False), (0.5, 0.5, 100, False), (0.5, 0.5, 100, False)], "LOWER_RECALL"),
    ([(1, 0.5, 100, False), (0.75, 0.5, 100, False), (0.25, 0.5, 100, False)],
     [(1, 0.5, 100, False), (0.5, 0.5, 100, False), (0.5, 0.5, 100, False)], "NO_IMPROVEMENT"),
], ids=["more-failures", "fewer-complete", "lower-recall", "no-strict-gain"])
def test_existing_aggregate_rejections_take_precedence(trial, before, after, reason):
    result, = run_measurements(trial, measurement(before), measurement(after)).cycles
    assert result.state == "REJEITADO" and result.reasons == (getattr(rsi, reason),)


def test_precision_rejection_precedes_partial_case_recall_loss(trial):
    before = measurement([(1, 0.5, 100, False), (0.75, 0.5, 100, False), (0.25, 0.5, 100, False)])
    after = measurement([(1, 0.1, 100, False), (0.5, 0.1, 100, False), (0.75, 0.1, 100, False)])
    result, = run_measurements(trial, before, after).cycles
    assert result.state == "REJEITADO" and result.reasons == (rsi.LOWER_PRECISION,)


@pytest.mark.parametrize("after", [
    [(1, 0.5, 100, False), (1, 0.5, 100, False)],
    [(1, 0.5, 100, False), (0.75, 0.5, 125, False)],
    [(1, 0.5, 100, False), (0.5, 1.0, 125, False)],
    [(1, 0.5, 100, False), (0.5, 0.5, 90, False)],
], ids=["more-complete", "recall-gain", "precision-gain", "bytes-gain"])
def test_strict_gains_without_regressions_remain_accepted(trial, after):
    before = measurement([(1, 0.5, 100, False), (0.5, 0.5, 100, False)])
    result, = run_measurements(trial, before, measurement(after)).cycles
    assert result.state == "VALIDADO" and result.reasons == ()


def test_existing_failure_can_remain_when_another_case_improves(trial):
    before = measurement([(0, 0, 0, True), (0.5, 0.5, 100, False)])
    after = measurement([(0, 0, 0, True), (0.75, 0.5, 100, False)])
    result, = run_measurements(trial, before, after).cycles
    assert result.state == "VALIDADO" and result.reasons == ()


def test_recovery_without_metric_gain_is_not_a_strict_improvement(trial):
    before = measurement([(0, 0, 0, True), (0.5, 0.5, 100, False)])
    after = measurement([(0, 0, 0, False), (0.5, 0.5, 100, False)])
    result, = run_measurements(trial, before, after).cycles
    assert result.state == "REJEITADO" and result.reasons == (rsi.NO_IMPROVEMENT,)


def test_rejected_regression_does_not_prevent_a_later_real_gain(trial):
    before = measurement([(1, 0.5, 100, False), (0.75, 0.5, 100, False), (0.25, 0.5, 100, False)])
    regression = measurement([(1, 0.5, 100, False), (0.5, 0.5, 100, False), (0.75, 0.5, 100, False)])
    improved = measurement([(1, 0.5, 100, False), (0.75, 0.5, 100, False), (0.5, 0.5, 100, False)])
    regression["casos"].reverse()

    first, second = run_measurements(trial, before, regression, improved).cycles
    assert first.state == "REJEITADO" and first.reasons == (rsi.CASE_RECALL_LOST,)
    assert second.state == "VALIDADO" and second.reasons == ()
    assert ledger.patch_record(trial.profile, first.patch_id)["estado"] == "REJEITADO"
    assert ledger.patch_record(trial.profile, second.patch_id)["estado"] == "VALIDADO"
