"""The budget covers human review and local checks as well as generation."""
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, ledger, rsi
from tests.test_rsi import Fakes, args_cycle, call, diff_level, environment, journal


def run(environment, fakes, timer, review, *, evaluate=None, duration=60):
    repo, dev, profile = environment
    return rsi.execute_cycle(repo, dev, generate_patch=fakes.generate, evaluate=evaluate or fakes.evaluate,
                             approve_patch=review, budget=rsi.Budget(2, 10000, 1.0, duration), data_dir=profile,
                             clock=lambda: timer[0])


@pytest.mark.parametrize("stage", ["reply", "review", "suite", "evaluation"])
def test_no_later_stage_or_validation_after_expiration(environment, monkeypatch, stage):
    repo, _, profile = environment
    now = [1000.0]
    fake = Fakes(diff_level(complete=6))
    steps = []

    def finish(name):
        steps.append(name)
        if name == stage:
            now[0] += 60

    def send(*args):
        finish("reply")
        return rsi.Proposal(diff_level(complete=6), 10, 0.01)

    def approve(*args):
        finish("review")
        return True

    def execute(*args):
        finish("suite")
        return SimpleNamespace(code=0, timed_out=False)

    def evaluate(*args):
        if fake.evaluations:
            finish("evaluation")
        return fake.evaluate(*args)

    monkeypatch.setattr(rsi, "execute", execute)
    fake.generate = send
    report = run(environment, fake, now, approve, evaluate=evaluate)
    expected = ["reply", "review", "suite", "evaluation"]
    assert steps == expected[:expected.index(stage) + 1]
    assert report.stop == "prazo"
    result, = report.cycles
    assert result.state == "REJEITADO" and result.candidate is None
    assert "prazo" in result.reasons[0]
    row, = ledger.patches(profile)
    assert row["estado"] == "REJEITADO" and row["motivo"] == result.reasons[0]
    assert json.loads((repo / "nivel.json").read_text())["completos"] == 5
    assert journal(profile)[-1]["dados"] == {"parada": "prazo", "ciclos": 1, "tokens": 10, "custo_usd": 0.01}


def test_review_and_checks_share_the_remaining_time(environment, monkeypatch):
    now = [10.0]
    times = []
    fake = Fakes(diff_level(complete=6))

    def execute(command, worktree, timeout_s, *, evaluation=None):
        times.append(timeout_s)
        now[0] += 4
        if evaluation:
            script, dev, output = evaluation
            output.write_text(json.dumps(fake.evaluate(script, worktree, dev)))
        return SimpleNamespace(code=0, timed_out=False)

    def approve(*args):
        now[0] += 30
        return True

    monkeypatch.setattr(rsi, "execute", execute)
    repo, dev, profile = environment
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=rsi.evaluate_with_ab, approve_patch=approve,
                               budget=rsi.Budget(1, 10000, 1.0, 60), data_dir=profile, clock=lambda: now[0])
    assert [r.state for r in report.cycles] == ["VALIDADO"]
    assert times == [60, 26, 22]


def test_expired_baseline_stops_without_a_proposal(environment, monkeypatch):
    _, _, profile = environment
    now = [10.0]
    fake = Fakes(diff_level(complete=6))

    def timeout(command, worktree, timeout_s, *, evaluation):
        now[0] += timeout_s
        return SimpleNamespace(code=-1, timed_out=True)

    monkeypatch.setattr(rsi, "execute", timeout)
    report = run(environment, fake, now, lambda *_: pytest.fail("late review"), evaluate=rsi.evaluate_with_ab)
    assert report.stop == "prazo" and report.base is None
    assert not fake.requests and not ledger.patches(profile)
    assert [e["tipo"] for e in journal(profile)] == ["inicio", "fim"]
    assert journal(profile)[-1]["dados"] == {"parada": "prazo", "ciclos": 0, "tokens": 0, "custo_usd": 0.0}


def test_a_late_callback_cannot_supply_a_baseline(environment):
    fake, now = Fakes(), [10.0]

    def delayed(*args):
        now[0] += 61
        return fake.evaluate(*args)

    report = run(environment, fake, now, lambda *_: False, evaluate=delayed)
    assert report.stop == "prazo" and report.base is None and not fake.requests
    assert [e["tipo"] for e in journal(environment[2])] == ["inicio", "fim"]


@pytest.mark.parametrize("language,expected", [
    ("pt", "Nenhuma proposta foi solicitada."), ("en", "No proposal was requested."),
])
def test_cli_explains_expiration_before_the_baseline(environment, monkeypatch, language, expected):
    never = Mock(side_effect=AssertionError("unexpected work after expiration"))
    monkeypatch.setattr(rsi, "execute", never)
    monkeypatch.setattr(rsi.implementation, "send", never)
    with i18n.using(language):
        code, out, err, seen = call(args_cycle(environment, "--authorized", "--deadline", "1e-9"), ["RSI"])
    assert code == 0 and not err and len(seen) == 1 and expected in out
    never.assert_not_called()
    assert journal(environment[2])[-1]["dados"]["parada"] == "prazo"


def test_earlier_confirmation_deadline_is_not_reset_on_entry(environment, monkeypatch):
    repo, dev, profile = environment
    times = []

    def timeout(command, worktree, timeout_s, **kwargs):
        times.append(timeout_s)
        return SimpleNamespace(code=-1, timed_out=True)

    monkeypatch.setattr(rsi, "execute", timeout)
    fake = Fakes(diff_level(complete=6))
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=rsi.Budget(3, 10000, 1.0, 60),
                               data_dir=profile, clock=lambda: 100.0, deadline=104.5)
    assert times == [4.5] and report.stop == "prazo"
    assert report.cycles[0].reasons == (rsi.TIME_EXPIRED,)
    assert len(fake.evaluations) == 1
    # A fresh cycle has its own time budget and still respects the shorter per-suite limit.
    times.clear()
    report = run(environment, fake, [200.0], lambda *_: True, duration=3600)
    assert times == [rsi.SUITE_TIMEOUT_S, rsi.SUITE_TIMEOUT_S]
    assert report.stop == "max_ciclos" and all(c.reasons == (rsi.SUITE_FAILED,) for c in report.cycles)


def test_a_timeout_never_hides_a_changed_evaluator(environment, monkeypatch):
    _, _, profile = environment
    clock = [10.0]

    def timeout(command, worktree, timeout_s, *, evaluation):
        evaluator, _, _ = evaluation
        evaluator.write_text("changed")
        clock[0] += timeout_s
        return SimpleNamespace(code=-1, timed_out=True)

    monkeypatch.setattr(rsi, "execute", timeout)
    with pytest.raises(rsi.IntegrityViolation, match="avaliador"):
        run(environment, Fakes(), clock, lambda *_: False, evaluate=rsi.evaluate_with_ab)
    assert journal(profile)[-1]["tipo"] == "abortado"


def test_real_suite_is_terminated_when_the_remainder_runs_out(environment):
    repo, dev, profile = environment
    fake, now = Fakes(diff_level(complete=6)), [0.0]

    def approve(*args):
        now[0] = 59.75
        return True

    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=approve, budget=rsi.Budget(1, 10000, 1.0, 60), data_dir=profile,
                               clock=lambda: now[0], command_suite=(sys.executable, "-c", "import time; time.sleep(4)"))
    assert report.stop == "prazo" and len(fake.evaluations) == 1
    cycle, = report.cycles
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.TIME_EXPIRED,)
