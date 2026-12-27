"""A partial receipt or an interrupted parser cannot restore already consumed RSI budget."""
from contextlib import nullcontext
from decimal import localcontext
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, ledger, locking, motion, prompt_privacy, providers, rsi
from anaconda_harness.provenance import Reply, finish
from anaconda_harness.review import ProviderError
from tests.test_rsi import Fakes, diff_level, environment, journal
from tests.test_rsi_usage import generator


def cycle(environment, generate, *, max_tokens=1000, max_cost=1.0, clock=lambda: 100.0):
    repo, dev, profile = environment
    return rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=Fakes().evaluate,
                             approve_patch=lambda *_: pytest.fail("no usable patch"),
                             budget=rsi.Budget(3, max_tokens, max_cost, 60), data_dir=profile, clock=clock)


@pytest.mark.parametrize("provider,usage,tokens", [
    ("codex", {"reasoning_output_tokens": 80}, 100),
    ("codex", {"cache_write_input_tokens": 45}, 55),
    ("codex", {"cached_input_tokens": 50, "cache_write_input_tokens": 40, "reasoning_output_tokens": 70}, 120),
    ("codex", {"input_tokens": 50, "output_tokens": 30, "reasoning_output_tokens": 80}, 130),
    ("codex", {"input_tokens": 20, "output_tokens": 15, "cached_input_tokens": 60}, 75),
    ("codex", {"input_tokens": 50, "output_tokens": 30, "cached_input_tokens": 20,
               "cache_write_input_tokens": 15, "reasoning_output_tokens": 25}, 80),
    ("codex", {"input_tokens": 3, "output_tokens": 2, "cached_input_tokens": 3, "reasoning_output_tokens": 2}, 5),
    ("codex", {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "reasoning_output_tokens": 0}, 0),
    ("codex", {"reasoning_output_tokens": -10, "cache_write_input_tokens": True}, 30),
    ("codex", {"total_input_tokens": 70, "input_tokens": 40, "output_tokens": 15}, 85),
    ("codex", {"total_tokens": 110, "cached_input_tokens": 40}, 110),
    ("codex", {"total_tokens": 100, "input_tokens": 80, "output_tokens": 20}, 100),
    ("claude-code", {"total_input_tokens": 85, "total_tokens": 115, "input_tokens": 50,
                     "cached_input_tokens": 20, "cache_creation_input_tokens": 15, "output_tokens": 30}, 115),
    ("claude-code", {"input_tokens": 50, "cached_input_tokens": 20, "cache_creation_input_tokens": 15,
                     "output_tokens": 30}, 115),
])
def test_included_counters_are_lower_bounds_and_never_counted_twice(tmp_path, monkeypatch, provider, usage, tokens):
    send = Mock(return_value=Reply("no patch", usage))
    monkeypatch.setattr(rsi.implementation, "send", send)
    proposal = generator(monkeypatch, tmp_path, provider)("request")
    send.assert_called_once()
    assert (proposal.tokens, proposal.cost_usd) == (tokens, tokens / 100_000)


@pytest.mark.parametrize("abort", [True, False])
def test_partial_codex_event_survives_to_the_exact_stop_or_abort(environment, monkeypatch, abort):
    counts = {"cache_write_input_tokens": 80, "reasoning_output_tokens": 150}
    event = json.dumps({"type": "turn.completed", "usage": counts})
    usage = codex.check_events(io.BytesIO(event.encode()))
    assert usage == counts
    send = Mock(side_effect=ProviderError("timeout", "fixture", usage=usage)) if abort else Mock(
        return_value=Reply("no patch", usage))
    monkeypatch.setattr(rsi.implementation, "send", send)
    generate = generator(monkeypatch, environment[0])
    if abort:
        with pytest.raises(ProviderError) as error:
            cycle(environment, generate, max_tokens=459)
        assert error.value.kind == "timeout"
        final, expected = "abortado", {"erro": "ProviderError", "ciclos": 0}
    else:
        report = cycle(environment, generate, max_tokens=459)
        assert report.stop == "max_tokens_previsto" and report.reserve_tokens == 230
        final, expected = "fim", {"parada": "max_tokens_previsto", "ciclos": 1}
    send.assert_called_once()
    last = journal(environment[2])[-1]
    assert last["tipo"] == final
    assert last["dados"] == {**expected, "tokens": 230, "custo_usd": 0.0023}
    assert [p["estado"] for p in ledger.patches(environment[2])] == ["REJEITADO"]


@pytest.mark.parametrize("failure", [KeyboardInterrupt, RuntimeError])
@pytest.mark.parametrize("receipt", [True, False])
def test_interrupt_during_parsing_keeps_the_paid_reply_and_allows_a_fresh_run(
        environment, monkeypatch, failure, receipt):
    profile = environment[2]
    first = Reply("invalid", {"input_tokens": 30, "output_tokens": 20}, {"estimated_cost_usd": 0.01})
    second = Reply("not for storage", {"input_tokens": 140}, {"estimated_cost_usd": 0.09} if receipt else {})
    send = Mock(side_effect=[first, second])
    interrupted = failure("private diagnostic")
    parse = Mock(side_effect=[ValueError("invalid"), interrupted])
    monkeypatch.setattr(rsi.implementation, "send", send)
    monkeypatch.setattr(rsi, "extract_response", parse)
    with pytest.raises(failure) as error:
        cycle(environment, generator(monkeypatch, environment[0]))
    assert error.value is interrupted and send.call_count == parse.call_count == 2
    end = journal(profile)[-1]
    assert end["tipo"] == "abortado"
    assert end["dados"] == {"erro": failure.__name__, "ciclos": 1, "tokens": 200,
                            "custo_usd": 0.10 if receipt else 0.0115}
    assert [p["estado"] for p in ledger.patches(profile)] == ["REJEITADO", "REJEITADO"]
    report = cycle(environment, Fakes("", tokens=100, cost=0.01).generate, max_tokens=100)
    assert (report.tokens, report.cost_usd, report.stop) == (100, 0.01, "max_tokens")
    assert rsi.verify_journal(rsi.journal_path(profile)) == 8
    assert journal(profile)[4]["anterior"] == end["hash"]
    records = rsi.journal_path(profile).read_text(encoding="utf-8")
    assert "private diagnostic" not in records and "not for storage" not in records


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("text,metadata,kind", [
    ("  ", {}, "invalid_response"),
    ("fixture", {"requested_model": "wrong-model"}, "model_mismatch"),
    ("fixture", {"response_sha256": "a" * 64}, "integrity_mismatch"),
])
@pytest.mark.parametrize("cost", [0.12, True])
def test_rejected_response_reports_only_sanitized_measurements(environment, monkeypatch, provider, text, metadata, kind, cost):
    usage = {"input_tokens": 42, "output_tokens": False, "cached_input_tokens": -1, "unused": "drop-me"}
    execution = {"provider_calls": 1, "estimated_cost_usd": cost, "diagnostic": "drop-me",
                 "reported_model": "drop-me", "identity_status": "matched", **metadata}
    send = Mock(return_value=Reply(text, usage, execution))
    monkeypatch.setattr(providers.get(provider), "_complete", send)
    with pytest.raises(ProviderError) as error:
        cycle(environment, generator(monkeypatch, environment[0], provider))
    send.assert_called_once()
    assert error.value.kind == kind and error.value.reported_model is None
    assert error.value.usage == {"input_tokens": 42}
    assert error.value.execution == ({"provider_calls": 1} if cost is True else
                                     {"provider_calls": 1, "estimated_cost_usd": cost})
    last = journal(environment[2])[-1]
    assert last["tipo"] == "abortado"
    assert last["dados"] == {"erro": "ProviderError", "ciclos": 0, "tokens": 42,
                             "custo_usd": 0.00042 if cost is True else cost}
    for path in environment[2].rglob("*"):
        if path.is_file():
            assert b"drop-me" not in path.read_bytes()


@pytest.mark.parametrize("limit,count,stop", [(0.082, 1, "max_custo_previsto"), (0.0828, 2, "max_custo_usd")])
def test_receipts_do_not_round_to_the_callers_decimal_precision(environment, limit, count, stop):
    fake = Fakes("", tokens=11, cost=0.0414)
    with localcontext() as context:
        context.prec = 2
        report = cycle(environment, fake.generate, max_cost=limit)
        assert context.prec == 2
    assert len(fake.requests) == len(report.cycles) == count
    assert report.stop == stop
    assert report.cost_usd == journal(environment[2])[-1]["dados"]["custo_usd"] == (0.0414 if count == 1 else 0.0828)


def test_price_never_rounds_down_to_the_callers_decimal_precision(environment, monkeypatch):
    send = Mock(return_value=Reply("no patch"))
    monkeypatch.setattr(rsi.implementation, "send", send)
    generate = generator(monkeypatch, environment[0], usd_per_mtok=10.125)
    with localcontext() as context:
        context.prec = 2
        report = cycle(environment, generate, max_cost=0.000302)
        assert context.prec == 2
    send.assert_not_called()
    assert not ledger.patches(environment[2])
    assert (report.stop, report.reserve_cost_usd) == ("max_custo_previsto", 0.00030375)


@pytest.mark.parametrize("reading", [float("nan"), float("-inf"), 99.0, False])
def test_invalid_or_decreasing_cycle_clock_cannot_extend_a_deadline(environment, monkeypatch, reading):
    repo, _, profile = environment
    now = [100.0]

    def prepare(*args, **kwargs):
        now[0] = reading
        return SimpleNamespace(prompt="fixture", estimated_tokens=20)

    send = Mock(return_value=Reply("no patch"))
    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    monkeypatch.setattr(rsi.implementation, "send", send)
    generate = rsi.implementation_generator(repo, ".", profile, provider="codex", model="fixture", max_output=10)
    with pytest.raises(ValueError, match="relógio"):
        cycle(environment, generate, clock=lambda: now[0])
    send.assert_not_called()
    assert not ledger.patches(profile)
    assert journal(profile)[-1]["dados"] == {"erro": "ValueError", "ciclos": 0, "tokens": 0, "custo_usd": 0.0}


@pytest.mark.parametrize("reading", [float("inf"), float("nan"), True, None, pytest.param(10**400, id="overflow")])
def test_invalid_first_clock_reading_fails_before_recording_an_attempt(tmp_path, reading):
    with pytest.raises(ValueError, match="relógio"):
        cycle((tmp_path, tmp_path, tmp_path), None, clock=lambda: reading)
    assert not rsi.journal_path(tmp_path).exists()


@pytest.mark.parametrize("suite", [
    ("pytest", "--password", "{}"),
    ("pytest", "--api-key={}"),
    ("pytest", "--header", "Authorization: Bearer {}"),
    ("pytest", "--owner", "{}@example.invalid"),
])
def test_private_suite_stops_before_the_journal_or_any_callback(environment, monkeypatch, suite):
    repo, dev, profile = environment
    marker = "SyntheticNoJournal74"
    command = [part.format(marker) for part in suite]
    called = Mock(side_effect=AssertionError("suite started"))
    monkeypatch.setattr(rsi, "execute", called)
    fake = Fakes("")
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate, data_dir=profile,
                          approve_patch=called, budget=rsi.Budget(1, 500, 1, 60), command_suite=command)
    assert str(error.value) == prompt_privacy.BLOCKED and marker not in repr(error.value)
    assert not fake.requests and not fake.evaluations
    called.assert_not_called()
    assert not profile.exists()
    assert not rsi.journal_path(profile).exists() and not ledger.patches(profile)


@pytest.mark.parametrize("recall,expected_state,expected_reasons", [
    (0.8, "REJEITADO", (rsi.CASE_RECALL_LOST,)),
    (0.85, "VALIDADO", ()),
])
def test_safe_suite_is_frozen_before_callbacks_and_is_the_only_command_recorded(
        environment, monkeypatch, recall, expected_state, expected_reasons):
    repo, dev, profile = environment
    command = ["pytest", "-q", "-k", "password or token", "tests/test_login.py"]
    expected = command.copy()
    fake = Fakes(diff_level(complete=6, recall=recall))

    def evaluate(*args):
        command.append("--api-key=SyntheticNoJournal74")
        return fake.evaluate(*args)

    execute = Mock(return_value=SimpleNamespace(code=0, timed_out=False))
    monkeypatch.setattr(rsi, "execute", execute)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=evaluate, data_dir=profile,
                               approve_patch=lambda *_: True, budget=rsi.Budget(1, 500, 1, 60), command_suite=command)
    cycle, = report.cycles
    assert cycle.state == expected_state and cycle.reasons == expected_reasons
    assert cycle.candidate.complete == 6 and cycle.candidate.essential_recall == recall
    execute.assert_called_once()
    assert execute.call_args.args[0] == expected == journal(profile)[1]["dados"]["suite"]
    assert rsi.verify_journal(rsi.journal_path(profile)) == 4


class _UnprintableViolation(rsi.IntegrityViolation):
    def __str__(self):
        raise AssertionError("callback output must not be rendered")


@pytest.mark.parametrize("failure", [rsi.IntegrityViolation, _UnprintableViolation])
def test_callback_diagnostics_are_never_rendered_or_stored_even_on_integrity_failure(environment, failure):
    marker = "SyntheticNoJournal74"
    profile = environment[2]
    interrupted = failure("Authorization: Bearer " + marker)
    generate = Mock(side_effect=interrupted)
    with pytest.raises(failure) as error:
        cycle(environment, generate)
    generate.assert_called_once()
    assert error.value is interrupted
    last = journal(profile)[-1]
    assert last["tipo"] == "abortado"
    assert last["dados"] == {"erro": failure.__name__, "tokens": 0, "custo_usd": 0.0, "ciclos": 0}
    assert [p["estado"] for p in ledger.patches(profile)] == ["REJEITADO"]
    for path in profile.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert marker.encode(encoding) not in data


@pytest.mark.parametrize("calls,cost", [(False, True), (-1, -1), (1.0, 1e15), ("1", "0.2"), (None, float("nan"))])
def test_invalid_billing_metadata_is_absent_when_response_verification_fails(calls, cost):
    metadata = {"estimated_cost_usd": cost, "provider_calls": calls, "diagnostic": "drop-me"}
    usage = {"reasoning_output_tokens": "5", "cache_write_input_tokens": -1, "input_tokens": False}
    with pytest.raises(ProviderError) as error:
        finish(Reply("", usage, metadata), "fixture")
    assert error.value.kind == "invalid_response"
    assert error.value.usage is None and error.value.execution == {}


def test_valid_zero_billing_metadata_survives_a_rejected_response():
    with pytest.raises(ProviderError) as error:
        finish(Reply("", {"output_tokens": 0}, {"estimated_cost_usd": 0, "provider_calls": 0}), "fixture")
    assert error.value.kind == "invalid_response"
    assert error.value.usage == {"output_tokens": 0}
    assert error.value.execution == {"estimated_cost_usd": 0, "provider_calls": 0}


@pytest.mark.parametrize("limit,deadline,released,expected_time,attempts,outcome", [
    (0.125, None, None, 0.125, [0.0], "prazo"),
    (0.375, None, None, 0.375, [0.0, 0.2], "prazo"),
    (2.0, 0.125, 0.125, 0.125, [0.0], "prazo"),
    (2.0, None, None, 0.5, [0.0, 0.2, 0.4], "busy"),
    (0.375, None, 0.2, 0.2, [0.0, 0.2], "max_tokens"),
])
def test_interactive_profile_lock_respects_the_earlier_cutoff(
        environment, monkeypatch, limit, deadline, released, expected_time, attempts, outcome):
    repo, dev, profile = environment
    now, observed = 0.0, []
    take = locking._take

    def contend(handle):
        observed.append(now)
        if released is None or now < released:
            raise BlockingIOError
        take(handle)

    def wait(seconds):
        nonlocal now
        assert 0 < seconds <= 0.2
        now += seconds

    monkeypatch.setattr(locking, "time", SimpleNamespace(monotonic=lambda: now, sleep=wait))
    monkeypatch.setattr(locking, "_take", contend)
    monkeypatch.setattr(locking, "_LONGEST_WAIT", 0.5)
    notice = Mock(return_value=True)
    monkeypatch.setattr(motion, "notice", notice)
    fake = Fakes("", tokens=100, cost=0.01)

    # The simulated lock leaves 175 ms. Real Git startup must not consume this synthetic budget.
    commit = rsi._head(repo)
    monkeypatch.setattr(rsi, "_head", lambda root: commit)
    worktree = Mock(side_effect=lambda *_: nullcontext(repo))
    monkeypatch.setattr(rsi, "with_worktree", worktree)

    def start():
        return rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                                 approve_patch=lambda *_: pytest.fail("no usable patch"), data_dir=profile,
                                 budget=rsi.Budget(3, 100, 1, limit), deadline=deadline, clock=lambda: now)

    with locking.patient():
        if outcome == "busy":
            with pytest.raises(ValueError, match="Outro ANACONDA"):
                start()
        else:
            report = start()
            assert report.stop == outcome
            if outcome == "prazo":
                assert report == rsi.Report(None, (), "prazo", 0, 0.0)
    assert now == expected_time and observed == attempts
    assert notice.call_count == 2 and notice.call_args.args == (None,)
    assert profile / ".anaconda.lock" not in locking._HELD
    if outcome == "max_tokens":
        assert worktree.called
        assert len(fake.requests) == len(fake.evaluations) == 1
        assert journal(profile)[-1]["dados"] == {"parada": "max_tokens", "ciclos": 1, "tokens": 100, "custo_usd": 0.01}
    else:
        worktree.assert_not_called()
        assert not fake.requests and not fake.evaluations
        assert not rsi.journal_path(profile).exists() and not ledger.patches(profile)
