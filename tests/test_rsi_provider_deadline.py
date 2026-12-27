"""An expired provider request must end the RSI run without losing its receipt."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import ledger, processes, rsi
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError
from tests.test_rsi import Fakes, environment, journal


PRIVATE_DIAGNOSTIC = "synthetic_private_diagnostic"


def generator(environment, monkeypatch, send, provider="codex"):
    repo, _, profile = environment
    monkeypatch.setattr(rsi.implementation, "prepare",
                        lambda *args, **kwargs: SimpleNamespace(prompt="local", estimated_tokens=20))
    monkeypatch.setattr(rsi.implementation, "send", send)
    return rsi.implementation_generator(repo, ".", profile, provider=provider, model="fixture",
                                        max_output=10, usd_per_mtok=10.0)


def run(environment, generate, clock):
    repo, dev, profile = environment
    return rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=Fakes().evaluate,
                             approve_patch=lambda *_: pytest.fail("unexpected patch review"),
                             budget=rsi.Budget(3, 10_000, 1, 60), data_dir=profile, clock=lambda: clock[0])


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("record_call", [True, False])
def test_provider_timeout_at_global_deadline_finishes_and_counts_partial_receipt(
        environment, monkeypatch, provider, record_call):
    clock = [100.0]
    failure = ProviderError("timeout", "synthetic", usage={"input_tokens": 25, "output_tokens": 2,
                                                          "diagnostic": PRIVATE_DIAGNOSTIC})
    failure.execution = {"estimated_cost_usd": 0.012, "diagnostic": PRIVATE_DIAGNOSTIC}
    if record_call:
        failure.execution["provider_calls"] = 1

    def fail(*args, **kwargs):
        clock[0] = 160.0
        raise failure

    send = Mock(side_effect=fail)
    report = run(environment, generator(environment, monkeypatch, send, provider), clock)
    assert (report.stop, report.cycles, report.tokens, report.cost_usd) == ("prazo", (), 27, 0.012)
    send.assert_called_once()
    profile = environment[2]
    assert [entry["tipo"] for entry in journal(profile)] == ["inicio", "base", "fim"]
    assert journal(profile)[-1]["dados"] == {"parada": "prazo", "ciclos": 0, "tokens": 27, "custo_usd": 0.012}
    patch, = ledger.patches(profile)
    assert patch["estado"] == "REJEITADO"
    assert patch["desfechos"] == {"uso": {"input_tokens": 25, "output_tokens": 2}}
    assert patch["recibo_provedor"] == {"estimated_cost_usd": 0.012, **({"provider_calls": 1} if record_call else {})}
    assert PRIVATE_DIAGNOSTIC not in json.dumps(patch)
    assert rsi.verify_journal(rsi.journal_path(profile)) == 3


def test_later_provider_timeout_preserves_completed_cycles_and_both_receipts(environment, monkeypatch):
    clock = [100.0]
    failure = ProviderError("timeout", "synthetic", usage={"input_tokens": 25, "output_tokens": 2})
    failure.execution = {"provider_calls": 1, "estimated_cost_usd": 0.012}
    reply = Reply("no patch", {"input_tokens": 10, "output_tokens": 2}, {"estimated_cost_usd": 0.02})

    def respond(*args, **kwargs):
        if send.call_count == 1:
            return reply
        clock[0] = 160.0
        raise failure

    send = Mock(side_effect=respond)
    report = run(environment, generator(environment, monkeypatch, send), clock)
    assert (report.stop, len(report.cycles), report.tokens, report.cost_usd) == ("prazo", 1, 39, 0.032)
    assert send.call_count == 2
    profile = environment[2]
    assert [entry["tipo"] for entry in journal(profile)] == ["inicio", "base", "ciclo", "fim"]
    assert journal(profile)[-1]["dados"] == {"parada": "prazo", "ciclos": 1, "tokens": 39, "custo_usd": 0.032}
    failed, previous = ledger.patches(profile)
    assert [failed["estado"], previous["estado"]] == ["REJEITADO", "REJEITADO"]
    assert failed["desfechos"] == {"uso": {"input_tokens": 25, "output_tokens": 2}}
    assert failed["recibo_provedor"] == {"provider_calls": 1, "estimated_cost_usd": 0.012}
    assert previous["recibo_provedor"] is None
    assert (previous["desfechos"]["tokens"], previous["desfechos"]["custo_usd"]) == (12, 0.02)


@pytest.mark.parametrize("case", ["remaining", "catalog", "login", "other_error", "interrupt"])
def test_other_failures_remain_abortions(environment, monkeypatch, case):
    clock = [100.0]
    failure = KeyboardInterrupt() if case == "interrupt" else ProviderError(
        "network_error" if case == "other_error" else "timeout", "synthetic")
    failure.usage = {"input_tokens": 3}
    failure.execution = {"provider_calls": 0 if case in ("catalog", "login") else 1,
                         "estimated_cost_usd": 0.01}

    def fail(*args, **kwargs):
        clock[0] = 159.0 if case == "remaining" else 160.0
        raise failure

    send = Mock(side_effect=fail)
    with pytest.raises(type(failure)) as caught:
        run(environment, generator(environment, monkeypatch, send), clock)
    assert caught.value is failure
    send.assert_called_once()
    profile = environment[2]
    assert journal(profile)[-1]["tipo"] == "abortado"
    assert journal(profile)[-1]["dados"] == {
        "erro": type(failure).__name__, "ciclos": 0, "tokens": 3, "custo_usd": 0.01}
    patch, = ledger.patches(profile)
    assert patch["estado"] == "REJEITADO"
    assert patch["desfechos"] == {"uso": {"input_tokens": 3}}
    assert patch["recibo_provedor"] == {"provider_calls": 0 if case in ("catalog", "login") else 1,
                                        "estimated_cost_usd": 0.01}


def test_external_generator_failures_keep_their_existing_patch_contract(environment):
    failure = ProviderError("timeout", "synthetic", usage={"input_tokens": 3})
    failure.execution = {"provider_calls": 1, "estimated_cost_usd": 0.01}
    with pytest.raises(ProviderError) as caught:
        run(environment, Mock(side_effect=failure), [100.0])
    assert caught.value is failure
    patch, = ledger.patches(environment[2])
    assert patch["estado"] == "REJEITADO"
    assert patch["recibo_provedor"] is None and patch["desfechos"] is None


@pytest.mark.parametrize("stage,offset", [("request", 0.01), ("request", 0), ("check", 0)])
def test_cleanup_cannot_turn_a_shorter_client_timeout_into_the_global_deadline(
        environment, monkeypatch, stage, offset):
    clock = [100.0]

    def fail(*args, deadline, **kwargs):
        # Both clocks are already past the global deadline by the time cleanup finishes.
        clock[0] = 160.1
        monkeypatch.setattr(processes, "time", SimpleNamespace(monotonic=lambda: deadline + 0.1))
        data = b"fixture" if stage == "request" else b""
        try:
            processes.capture([], environment[0], data, lambda _: None, deadline - offset)
        except ProviderError as error:
            error.usage = {"input_tokens": 7}
            raise

    generate = generator(environment, monkeypatch, fail)
    if stage == "request" and not offset:
        assert run(environment, generate, clock).stop == "prazo"
        expected = "fim"
    else:
        with pytest.raises(ProviderError, match="limite") as failure:
            run(environment, generate, clock)
        assert failure.value.kind == "timeout" and failure.value.timeout_stage == stage
        expected = "abortado"
    profile = environment[2]
    last = journal(profile)[-1]
    assert last["tipo"] == expected and last["dados"]["tokens"] == 7
    patch, = ledger.patches(profile)
    assert patch["estado"] == "REJEITADO" and patch["desfechos"] == {"uso": {"input_tokens": 7}}


def test_direct_generator_call_preserves_original_provider_timeout(environment, monkeypatch):
    failure = ProviderError("timeout", "synthetic")
    failure.execution = {"provider_calls": 1}
    send = Mock(side_effect=failure)
    generate = generator(environment, monkeypatch, send)
    with pytest.raises(ProviderError) as caught:
        generate("separate request")
    assert caught.value is failure
    send.assert_called_once()


def test_interruption_after_a_paid_reply_keeps_only_measurements_on_the_patch(environment, monkeypatch):
    reply = Reply("fixture", {"input_tokens": 12, "output_tokens": 5},
                  {"provider_calls": 1, "estimated_cost_usd": 0.03, "diagnostic": PRIVATE_DIAGNOSTIC})
    generate = generator(environment, monkeypatch, Mock(return_value=reply))
    monkeypatch.setattr(rsi, "extract_response", Mock(side_effect=KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        run(environment, generate, [100.0])
    profile = environment[2]
    patch, = ledger.patches(profile)
    assert patch["estado"] == "REJEITADO" and patch["desfechos"] == {"uso": reply.usage}
    assert patch["recibo_provedor"] == {"provider_calls": 1, "estimated_cost_usd": 0.03}
    assert PRIVATE_DIAGNOSTIC not in json.dumps(patch)
    assert journal(profile)[-1]["dados"] == {
        "erro": "KeyboardInterrupt", "ciclos": 0, "tokens": 17, "custo_usd": 0.03,
    }
