"""Compare individual RSI outcomes without exposing case identities or errors."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, ledger, rsi
from tests.test_rsi import Fakes, SUITE_OK, ab, args_cycle, call, diff_level, environment, journal


BASE_ERROR = "raw-synthetic-base-error-73"
CANDIDATE_ERROR = "raw-synthetic-candidate-error-41"


def measurements(*, lost):
    """Keep valid aggregates and reference data while changing cases by identity."""
    failures = 1 if lost else 0
    base = ab(5, 0.8, 0.5, 1000, failures=failures)
    candidate = ab(6, 0.8, 0.5, 1000, failures=failures)
    for index in range(10):
        identity = f"synthetic-private-case-{index:02}"
        base["casos"][index]["id"] = identity
        candidate["casos"][index]["id"] = identity
    if lost:
        base["casos"][9]["bracos"]["anaconda"]["erro"] = BASE_ERROR
        # Previously complete case 4 becomes incomplete; cases 5 and 6 become complete.
        arms = [case["bracos"]["anaconda"] for case in candidate["casos"]]
        candidate["casos"][4]["bracos"]["anaconda"] = arms[6]
        candidate["casos"][6]["bracos"]["anaconda"] = arms[4]
        del candidate["casos"][9]["bracos"]["anaconda"]["erro"]
        candidate["casos"][8]["bracos"]["anaconda"]["erro"] = CANDIDATE_ERROR
    order = (9, 1, 5, 0, 7, 3, 6, 2, 8, 4)
    candidate["casos"] = [candidate["casos"][index] for index in order]
    return base, candidate


def run(environment, monkeypatch, *, lost=True, preserve=None, cycles=1, suite_code=0):
    repo, dev, profile = environment
    base, candidate = measurements(lost=lost)
    fake = Fakes(diff_level(complete=6))
    suite = Mock(return_value=SimpleNamespace(code=suite_code, timed_out=False))
    monkeypatch.setattr(rsi, "execute", suite)

    def evaluate(evaluator, worktree, dev_set):
        observed = fake.evaluate(evaluator, worktree, dev_set)
        complete = observed["agregados"]["geral"]["anaconda"]["completos"]
        return deepcopy(base if complete == 5 else candidate)

    options = {} if preserve is None else {"preserve_complete": preserve}
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=evaluate,
                               approve_patch=lambda *_: True, budget=rsi.Budget(cycles, 10_000, 1.0, 600),
                               data_dir=profile, command_suite=SUITE_OK, **options)
    return SimpleNamespace(report=report, fake=fake, suite=suite, base=base, candidate=candidate, profile=profile)


def assert_private(trial):
    hidden = [case["id"] for case in trial.base["casos"]] + [BASE_ERROR, CANDIDATE_ERROR]
    texts = [*trial.fake.requests, json.dumps(journal(trial.profile), ensure_ascii=False),
             json.dumps(ledger.patches(trial.profile), ensure_ascii=False)]
    for text in texts:
        assert all(value not in text for value in hidden)


@pytest.mark.parametrize("preserve", [None, False, True], ids=["default", "disabled", "enabled"])
def test_preserving_complete_cases_is_optional_and_counts_by_id(environment, monkeypatch, preserve):
    trial = run(environment, monkeypatch, preserve=preserve, cycles=1 if preserve is None else 2)
    report = trial.report
    base = rsi.Metrics.from_ab(trial.base)
    candidate = rsi.Metrics.from_ab(trial.candidate)
    counts = {"completed": 2, "lost": 1, "new_failures": 1, "recovered": 1}
    assert rsi.Guard().decide(base, candidate)[0] is True
    assert (base.complete, candidate.complete, base.failures, candidate.failures) == (5, 6, 1, 1)
    assert report.base == base and report.stop == "max_ciclos"
    assert report in {report}
    entries = [entry["dados"] for entry in journal(trial.profile) if entry["tipo"] == "ciclo"]
    assert len(report.cycles) == len(entries) == len(trial.fake.requests)
    for cycle, entry in zip(report.cycles, entries, strict=True):
        patch = ledger.patch_record(trial.profile, cycle.patch_id)
        expected = "REJEITADO" if preserve is True else "VALIDADO"
        assert cycle.state == entry["estado"] == patch["estado"] == expected
        assert cycle.reasons == ((rsi.COMPLETE_CASE_LOST,) if preserve is True else ())
        assert cycle.candidate == candidate
        assert cycle.case_changes == entry["mudancas_casos"] == patch["desfechos"]["mudancas_casos"] == counts
        assert entry["metricas_base"] == patch["desfechos"]["metricas_base"] == base.to_record()
        assert entry["metricas_candidato"] == patch["desfechos"]["metricas_candidato"] == candidate.to_record()
    if preserve is True:
        assert rsi.COMPLETE_CASE_LOST in trial.fake.requests[1]
    for request in trial.fake.requests:
        assert ("Todo caso completo na base precisa continuar completo." in request) == (preserve is True)
    if preserve is not None:
        assert len(trial.fake.requests) == 2
    assert_private(trial)


def test_guard_is_part_of_the_initial_request_only_when_enabled():
    data = ab(5, 0.8, 0.5, 1000)
    rule = "Todo caso completo na base precisa continuar completo."
    assert rule not in rsi.metrics_request(data)
    assert rule in rsi.metrics_request(data, preserve_complete=True)


def test_preservation_accepts_a_gain_without_losing_any_complete_case(environment, monkeypatch):
    trial = run(environment, monkeypatch, lost=False, preserve=True)
    cycle, = trial.report.cycles
    patch = ledger.patch_record(trial.profile, cycle.patch_id)
    entry, = [item["dados"] for item in journal(trial.profile) if item["tipo"] == "ciclo"]
    counts = {"completed": 1, "lost": 0, "new_failures": 0, "recovered": 0}
    assert cycle.state == patch["estado"] == "VALIDADO" and cycle.reasons == ()
    assert (trial.report.base.complete, cycle.candidate.complete) == (5, 6)
    assert cycle.case_changes == entry["mudancas_casos"] == patch["desfechos"]["mudancas_casos"] == counts
    assert_private(trial)


@pytest.mark.parametrize("preserve", [False, True])
def test_failure_before_candidate_measurement_does_not_invent_case_changes(environment, monkeypatch, preserve):
    trial = run(environment, monkeypatch, preserve=preserve, suite_code=1)
    cycle, = trial.report.cycles
    patch = ledger.patch_record(trial.profile, cycle.patch_id)
    entry, = [item["dados"] for item in journal(trial.profile) if item["tipo"] == "ciclo"]
    assert cycle.state == patch["estado"] == "REJEITADO" and cycle.reasons == (rsi.SUITE_FAILED,)
    assert cycle.candidate is None and cycle.case_changes is None
    assert entry.get("mudancas_casos") is None and patch["desfechos"].get("mudancas_casos") is None
    assert len(trial.fake.evaluations) == 1
    assert_private(trial)


@pytest.mark.parametrize("value", [None, 0, 1, 2.0, "true", [], {}])
def test_non_boolean_preservation_option_is_rejected_before_side_effects(environment, value):
    repo, dev, profile = environment
    generate = Mock(side_effect=AssertionError("unexpected generation"))
    evaluate = Mock(side_effect=AssertionError("unexpected evaluation"))
    with pytest.raises(ValueError):
        rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate, approve_patch=lambda *_: True,
                          budget=rsi.Budget(1, 10_000, 1.0, 600), data_dir=profile,
                          command_suite=SUITE_OK, preserve_complete=value)
    generate.assert_not_called()
    evaluate.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("language,flag", [("pt", "--preservar-completos"), ("en", "--preserve-complete")])
def test_cli_previews_and_records_the_selected_guard(environment, monkeypatch, language, flag):
    _, _, profile = environment
    diff = diff_level(complete=6)
    generate = Mock(return_value=rsi.Proposal(diff, 20, 0.01))
    evaluate = Mock(side_effect=measurements(lost=True))
    monkeypatch.setattr(rsi, "implementation_generator", lambda *_a, **_kw: generate)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "execute", Mock(return_value=SimpleNamespace(code=0, timed_out=False)))
    args = args_cycle(environment, flag, "--max-output", "1000", "--max-cycles", "1")
    notice = "Todo caso completo na base" if language == "pt" else "Every case complete in the baseline"
    changes = ("Novos completos 2 · Perdidos 1 · Novas falhas 1 · Recuperados 1" if language == "pt" else
               "Newly complete 2 · Lost 1 · New failures 1 · Recovered 1")
    with i18n.using(language):
        code, out, err, prompts = call([*args, "--preview", "--format", "json"])
        assert code == 0 and json.loads(out)["preserve_complete"] is True and not prompts and not err
        code, out, err, prompts = call([*args, "--preview"])
        assert code == 0 and notice in out and not prompts
        assert not profile.exists()
        evaluate.assert_not_called()
        generate.assert_not_called()
        digest = sha256(diff.encode()).hexdigest()
        code, out, err, prompts = call([*args, "--authorized"], ["RSI", f"EXECUTAR {digest[:12]}"])
        assert code == 0 and len(prompts) == 2 and not err
        assert changes in out and i18n.tr(rsi.COMPLETE_CASE_LOST) in out
        status = ["rsi", "status", "--ledger-dir", str(profile), "--run", "latest"]
        code, out, err, _ = call(status)
        assert code == 0 and notice in out and changes in out
        code, out, err, _ = call([*status, "--format", "json"])
        assert code == 0 and not err and "synthetic-private-case" not in out
        summary = json.loads(out)["run"]
        assert summary["preserve_complete"] is True and summary["rejected"] == 1
        row, = summary["recent"]
        assert row["delta"]["completos"] == 1
        assert row["case_changes"] == {"completed": 2, "lost": 1, "new_failures": 1, "recovered": 1}
