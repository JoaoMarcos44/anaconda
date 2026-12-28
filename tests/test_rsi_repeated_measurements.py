"""Repeated RSI measurements must agree by case without leaking case data."""
from contextlib import contextmanager
from copy import deepcopy
import shutil
from unittest.mock import Mock

import pytest

from anaconda_harness import ledger, rsi
from anaconda_harness.rsi_history import RunSummary
from tests.test_rsi import CASE_SECRET, ab, journal
from tests.test_rsi_decisions import trial


PRIVATE = "SENTINELA_DADO_PRIVADO_9f37"
UNSET = object()


def measurement(*, candidate=False):
    data = ab(6, 0.85, 0.5, 1000) if candidate else ab(5, 0.8, 0.5, 1000)
    for case in data["casos"]:
        case["defeito"] = PRIVATE
    return data


def run(trial, measurements=UNSET, *, cycles=1, **extra):
    root = trial.profile.parent
    options = {} if measurements is UNSET else {"measurements": measurements}
    return rsi.execute_cycle(
        root / "repo", root / "dev", generate_patch=trial.generate, evaluate=trial.evaluate,
        approve_patch=trial.review, budget=rsi.Budget(cycles, 10_000, 1.0, 60),
        data_dir=trial.profile, **options, **extra,
    )


def skip_suite(monkeypatch):
    suite = Mock(return_value=[])
    monkeypatch.setattr(rsi, "_test_candidate", suite)
    return suite


def changed_case(original, change):
    data = deepcopy(original)
    arms = [case["bracos"]["anaconda"] for case in data["casos"]]
    if change == "completeness":
        for field in ("completo", "recall_essenciais"):
            arms[0][field], arms[6][field] = arms[6][field], arms[0][field]
    elif change == "recall":
        arms[6]["recall_essenciais"] -= 0.125
        arms[7]["recall_essenciais"] += 0.125
    elif change == "precision":
        arms[0]["precisao_relevantes"] = 0.25
        arms[1]["precisao_relevantes"] = 0.75
    elif change == "bytes":
        arms[0]["bytes"] += 1
        arms[1]["bytes"] -= 1
    else:
        field, value = {
            "optional_recall": ("recall_relevantes", 0.5),
            "optional_tokens": ("tokens_aprox", 25),
            "optional_line_bytes": ("bytes_linhas", 100),
            "optional_lines": ("linhas", 2),
            "optional_prompt_bytes": ("bytes_prompt", 100),
        }[change]
        arms[0][field] = value
    return data


CHANGES = [
    "completeness", "recall", "precision", "bytes", "optional_recall", "optional_tokens",
    "optional_line_bytes", "optional_lines", "optional_prompt_bytes",
]


def assert_valid_equal_aggregates(first, second):
    assert first["casos"] != second["casos"]
    assert first["agregados"] == second["agregados"]
    assert rsi.Metrics.from_ab(first) == rsi.Metrics.from_ab(second)
    rsi.check_breakdown(first)
    rsi.check_breakdown(second)


def assert_private(trial, *values):
    text = rsi.journal_path(trial.profile).read_text(encoding="utf-8")
    text += " ".join(str(value) for value in values)
    assert CASE_SECRET not in text
    assert PRIVATE not in text


@pytest.mark.parametrize("measurements, count", [
    (UNSET, 1), (1, 1), (2, 2), (3, 3), (4, 4), (5, 5),
], ids=["default", "one", "two", "three", "four", "five"])
def test_valid_counts_measure_each_phase_and_generate_once(trial, monkeypatch, measurements, count):
    suite = skip_suite(monkeypatch)
    base, candidate = measurement(), measurement(candidate=True)
    trial.evaluate.side_effect = [deepcopy(base) for _ in range(count)] + [
        deepcopy(candidate) for _ in range(count)
    ]

    report = run(trial, measurements)

    [cycle] = report.cycles
    assert cycle.state == "VALIDADO"
    assert report.base == rsi.Metrics.from_ab(base)
    assert cycle.candidate == rsi.Metrics.from_ab(candidate)
    assert trial.evaluate.call_count == trial.worktree.call_count == 2 * count
    trial.generate.assert_called_once()
    trial.review.assert_called_once()
    suite.assert_called_once()
    assert_private(trial, trial.generate.call_args.args[0])


@pytest.mark.parametrize("measurements", [True, False, 0, -1, 6, 1.0, 2.5, "2", None, [], {}])
def test_invalid_counts_are_rejected_before_evaluation(trial, measurements):
    with pytest.raises(ValueError):
        run(trial, measurements)
    trial.evaluate.assert_not_called()
    trial.generate.assert_not_called()
    trial.review.assert_not_called()
    trial.suite.assert_not_called()


def test_reordering_cases_by_id_is_stable_in_both_phases(trial, monkeypatch):
    suite = skip_suite(monkeypatch)
    base, candidate = measurement(), measurement(candidate=True)
    base_reordered, candidate_reordered = deepcopy(base), deepcopy(candidate)
    base_reordered["casos"].reverse()
    candidate_reordered["casos"].reverse()
    trial.evaluate.side_effect = [base, base_reordered, candidate, candidate_reordered]

    report = run(trial, 2)

    assert len(report.cycles) == 1 and report.cycles[0].state == "VALIDADO"
    assert report.cycles[0].candidate == rsi.Metrics.from_ab(candidate)
    trial.generate.assert_called_once()
    trial.review.assert_called_once()
    suite.assert_called_once()
    assert_private(trial, trial.generate.call_args.args[0])


@pytest.mark.parametrize("change", CHANGES)
def test_unstable_baseline_stops_before_the_provider(trial, monkeypatch, change):
    suite = skip_suite(monkeypatch)
    first = measurement()
    second = changed_case(first, change)
    assert_valid_equal_aggregates(first, second)
    trial.evaluate.side_effect = [first, second]

    with pytest.raises(rsi.UnstableMeasurement) as caught:
        run(trial, 2, cycles=3)

    assert isinstance(caught.value, ValueError)
    assert trial.evaluate.call_count == 2
    trial.generate.assert_not_called()
    trial.review.assert_not_called()
    suite.assert_not_called()
    assert [entry["tipo"] for entry in journal(trial.profile)] == ["inicio", "abortado"]
    assert_private(trial, caught.value)


@pytest.mark.parametrize("change", CHANGES)
def test_unstable_candidate_is_rejected_without_another_proposal(trial, monkeypatch, change):
    suite = skip_suite(monkeypatch)
    base, first = measurement(), measurement(candidate=True)
    second = changed_case(first, change)
    assert_valid_equal_aggregates(first, second)
    trial.evaluate.side_effect = [base, deepcopy(base), first, second] + [deepcopy(first) for _ in range(12)]

    report = run(trial, 2, cycles=3)

    [cycle] = report.cycles
    assert cycle.state == "REJEITADO"
    assert cycle.reason_code == "unstable_measurement"
    assert cycle.candidate is None
    assert trial.evaluate.call_count == 4
    trial.generate.assert_called_once()
    trial.review.assert_called_once()
    suite.assert_called_once()
    entries = journal(trial.profile)
    assert [entry["tipo"] for entry in entries] == ["inicio", "base", "ciclo", "fim"]
    assert entries[2]["dados"].get("metricas_candidato") is None
    assert ledger.patch_record(trial.profile, cycle.patch_id)["desfechos"].get("metricas_candidato") is None
    assert_private(trial, cycle.reasons, trial.generate.call_args.args[0])


def test_repeated_evaluations_use_clean_copies_with_the_diff_applied_each_time(trial, monkeypatch, tmp_path):
    suite = skip_suite(monkeypatch)
    created, observations = [], []

    @contextmanager
    def worktree(_repo, _commit):
        path = tmp_path / f"measurement-copy-{len(created)}"
        path.mkdir()
        created.append(path)
        try:
            yield path
        finally:
            shutil.rmtree(path)

    def apply(path, _diff):
        (path / "candidate").touch()
        return []

    def evaluate(_evaluator, path, _dev):
        marker = path / "evaluation-side-effect"
        candidate = (path / "candidate").exists()
        observations.append((candidate, marker.exists()))
        marker.write_text(PRIVATE, encoding="utf-8")
        return measurement(candidate=candidate)

    monkeypatch.setattr(rsi, "with_worktree", worktree)
    trial.apply.side_effect = apply
    trial.evaluate.side_effect = evaluate

    report = run(trial, 3)

    assert report.cycles[0].state == "VALIDADO"
    assert observations == [(False, False)] * 3 + [(True, False)] * 3
    assert len(created) == len(set(created)) == 6
    assert all(not path.exists() for path in created)
    trial.generate.assert_called_once()
    trial.review.assert_called_once()
    suite.assert_called_once()
    assert_private(trial)


def test_repeating_measurements_does_not_repeat_the_suite(trial):
    base, candidate = measurement(), measurement(candidate=True)
    trial.evaluate.side_effect = [deepcopy(base) for _ in range(3)] + [
        deepcopy(candidate) for _ in range(3)
    ]

    report = run(trial, 3)

    assert report.cycles[0].state == "VALIDADO"
    assert trial.evaluate.call_count == 6
    trial.generate.assert_called_once()
    trial.review.assert_called_once()
    # The existing suite gate executes the candidate and comparison baseline once each.
    assert trial.suite.call_count == 2


@pytest.mark.parametrize("stage", ["create", "apply", "cleanup"])
@pytest.mark.parametrize("count", [1, 2])
def test_checkout_errors_abort_instead_of_requesting_another_proposal(trial, monkeypatch, stage, count):
    skip_suite(monkeypatch)
    counter = 0

    @contextmanager
    def checkout(_repo, _commit):
        nonlocal counter
        counter += 1
        if counter > count and stage == "create":
            raise OSError(PRIVATE)
        yield trial.profile.parent
        if counter > count and stage == "cleanup":
            raise OSError(PRIVATE)

    monkeypatch.setattr(rsi, "with_worktree", checkout)
    if stage == "apply":
        trial.apply.side_effect = OSError(PRIVATE)
    with pytest.raises(OSError):
        run(trial, count, cycles=3)
    trial.generate.assert_called_once()
    assert journal(trial.profile)[-1]["tipo"] == "abortado"
    assert_private(trial)


@pytest.mark.parametrize("field", ["reference", "budget", "reused-result", "failure"])
def test_every_repetition_checks_reference_identity_and_snapshots_the_previous_result(trial, field):
    data = measurement()
    if field == "failure":
        data = ab(5, 0.8, 0.5, 1000, failures=1)

    def evaluate(*_args):
        if trial.evaluate.call_count == 3:
            if field == "reference":
                data["agregados"]["geral"]["arquivo_alvo"]["bytes_total"] += 1
            elif field == "budget":
                data["orcamento_bytes"] = 1000
            elif field == "failure":
                rows = data["casos"]
                rows[-2]["bracos"]["anaconda"]["erro"] = rows[-1]["bracos"]["anaconda"].pop("erro")
            else:
                data.update(changed_case(data, "bytes"))
        return data

    trial.evaluate.side_effect = evaluate
    with pytest.raises(rsi.UnstableMeasurement) as caught:
        run(trial, 4)
    assert trial.evaluate.call_count == 3
    trial.generate.assert_not_called()
    assert_private(trial, caught.value)


def test_raw_error_messages_may_change_without_changing_the_measurement(trial, monkeypatch):
    skip_suite(monkeypatch)
    base = ab(5, 0.8, 0.5, 1000, failures=1)
    other = deepcopy(base)
    other["casos"][-1]["bracos"]["anaconda"]["erro"] = PRIVATE
    candidate = ab(6, 0.85, 0.5, 1000)
    trial.evaluate.side_effect = [base, other, candidate, deepcopy(candidate)]
    report = run(trial, 2)
    assert report.cycles[0].state == "VALIDADO"
    assert_private(trial, trial.generate.call_args.args[0])


def test_verified_journal_records_requested_count_and_instability_without_fingerprints(trial, monkeypatch):
    skip_suite(monkeypatch)
    before, after = measurement(), measurement(candidate=True)
    trial.evaluate.side_effect = [before, deepcopy(before), after, changed_case(after, "bytes")]
    report = run(trial, 2, cycles=3)
    assert report.stop == "medicao_instavel"
    history = RunSummary(None, 2)
    for event in journal(trial.profile):
        history.add(event)
    run_info = history.result()
    assert run_info["measurements"] == 2 and run_info["stop"] == report.stop
    assert run_info["rejected"] == 1 and run_info["validated"] == 0
    assert rsi.verify_journal(rsi.journal_path(trial.profile)) == 4
    assert_private(trial, run_info)


@pytest.mark.parametrize("stage", ["baseline", "candidate"])
def test_elapsed_time_is_shared_by_every_repetition(trial, monkeypatch, stage):
    skip_suite(monkeypatch)
    elapsed = 0
    late = 2 if stage == "baseline" else 4

    def evaluate(*_):
        nonlocal elapsed
        elapsed += 60 / late
        return measurement(candidate=trial.evaluate.call_count > 2)

    trial.evaluate.side_effect = evaluate
    report = run(trial, 2, cycles=3, clock=lambda: elapsed)
    assert report.stop == "prazo"
    assert trial.evaluate.call_count == late
    if stage == "baseline":
        assert report.base is None and report.cycles == ()
        trial.generate.assert_not_called()
    else:
        [cycle] = report.cycles
        assert cycle.candidate is None and cycle.reason_code == "deadline"
        trial.generate.assert_called_once()
    assert_private(trial)


@pytest.mark.parametrize("change", ["reference", "case_id", "budget", "measurement_error", "bad_aggregate"])
def test_a_later_incompatible_candidate_result_cannot_trigger_a_second_proposal(trial, monkeypatch, change):
    skip_suite(monkeypatch)
    before, after = measurement(), measurement(candidate=True)
    second = deepcopy(after)
    if change == "reference":
        second["agregados"]["geral"]["arquivo_alvo"]["bytes_total"] += 1
    elif change == "case_id":
        second["casos"][0]["id"] = PRIVATE
    elif change == "budget":
        second["orcamento_bytes"] = 5000
    elif change == "bad_aggregate":
        second["agregados"]["geral"]["anaconda"]["bytes_total"] -= 1
    else:
        second = RuntimeError(PRIVATE)
    trial.evaluate.side_effect = [before, before, after, second, after, after]
    report = run(trial, 2, cycles=2)
    assert report.stop == "medicao_instavel"
    [cycle] = report.cycles
    assert cycle.reason_code == "unstable_measurement" and cycle.candidate is None
    trial.generate.assert_called_once()
    assert trial.evaluate.call_count == 4
    assert_private(trial, report)


def test_repeated_candidate_with_wrong_references_still_fails_on_first_measurement(trial, monkeypatch):
    skip_suite(monkeypatch)
    before, after = measurement(), measurement(candidate=True)
    after["agregados"]["geral"]["arquivo_alvo"]["bytes_total"] += 1
    trial.evaluate.side_effect = [before, before, after]
    report = run(trial, 2)
    [cycle] = report.cycles
    assert cycle.reason_code == "scale_changed" and cycle.candidate is None
    assert trial.evaluate.call_count == 3


@pytest.mark.parametrize("stage", ["outside_worktree", "reapply"])
def test_a_later_failed_copy_cannot_trigger_another_proposal(trial, monkeypatch, stage):
    skip_suite(monkeypatch)
    before, after = measurement(), measurement(candidate=True)
    trial.evaluate.side_effect = [before, before, after, rsi.OutsideWorktree(PRIVATE), after, after]
    if stage == "reapply":
        trial.apply.side_effect = [[], ["git apply --check falhou no worktree descartável"], [], []]
    report = run(trial, 2, cycles=2)
    assert report.stop == "medicao_instavel"
    [cycle] = report.cycles
    assert cycle.reason_code == "unstable_measurement" and cycle.candidate is None
    assert trial.evaluate.call_count == (4 if stage == "outside_worktree" else 3)
    trial.generate.assert_called_once()
    assert_private(trial, report)


def test_first_candidate_exit_97_is_still_a_candidate_only_rejection(trial, monkeypatch):
    skip_suite(monkeypatch)
    before, after = measurement(), measurement(candidate=True)
    trial.evaluate.side_effect = [before, before, rsi.OutsideWorktree(PRIVATE), after, after]
    report = run(trial, 2, cycles=2)
    first, second = report.cycles
    assert first.reason_code == "outside_worktree" and first.candidate is None
    assert second.state == "VALIDADO" and second.candidate == rsi.Metrics.from_ab(after)
    assert trial.generate.call_count == 2
    assert_private(trial, report)


@pytest.mark.parametrize("stage", ["baseline", "candidate"])
@pytest.mark.parametrize("changed", ["evaluator", "dataset"])
def test_integrity_violation_during_a_later_measurement_always_aborts(trial, monkeypatch, stage, changed):
    skip_suite(monkeypatch)
    stop_at = 2 if stage == "baseline" else 4

    def evaluate(evaluator, _worktree, dev_set):
        if trial.evaluate.call_count == stop_at:
            target = evaluator if changed == "evaluator" else dev_set / "case.txt"
            target.write_text(PRIVATE, encoding="utf-8")
            raise rsi.OutsideWorktree(PRIVATE)
        return measurement(candidate=trial.evaluate.call_count > 2)

    trial.evaluate.side_effect = evaluate
    with pytest.raises(rsi.IntegrityViolation) as caught:
        run(trial, 2, cycles=2)
    assert not isinstance(caught.value, rsi.OutsideWorktree)
    assert trial.evaluate.call_count == stop_at
    assert trial.generate.call_count == (stage == "candidate")
    assert journal(trial.profile)[-1]["tipo"] == "abortado"
    assert_private(trial, caught.value)


@pytest.mark.parametrize("value", [True, False, 0, -1, 6, 2.0, "3", None, [], {}])
def test_history_never_claims_an_invalid_measurement_count(value):
    summary = RunSummary(None, 1)
    summary.add({"seq": 0, "tipo": "inicio", "dados": {"medicoes": value}})
    assert "measurements" not in summary.result()
