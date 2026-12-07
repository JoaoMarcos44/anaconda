"""Claude Code interruption and receipt regressions with synthetic events."""

import io
import json
from pathlib import Path

import pytest

from anaconda_harness import claude_code as cc
from anaconda_harness.circuit_breaker import CircuitBreaker
from anaconda_harness.ledger import audit_attempt, recent_attempts
from anaconda_harness.review import ProviderError


MODEL = "test-model"
TEXT = "synthetic private text"


def assistant(**fields):
    return {"type": "assistant", "message": {"model": MODEL, "content": [{"type": "text", "text": TEXT}],
                                             "usage": {"input_tokens": 7}}, **fields}


def result():
    return {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn",
            "num_turns": 1, "modelUsage": {MODEL: {}}, "result": TEXT}


def stream(*events):
    return io.BytesIO(b"".join(json.dumps(event).encode() + b"\n" for event in events))


@pytest.mark.parametrize("nested", [False, True])
def test_aborted_assistant_stops_before_subsequent_success(nested):
    event = assistant()
    (event["message"] if nested else event)["aborted"] = True
    events = stream(event, result())
    reply = cc.Reply()
    with pytest.raises(ProviderError) as error:
        cc._read_events(events, MODEL, reply)
    assert error.value.kind == "interrupted"
    assert reply.text == "" and reply.usage == {"input_tokens": 7}
    assert json.loads(events.readline()) == result()


@pytest.mark.parametrize("where,value", [("event", False), ("message", False), (None, None)])
def test_normal_assistant_followed_by_result_is_accepted(where, value):
    event = assistant()
    if where == "event":
        event["aborted"] = value
    elif where == "message":
        event["message"]["aborted"] = value
    reply = cc.Reply()
    cc._read_events(stream(event, result()), MODEL, reply)
    assert reply.text == TEXT and reply.execution["reported_model"] == MODEL


@pytest.mark.parametrize("value", [1, "true", None])
def test_malformed_aborted_flag_is_not_accepted_as_success(value):
    with pytest.raises(ProviderError) as error:
        cc._read_events(stream(assistant(aborted=value), result()), MODEL, cc.Reply())
    assert error.value.kind == "invalid_response"


@pytest.mark.parametrize("event,expected_state,expected_outcome,expected_category", [
    (assistant(aborted=True), "interrupted", "interrupted", "cancelled"),
    (assistant(aborted=True, error_status=401), "refused", "authentication_rejected", "authentication"),
    (assistant(aborted=True, stop_reason="refusal"), "refused", "provider_refusal", "safety_refusal"),
    (assistant(), "failed", "incomplete_response", "incomplete_response"),
])
def test_audit_receipt_distinguishes_terminal_outcomes(
        event, expected_state, expected_outcome, expected_category, monkeypatch, tmp_path):
    original_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path: False if path.name == ".git" else original_exists(path))
    monkeypatch.setattr(cc, "_BREAKER", CircuitBreaker())
    monkeypatch.setattr(cc, "verified_binary", lambda: (["synthetic"], "a" * 64))
    monkeypatch.setattr(cc, "_check_auth", lambda *args: None)
    captures = []

    def capture(args, cwd, data, reader, deadline, **kwargs):
        if "--version" in args:
            return "2.1.300"
        captures.append(1)
        return reader(stream(event, *([] if expected_outcome == "incomplete_response" else [result()])))

    monkeypatch.setattr(cc, "_capture", capture)
    execution = {}
    with pytest.raises(ProviderError) as error:
        with audit_attempt(tmp_path, selection_id="a" * 64, commit="b" * 40, provider="claude-code-cli",
                           model=MODEL, started_at="2026-01-01T00:00:00Z", execution=execution):
            cc.review({"sample.py": "value = 1\n"}, MODEL, authorized=True)
    assert error.value.kind == expected_outcome and captures == [1]
    row, = recent_attempts(tmp_path)
    receipt = row["provider_execution"]
    assert row["state"] == expected_state and row["audit_id"] is None
    assert receipt["outcome"] == expected_outcome and receipt["category"] == expected_category
    assert receipt["provider_calls"] == 1 and receipt["usage"]["input_tokens"] == 7
    assert TEXT not in str(row)
