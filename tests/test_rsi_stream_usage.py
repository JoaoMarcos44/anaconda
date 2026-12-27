"""Exercise generation and recovery budgets with offline native event streams."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import claude_code, codex, ledger, rsi
from anaconda_harness.circuit_breaker import CircuitBreaker
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError
from tests.rsi_suite_support import PASSED_SUITE
from tests.test_rsi import Fakes, diff_level, environment, journal
from tests.test_rsi_accounting_edges import cycle
from tests.test_rsi_usage import generator


def stream(*events):
    return io.BytesIO(b"\n".join(json.dumps(event).encode() for event in events))


def offline_client(monkeypatch, provider, outcome):
    calls = []
    module = claude_code if provider == "claude-code" else codex
    monkeypatch.setattr(module, "verified_binary", lambda: (["fixture"], "a" * 64))
    monkeypatch.setattr(module, "_BREAKER", CircuitBreaker())

    def capture(args, cwd, data, read, deadline, **kwargs):
        if "--version" in args:
            return "2.1.300"
        calls.append(data)
        if provider == "claude-code":
            message = {"model": "example-1", "content": [{"type": "text", "text": "no patch"}],
                       "usage": {"input_tokens": 200, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 4}}
            result = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
                      "stop_reason": "end_turn", "result": "no patch", "usage": {"output_tokens": 20},
                      "terminal_reason": "interrupted" if outcome == "failure" else "completed"}
            done = read(stream({"type": "assistant", "message": message}, result))
        else:
            Path(args[args.index("-o") + 1]).write_bytes(b"no patch")
            done = read(stream({"type": "turn.failed" if outcome == "failure" else "turn.completed",
                                "usage": {"input_tokens": 200, "total_tokens": 229}}))
        if outcome == "interrupt":
            raise KeyboardInterrupt
        return done

    if provider == "claude-code":
        monkeypatch.setattr(module, "_check_auth", lambda *args: None)
        monkeypatch.setattr(module, "_capture", capture)
    else:
        monkeypatch.setattr(module, "_login_status", lambda *args: True)
        monkeypatch.setattr(module, "capture", capture)
    return calls


@pytest.mark.parametrize("provider", ["claude-code", "codex"])
@pytest.mark.parametrize("tokens,cost,expected_calls,stop", [
    (457, 1, 1, "max_tokens_previsto"),
    (1000, 0.00457, 1, "max_custo_previsto"),
    (458, 0.00458, 2, "max_tokens"),
])
def test_stream_counters_control_the_next_request(environment, monkeypatch, provider, tokens, cost, expected_calls, stop):
    calls = offline_client(monkeypatch, provider, "success")
    generate = generator(monkeypatch, environment[0], provider)
    report = cycle(environment, generate, max_tokens=tokens, max_cost=cost)
    assert len(calls) == len(ledger.patches(environment[2])) == len(report.cycles) == expected_calls
    assert (report.stop, report.reserve_tokens, report.reserve_cost_usd) == (stop, 229, 0.00229)
    assert (report.tokens, report.cost_usd) == (229 * expected_calls, 0.00229 * expected_calls)
    assert journal(environment[2])[-1]["dados"] == {"parada": stop, "ciclos": expected_calls,
                                                   "tokens": report.tokens, "custo_usd": report.cost_usd}


@pytest.mark.parametrize("provider", ["claude-code", "codex"])
@pytest.mark.parametrize("outcome", ["failure", "interrupt"])
def test_terminal_failure_keeps_received_counters_only(environment, monkeypatch, provider, outcome):
    calls = offline_client(monkeypatch, provider, outcome)
    generate = generator(monkeypatch, environment[0], provider, max_output=500)
    failure = ProviderError if outcome == "failure" else KeyboardInterrupt
    with pytest.raises(failure) as error:
        cycle(environment, generate)
    assert len(calls) == error.value.execution["provider_calls"] == 1
    last = journal(environment[2])[-1]
    assert last["tipo"] == "abortado"
    assert last["dados"] == {"erro": failure.__name__, "ciclos": 0, "tokens": 229, "custo_usd": 0.00229}
    assert [row["estado"] for row in ledger.patches(environment[2])] == ["REJEITADO"]


@pytest.mark.parametrize("values,expected", [
    ({"total_input_tokens": 204, "output_tokens": 25}, 229),
    ({"total_input_tokens": 204, "total_tokens": 229}, 229),
    ({"total_input_tokens": False, "total_tokens": -7, "debug": "discard"}, 30),
    ({"total_input_tokens": "204", "total_tokens": 229.0}, 30),
])
def test_codex_explicit_totals_are_numeric_lower_bounds(tmp_path, monkeypatch, values, expected):
    usage = codex.check_events(stream({"type": "turn.completed", "usage": values}))
    if expected == 30:
        assert usage is None
    monkeypatch.setattr(rsi.implementation, "send", lambda *args, **kwargs: Reply("no patch", usage))
    assert generator(monkeypatch, tmp_path)("request").tokens == expected


@pytest.mark.parametrize("output,counts,source,charged", [
    ({"output_tokens": 3}, (4, 3), "assistant_message", 30),
    ({"output_tokens": 30, "input_tokens": -1, "cache_read_input_tokens": False}, (4, 30), "assistant_message", 50),
    ({"input_tokens": 4, "output_tokens": 3, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
     (4, 3), "result", 7),
    ({"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
     (0, 0), "result", 0),
])
def test_claude_snapshots_do_not_add_repeated_counts_or_turn_partial_data_into_a_final_receipt(
        tmp_path, monkeypatch, output, counts, source, charged):
    message = {"type": "assistant", "message": {"model": "example-1", "content": [],
               "usage": {"input_tokens": 4, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}
    result = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
              "stop_reason": "end_turn", "result": "no patch", "usage": output}
    reply = Reply()
    claude_code._read_events(stream(message, message, result), "example-1", reply)
    assert reply.usage == {"input_tokens": counts[0], "output_tokens": counts[1],
                           "cached_input_tokens": 0, "cache_creation_input_tokens": 0}
    assert reply.execution["usage_source"] == source
    monkeypatch.setattr(rsi.implementation, "send", lambda *args, **kwargs: reply)
    proposal = generator(monkeypatch, tmp_path, "claude-code")("request")
    assert (proposal.tokens, proposal.cost_usd) == (charged, charged / 100_000)


@pytest.mark.parametrize("limit,interrupted", [(74, False), (75, False), (75, True)])
def test_evaluation_failure_refunds_nothing_before_a_corrected_proposal(environment, monkeypatch, limit, interrupted):
    repo, dev, profile = environment
    fake = Fakes()
    prompts = []

    def prepare(_repo, scope, data_dir, request, **kwargs):
        prompts.append(request)
        return SimpleNamespace(prompt=request, estimated_tokens=20 if len(prompts) == 1 else 28)

    def evaluate(*args):
        if len(fake.evaluations) == 1:
            fake.evaluate(*args)
            raise ValueError("private evaluation detail")
        if fake.evaluations and interrupted:
            raise KeyboardInterrupt
        return fake.evaluate(*args)

    def proposal(complete):
        text = json.dumps({"justificativa": "fixture", "arquivos_tocados": ["nivel.json"], "testes_novos": [],
                           "riscos": [], "patch": diff_level(complete=complete, recall=0.9)})
        return Reply(text, {"input_tokens": 27, "output_tokens": 10}, {"estimated_cost_usd": 0.002})

    send = Mock(side_effect=[proposal(6), proposal(7)])
    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    monkeypatch.setattr(rsi.implementation, "send", send)
    monkeypatch.setattr(rsi, "execute", Mock(return_value=PASSED_SUITE))
    generate = rsi.implementation_generator(repo, ".", profile, provider="codex", model="example-1", max_output=10)

    def run():
        return rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate, approve_patch=lambda *_: True,
                                 budget=rsi.Budget(3, limit, 1, 60), data_dir=profile)

    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            run()
        assert journal(profile)[-1]["dados"] == {"erro": "KeyboardInterrupt", "ciclos": 1,
                                                "tokens": 74, "custo_usd": 0.004}
    else:
        report = run()
        assert report.cycles[0].reasons == (rsi.EVALUATOR_FAILED,)
        assert (report.stop, report.reserve_tokens) == ("max_tokens_previsto", 38)
        if limit == 75:
            assert report.cycles[1].state == "VALIDADO" and report.cycles[1].candidate.complete == 7
        assert (report.tokens, report.cost_usd) == (37 * send.call_count, 0.002 * send.call_count)
    assert len(prompts) == 2 and rsi.EVALUATOR_FAILED in prompts[1] and "private evaluation detail" not in prompts[1]
    assert send.call_count == len(ledger.patches(profile)) == (1 if limit == 74 else 2)
    assert rsi.verify_journal(rsi.journal_path(profile)) == (5 if limit == 75 and not interrupted else 4)
