"""Billable provider metadata survives partial replies and rejected patch attempts."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import ledger, rsi
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError
from tests.test_rsi import Fakes, GENEROUS_BUDGET, SUITE_OK, diff_level, environment, journal


def generator(monkeypatch, root, provider="codex", **options):
    plan = SimpleNamespace(prompt="prompt", estimated_tokens=20)
    monkeypatch.setattr(rsi.implementation, "prepare", lambda *a, **kw: plan)
    return rsi.implementation_generator(root, ".", root, provider=provider, model="example-1",
                                        **{"max_output": 10, "usd_per_mtok": 10.0, **options})


def run(environment, generate, *, ceiling=1_000, **options):
    repo, dev, profile = environment
    return rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=Fakes("").evaluate,
                             approve_patch=lambda *a: pytest.fail("no usable proposal"),
                             budget=rsi.Budget(3, ceiling, 1.0, 60.0), data_dir=profile, **options)


@pytest.mark.parametrize("provider,usage,expected", [
    ("codex", {"input_tokens": 250, "cached_input_tokens": 123}, 260),
    ("codex", {"output_tokens": 400}, 420),
    ("codex", {"cached_input_tokens": 35, "output_tokens": 0}, 45),
    ("codex", {"input_tokens": 1}, 30),
    ("claude-code", {"input_tokens": 20, "cached_input_tokens": 30, "output_tokens": 25}, 75),
    ("claude-code", {"cache_creation_input_tokens": 120}, 130),
])
def test_incomplete_reply_never_replaces_larger_counters_with_smaller_estimates(
        tmp_path, monkeypatch, provider, usage, expected):
    monkeypatch.setattr(rsi.implementation, "send", lambda *a, **kw: Reply("no patch", usage))
    proposal = generator(monkeypatch, tmp_path, provider)("request")
    assert proposal.tokens == expected
    assert proposal.cost_usd == expected * 10 / 1_000_000
    assert proposal.source == "estimativa_bytes_4"


@pytest.mark.parametrize("where", ["diff", "source"])
def test_sensitive_generated_patch_stays_out_of_review_and_the_journal(environment, where):
    from uuid import uuid4

    repo, dev, profile = environment
    marker = "synthetic" + uuid4().hex
    diff = diff_level(complete=6, api_key=marker) if where == "diff" else diff_level(complete=6)
    source = "token=" + marker if where == "source" else "recibo"
    fakes = Fakes()
    report = rsi.execute_cycle(repo, dev, generate_patch=lambda _: rsi.Proposal(diff, 17, .02, source),
                               evaluate=fakes.evaluate, budget=GENEROUS_BUDGET, data_dir=profile,
                               approve_patch=lambda *_: pytest.fail("a sensitive proposal reached review"),
                               command_suite=SUITE_OK)
    [cycle] = report.cycles
    assert cycle.state == "REJEITADO" and "privacidade" in " ".join(cycle.reasons)
    assert report.tokens == 17 and report.cost_usd == .02 and len(fakes.evaluations) == 1
    [record] = ledger.patches(profile)
    assert not record["desfechos"]["diff"] and record["desfechos"]["tokens"] == 17
    assert marker not in json.dumps(journal(profile)) + json.dumps(record)
    for entry in profile.rglob("*"):
        if entry.is_file():
            assert marker.encode() not in entry.read_bytes()


def test_billable_reply_with_a_sensitive_explanation_is_rejected_without_the_text(environment, monkeypatch):
    from uuid import uuid4

    marker = "synthetic" + uuid4().hex
    text = json.dumps({"justificativa": "Bearer " + marker, "arquivos_tocados": ["nivel.json"],
                       "testes_novos": [], "riscos": [], "patch": diff_level(complete=6)})
    send = Mock(return_value=Reply(text, {"input_tokens": 250, "output_tokens": 10}))
    monkeypatch.setattr(rsi.implementation, "send", send)
    report = run(environment, generator(monkeypatch, environment[0]), ceiling=519)
    [cycle] = report.cycles
    assert cycle.state == "REJEITADO" and "privacidade" in " ".join(cycle.reasons)
    assert report.tokens == 260 and report.stop == "max_tokens_previsto"
    send.assert_called_once()
    profile = environment[2]
    [record] = ledger.patches(profile)
    assert marker not in json.dumps(journal(profile)) + json.dumps(record)
    assert not record["desfechos"]["diff"]


def test_incomplete_receipt_can_stop_the_next_request(environment, monkeypatch):
    send = Mock(return_value=Reply("no patch", {"input_tokens": 250}))
    monkeypatch.setattr(rsi.implementation, "send", send)
    report = run(environment, generator(monkeypatch, environment[0]), ceiling=519)
    assert send.call_count == 1
    assert report.tokens == 260 and report.stop == "max_tokens_previsto"
    assert journal(environment[2])[-2]["dados"]["reserva_tokens"] == 260


def test_invalid_counters_and_unrepresentable_cost_fall_back_to_estimates(tmp_path, monkeypatch):
    reply = Reply("no patch", {"input_tokens": -5, "output_tokens": True}, {"estimated_cost_usd": 10**400})
    monkeypatch.setattr(rsi.implementation, "send", lambda *a, **kw: reply)
    proposal = generator(monkeypatch, tmp_path)("request")
    assert proposal.tokens == 30 and proposal.cost_usd == 0.0003


@pytest.mark.parametrize("provider,usage,price,tokens,total_cost", [
    ("codex", {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 15}, None, 55, 0.05055),
    ("claude-code", {"input_tokens": 10, "cached_input_tokens": 5, "cache_creation_input_tokens": 4},
     0.12, 19, 0.17),
    ("codex", {"output_tokens": 5}, 0.0, 5, 0.05),
    ("codex", {"input_tokens": 12}, float("nan"), 12, 0.05012),
    ("claude-code", None, 0.23, 0, 0.28),
    ("codex", None, None, 0, 0.05),
])
@pytest.mark.parametrize("interrupt", [False, True])
def test_failed_attempt_adds_only_reported_usage_to_previous_cycles(
        environment, monkeypatch, provider, usage, price, tokens, total_cost, interrupt):
    profile = environment[2]
    failure = KeyboardInterrupt() if interrupt else ProviderError("timeout", "private diagnostic")
    failure.usage = usage
    failure.execution = {"estimated_cost_usd": price, "private": "private diagnostic"}
    first = Reply("no patch", None, {"estimated_cost_usd": 0.05})
    send = Mock(side_effect=[first, failure])
    monkeypatch.setattr(rsi.implementation, "send", send)
    with pytest.raises(type(failure)) as raised:
        run(environment, generator(monkeypatch, environment[0], provider))
    assert raised.value is failure and send.call_count == 2
    last = journal(profile)[-1]
    assert last["tipo"] == "abortado"
    assert last["dados"] == {"erro": type(failure).__name__, "ciclos": 1,
                            "tokens": 30 + tokens, "custo_usd": total_cost}
    assert rsi.verify_journal(rsi.journal_path(profile)) == 4
    assert "private" not in rsi.journal_path(profile).read_text("utf-8")
    assert [p["estado"] for p in ledger.patches(profile)] == ["REJEITADO", "REJEITADO"]


def test_rejected_model_still_accounts_for_the_receipt(environment, monkeypatch):
    reply = Reply("private response", {"input_tokens": 25, "output_tokens": 1},
                  {"identity_status": "mismatch", "reported_model": "another-model",
                   "estimated_cost_usd": 0.002})
    client = SimpleNamespace(complete=lambda *a, **kw: reply)
    monkeypatch.setattr(rsi.implementation.providers, "get", lambda _: client)
    with pytest.raises(ProviderError) as raised:
        run(environment, generator(monkeypatch, environment[0]))
    assert raised.value.kind == "model_mismatch"
    assert journal(environment[2])[-1]["dados"] == {
        "erro": "ProviderError", "ciclos": 0, "tokens": 26, "custo_usd": 0.002}
    assert "private" not in rsi.journal_path(environment[2]).read_text("utf-8")


@pytest.mark.parametrize("cycles,tokens", [(1.5, 10), (2, 10.5), (True, 10), (1, False)])
def test_cycle_and_token_limits_are_integer_counts(cycles, tokens):
    with pytest.raises(ValueError, match="orçamento exige ciclos, tokens"):
        rsi.Budget(cycles, tokens, 1.0, 60.0)


@pytest.mark.parametrize("tokens,cost", [(-1, 0), (True, 0), (0.1, 1), (1, -1), (0, float("nan")), (1, True)])
def test_invalid_spending_cannot_extend_the_budget(tmp_path, tokens, cost):
    with pytest.raises(ValueError, match="consumo exige tokens inteiros"):
        rsi.Proposal("", tokens, cost)
    with pytest.raises(ValueError, match="consumo exige tokens inteiros"):
        run((tmp_path, tmp_path, tmp_path), None, reserve_tokens=tokens, reserve_cost=cost)
    assert not rsi.journal_path(tmp_path).exists()


@pytest.mark.parametrize("options", [{"max_output": 0}, {"max_output": 2.5}, {"usd_per_mtok": -1},
                                     {"usd_per_mtok": True}, {"usd_per_mtok": float("inf")}])
def test_generator_rejects_invalid_limits_before_preparation(tmp_path, monkeypatch, options):
    with pytest.raises(ValueError, match="--max-output and --usd-per-mtok must be positive and finite"):
        generator(monkeypatch, tmp_path, **options)
