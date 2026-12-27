"""A native retry or a nominally successful result must not undo a terminal event."""
from io import BytesIO
import json

import pytest

from anaconda_harness import claude_code as cc, i18n, ledger
from anaconda_harness.conversation import ChatSettings, Conversation
from anaconda_harness.review import ProviderError

MODEL = "example-1"
ANSWER = "synthetic-answer-marker"
DIAGNOSTIC = "synthetic-diagnostic-marker"
QUESTION = "synthetic-question-marker"
ASSISTANT = {"type": "assistant", "message": {"model": MODEL, "content": [{"type": "text", "text": ANSWER}],
             "usage": {"input_tokens": 20, "cache_read_input_tokens": 4, "output_tokens": 2, "debug": DIAGNOSTIC}}}
RETRY = {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 2, "diagnostic": DIAGNOSTIC}
RESULT = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "stop_reason": "end_turn",
          "result": ANSWER, "modelUsage": {MODEL: {}}, "usage": {"output_tokens": 0}, "total_cost_usd": 0.0012}


def stream(*events):
    return BytesIO(b"".join(json.dumps(event).encode() + b"\n" for event in events))


@pytest.mark.parametrize("fields, outcome", [
    ({"api_error_status": 401}, "authentication_rejected"),
    ({"api_error_status": 503, "error_status": 401}, "authentication_rejected"),
    ({"error": {"type": "authentication_error", "message": DIAGNOSTIC}}, "authentication_rejected"),
    ({"api_error_status": 403}, "access_rejected"),
    ({"error": "permission_error"}, "access_rejected"),
    ({"error": "billing_error"}, "usage_limit"),
    ({"error": "refusal"}, "provider_refusal"),
    ({"stop_reason": "refusal", "error_status": 529}, "provider_refusal"),
    ({"permission_denials": [{"tool_name": DIAGNOSTIC}]}, "permission_denied"),
    ({"terminal_reason": "prompt_too_long"}, "context_incomplete"),
    ({"terminal_reason": "cancelled", "error_status": 429}, "interrupted"),
    ({"aborted": True, "error_status": 503}, "interrupted"),
    ({"aborted": 1}, "invalid_response"),
])
def test_chat_stops_at_the_first_terminal_retry(fields, outcome):
    events = stream(ASSISTANT, RETRY | fields, RESULT)
    reply = cc.Reply()
    with pytest.raises(ProviderError) as error:
        cc._read_events(events, MODEL, reply, retries=cc.CHAT_RETRIES)
    assert error.value.kind == outcome
    assert reply.text == "" and json.loads(events.read()) == RESULT
    assert reply.usage == {"input_tokens": 20, "cached_input_tokens": 4, "output_tokens": 2}
    assert reply.execution == {"reported_model": MODEL, "usage_source": "assistant_message"}
    assert DIAGNOSTIC not in str(error.value)


@pytest.mark.parametrize("aborted", [1, "false", None, {}])
def test_malformed_result_flags_keep_only_observed_usage(aborted):
    reply = cc.Reply()
    with pytest.raises(ProviderError) as error:
        cc._read_events(stream(RESULT | {"aborted": aborted}), MODEL, reply)
    assert error.value.kind == "invalid_response"
    assert reply.text == "" and reply.usage == {"output_tokens": 0}
    assert reply.execution["usage_source"] == "result"


def test_a_retry_cannot_start_after_a_final_result():
    events = stream(ASSISTANT, RESULT, RETRY | {"error_status": 503})
    with pytest.raises(ProviderError) as error:
        cc._read_events(events, MODEL, cc.Reply(), retries=cc.CHAT_RETRIES)
    assert error.value.kind == "invalid_response"


def test_aborted_system_event_stops_before_a_result():
    events = stream(ASSISTANT, {"type": "system", "subtype": "status", "aborted": True}, RESULT)
    with pytest.raises(ProviderError) as error:
        cc._read_events(events, MODEL, cc.Reply())
    assert error.value.kind == "interrupted" and json.loads(events.read()) == RESULT


@pytest.mark.parametrize("fields", [{"error_status": 429}, {"api_error_status": 503}, {"error": "connection_error"}])
def test_transient_chat_retry_can_still_succeed(fields):
    events = stream(RETRY | fields | {"aborted": False}, ASSISTANT, RESULT | {"aborted": False})
    reply = cc.Reply()
    cc._read_events(events, MODEL, reply, retries=cc.CHAT_RETRIES)
    assert reply.text == ANSWER
    assert reply.usage == {"input_tokens": 20, "cached_input_tokens": 4, "output_tokens": 0}
    assert reply.execution["usage_source"] == "assistant_message"


@pytest.mark.parametrize("text", [ANSWER, "a different synthetic answer"])
@pytest.mark.parametrize("model_usage", ["missing", "empty", "null"])
def test_retry_does_not_attribute_previous_message_to_final_result(text, model_usage):
    result = RESULT | {"result": text}
    if model_usage == "missing":
        del result["modelUsage"]
    else:
        result["modelUsage"] = {} if model_usage == "empty" else None
    reply = cc.Reply()
    cc._read_events(stream(ASSISTANT, RETRY | {"error_status": 503}, result), MODEL, reply,
                    retries=cc.CHAT_RETRIES)
    cc.finish(reply, MODEL)
    assert reply.text == text
    assert reply.execution["reported_model"] is None
    assert reply.execution["identity_status"] == "unreported"
    assert reply.execution["evaluation_status"] == "inconclusive"


@pytest.mark.parametrize("reported, status", [(MODEL, "verified"), (None, "inconclusive")])
def test_retry_uses_the_new_assistant_message_for_identity(reported, status):
    text = "new synthetic answer"
    message = ASSISTANT["message"] | {"model": reported, "content": [{"type": "text", "text": text}]}
    result = RESULT | {"result": text, "modelUsage": {}}
    reply = cc.Reply()
    cc._read_events(stream(ASSISTANT, RETRY | {"error_status": 503},
                           {"type": "assistant", "message": message}, result), MODEL, reply,
                    retries=cc.CHAT_RETRIES)
    cc.finish(reply, MODEL)
    assert reply.text == text and reply.execution["reported_model"] == reported
    assert reply.execution["evaluation_status"] == status


@pytest.mark.parametrize("reported", [MODEL, "another-model"])
def test_retry_accepts_only_matching_authoritative_model_usage(reported):
    result = RESULT | {"result": "new synthetic answer", "modelUsage": {reported: {}}}
    reply = cc.Reply()
    events = stream(ASSISTANT, RETRY | {"error_status": 503}, result)
    if reported != MODEL:
        with pytest.raises(ProviderError) as error:
            cc._read_events(events, MODEL, reply, retries=cc.CHAT_RETRIES)
        assert error.value.kind == "model_mismatch"
        return
    cc._read_events(events, MODEL, reply, retries=cc.CHAT_RETRIES)
    cc.finish(reply, MODEL)
    assert reply.text == result["result"]
    assert reply.execution["reported_model"] == MODEL
    assert reply.execution["identity_status"] == "matched"
    assert reply.execution["evaluation_status"] == "verified"


def test_different_result_without_retry_still_fails_integrity_check():
    events = stream(ASSISTANT, RESULT | {"result": "different", "modelUsage": {}})
    with pytest.raises(ProviderError) as error:
        cc._read_events(events, MODEL, cc.Reply(), retries=cc.CHAT_RETRIES)
    assert error.value.kind == "integrity_mismatch"


def test_conversation_records_retry_without_current_model_evidence(tmp_path, monkeypatch):
    events = stream(ASSISTANT, RETRY | {"error_status": 503}, RESULT | {"modelUsage": {}})

    def capture(args, cwd, data, reader, deadline, **kwargs):
        if "--version" in args:
            return "2.1.300"
        return reader(events)

    monkeypatch.setattr(cc, "_BREAKER", cc.CircuitBreaker())
    monkeypatch.setattr(cc, "verified_binary", lambda: (["fixture"], "a" * 64))
    monkeypatch.setattr(cc, "_check_auth", lambda *args: None)
    monkeypatch.setattr(cc, "_capture", capture)
    profile = tmp_path / "profile"
    answer = Conversation().ask(QUESTION, ChatSettings(provider="claude-code", model=MODEL),
                                confirm=lambda _: True, data_dir=profile)
    row, = ledger.recent_attempts(profile)
    for execution in (answer["provider_execution"], row["provider_execution"]):
        assert execution["reported_model"] is None
        assert execution["identity_status"] == "unreported"
        assert execution["evaluation_status"] == "inconclusive"


@pytest.mark.parametrize("during_retry", [False, True])
def test_interrupted_chat_preserves_measurements_without_publishing_an_answer(tmp_path, monkeypatch, during_retry):
    events = (stream(ASSISTANT, RETRY | {"terminal_reason": "canceled"}, RESULT) if during_retry
              else stream(ASSISTANT, RESULT | {"aborted": True, "diagnostic": DIAGNOSTIC}))
    calls = []

    def capture(args, cwd, data, reader, deadline, **kwargs):
        if "--version" in args:
            return "2.1.300"
        calls.append(len(data))
        return reader(events)

    monkeypatch.setattr(cc, "_BREAKER", cc.CircuitBreaker())
    monkeypatch.setattr(cc, "verified_binary", lambda: (["fixture"], "a" * 64))
    monkeypatch.setattr(cc, "_check_auth", lambda *args: None)
    monkeypatch.setattr(cc, "_capture", capture)
    chat = Conversation()
    profile = tmp_path / "profile"
    settings = ChatSettings(provider="claude-code", model=MODEL)
    with pytest.raises(ProviderError) as error:
        chat.ask(QUESTION, settings, confirm=lambda _: True, data_dir=profile)
    assert error.value.kind == "interrupted" and not chat.history and chat.last_usage is None
    for language, expected in (("pt", "interrompida"), ("en", "interrupted")):
        with i18n.using(language):
            assert expected in i18n.tr(str(error.value))
    row, = ledger.recent_attempts(profile)
    receipt = row["provider_execution"]
    assert row["state"] == receipt["outcome"] == "interrupted" and receipt["category"] == "cancelled"
    assert receipt["evaluation_status"] == "inconclusive" and "response_sha256" not in receipt
    assert calls == [receipt["prompt_bytes"]] and receipt["provider_calls"] == 1
    assert receipt["usage"] == {"input_tokens": 20, "cached_input_tokens": 4, "output_tokens": 2 if during_retry else 0}
    assert receipt["usage_source"] == "assistant_message"
    if during_retry:
        assert "estimated_cost_usd" not in receipt and json.loads(events.read()) == RESULT
    else:
        assert receipt["estimated_cost_usd"] == 0.0012
    for marker in (QUESTION, ANSWER, DIAGNOSTIC):
        assert marker not in str(row) + str(error.value) + repr(vars(error.value))
        assert all(marker.encode() not in path.read_bytes() for path in profile.rglob("*") if path.is_file())
