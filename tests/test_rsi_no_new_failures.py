"""Exercise the optional guard against new failures in paired RSI cases."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from anaconda_harness import i18n, ledger, rsi
from tests.test_rsi import Fakes, SUITE_OK, ab, args_cycle, call, diff_level, environment, journal


BASE_ERROR = "synthetic-base-error-17"
CANDIDATE_ERROR = "synthetic-candidate-error-29"
SHUFFLED = (9, 1, 5, 0, 7, 3, 6, 2, 8, 4)


def measurements(improvement, outcome, shuffled=True):
    """Build consistent aggregates for the same cases with controlled failure transitions."""
    changes = {"bytes": 900} if improvement == "bytes" else {"precision": 0.6}
    base = ab(5, 0.8, 0.5, 1000, failures=1)
    candidate = ab(5, 0.8, changes.get("precision", 0.5), changes.get("bytes", 1000),
                   failures=0 if outcome == "recovered" else 1)
    for index in range(10):
        identity = f"synthetic-private-case-{index:02}"
        base["casos"][index]["id"] = identity
        candidate["casos"][index]["id"] = identity
    base["casos"][9]["bracos"]["anaconda"]["erro"] = BASE_ERROR
    if outcome == "new_failure":
        del candidate["casos"][9]["bracos"]["anaconda"]["erro"]
        candidate["casos"][8]["bracos"]["anaconda"]["erro"] = CANDIDATE_ERROR
    elif outcome == "same_failure":
        candidate["casos"][9]["bracos"]["anaconda"]["erro"] = BASE_ERROR
    if shuffled:
        candidate["casos"] = [candidate["casos"][index] for index in SHUFFLED]
    return base, candidate, changes


def run_cycle(environment, monkeypatch, *, improvement="bytes", outcome="new_failure",
              shuffled=True, no_new=None, preserve_complete=False):
    repo, dev, profile = environment
    base, candidate, changes = measurements(improvement, outcome, shuffled)
    fake = Fakes(diff_level(**changes))
    monkeypatch.setattr(rsi, "execute", Mock(return_value=SimpleNamespace(code=0, timed_out=False)))

    def evaluate(evaluator, worktree, dev_set):
        observed = fake.evaluate(evaluator, worktree, dev_set)["agregados"]["geral"]["anaconda"]
        changed = (observed["bytes_total"] != 1000 if improvement == "bytes"
                   else observed["precisao_relevantes_media"] != 0.5)
        return deepcopy(candidate if changed else base)

    options = {} if no_new is None else {"no_new_failures": no_new}
    report = rsi.execute_cycle(
        repo, dev, generate_patch=fake.generate, evaluate=evaluate,
        approve_patch=lambda *_: True, budget=rsi.Budget(1, 10_000, 1.0, 600),
        data_dir=profile, command_suite=SUITE_OK, preserve_complete=preserve_complete, **options,
    )
    return SimpleNamespace(report=report, fake=fake, base=base, candidate=candidate, profile=profile)


def assert_private(trial):
    hidden = [case["id"] for case in trial.base["casos"]] + [BASE_ERROR, CANDIDATE_ERROR]
    texts = [*trial.fake.requests, json.dumps(journal(trial.profile), ensure_ascii=False),
             json.dumps(ledger.patches(trial.profile), ensure_ascii=False)]
    for text in texts:
        assert all(value not in text for value in hidden)


@pytest.mark.parametrize("improvement", ["bytes", "precision"])
@pytest.mark.parametrize("no_new", [None, False, True], ids=["default", "disabled", "enabled"])
def test_new_failure_is_optional_even_when_aggregate_failures_are_unchanged(
        environment, monkeypatch, improvement, no_new):
    trial = run_cycle(environment, monkeypatch, improvement=improvement, no_new=no_new,
                      preserve_complete=no_new is True)
    base = rsi.Metrics.from_ab(trial.base)
    candidate = rsi.Metrics.from_ab(trial.candidate)
    cycle, = trial.report.cycles
    entry, = [item["dados"] for item in journal(trial.profile) if item["tipo"] == "ciclo"]
    patch_record = ledger.patch_record(trial.profile, cycle.patch_id)
    counts = {"completed": 0, "lost": 0, "new_failures": 1, "recovered": 1}

    assert (base.complete, candidate.complete, base.failures, candidate.failures) == (5, 5, 1, 1)
    assert rsi.Guard().decide(base, candidate)[0] is True
    assert trial.report.base == base and cycle.candidate == candidate
    rule = "Nenhum caso sem falha na base pode passar a falhar, mesmo que outro se recupere."
    assert (rule in trial.fake.requests[0]) == (no_new is True)
    assert cycle.case_changes == entry["mudancas_casos"] == patch_record["desfechos"]["mudancas_casos"] == counts
    if no_new is True:
        assert cycle.state == entry["estado"] == patch_record["estado"] == "REJEITADO"
        assert cycle.reasons == (rsi.NEW_CASE_FAILURE,)
        assert patch_record["desfechos"]["sem_novas_falhas"] is True
        start, = [item["dados"] for item in journal(trial.profile) if item["tipo"] == "inicio"]
        assert start["sem_novas_falhas"] is True
        code, output, error, _ = call(["rsi", "status", "--ledger-dir", str(trial.profile),
                                       "--run", "latest", "--format", "json"])
        assert code == 0 and not error
        assert all(case["id"] not in output for case in trial.base["casos"])
        summary = json.loads(output)["run"]
        assert summary["no_new_failures"] is True and summary["rejected"] == 1
        row, = summary["recent"]
        assert row["delta"]["falhas"] == 0 and row["case_changes"] == counts
    else:
        assert cycle.state == entry["estado"] == patch_record["estado"] == "VALIDADO"
        assert cycle.reasons == ()
    assert_private(trial)


@pytest.mark.parametrize("shuffled", [False, True], ids=["same-order", "changed-order"])
@pytest.mark.parametrize("outcome,counts", [
    ("same_failure", {"completed": 0, "lost": 0, "new_failures": 0, "recovered": 0}),
    ("recovered", {"completed": 0, "lost": 0, "new_failures": 0, "recovered": 1}),
])
def test_existing_failure_or_recovery_is_allowed_regardless_of_result_order(
        environment, monkeypatch, shuffled, outcome, counts):
    trial = run_cycle(environment, monkeypatch, outcome=outcome, shuffled=shuffled,
                      no_new=True, preserve_complete=True)
    cycle, = trial.report.cycles
    assert rsi.Guard().decide(trial.report.base, cycle.candidate)[0] is True
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.case_changes == counts
    assert_private(trial)


@pytest.mark.parametrize("value", [None, 0, 1, 2.0, "true", [], {}])
def test_non_boolean_option_is_rejected_before_side_effects(environment, value):
    repo, dev, profile = environment
    generate = Mock(side_effect=AssertionError("unexpected generation"))
    evaluate = Mock(side_effect=AssertionError("unexpected evaluation"))
    with pytest.raises(ValueError):
        rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate, approve_patch=lambda *_: True,
                          budget=rsi.Budget(1, 10_000, 1.0, 600), data_dir=profile,
                          command_suite=SUITE_OK, no_new_failures=value)
    generate.assert_not_called()
    evaluate.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("language,flag", [("pt", "--sem-novas-falhas"), ("en", "--no-new-failures")])
def test_cli_flags_preview_and_forward_the_option(environment, language, flag):
    report = rsi.Report(rsi.Metrics(5, 0.8, 0.5, 1000), (), "max_ciclos", 0, 0.0)
    args = args_cycle(environment, "--max-output", "1000", flag)
    args_without_flag = args_cycle(environment, "--max-output", "1000")
    with i18n.using(language), patch.object(rsi, "execute_cycle", return_value=report) as execute:
        code, output, error, prompts = call([*args, "--preview", "--format", "json"])
        assert code == 0 and not error and not prompts
        assert json.loads(output)["no_new_failures"] is True
        code, enabled_text, error, prompts = call([*args, "--preview"])
        assert code == 0 and not error and not prompts
        code, disabled_text, error, prompts = call([*args_without_flag, "--preview"])
        notice = ("Nenhum caso executado sem erro" if language == "pt" else "No case that ran without errors")
        assert code == 0 and not error and not prompts
        assert notice in enabled_text and notice not in disabled_text
        assert not environment[2].exists()
        execute.assert_not_called()
        code, _, error, _ = call([*args, "--authorized"], ["RSI"])
    assert code == 0 and not error
    assert execute.call_args.kwargs["no_new_failures"] is True
