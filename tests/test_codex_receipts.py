"""Synthetic Codex turns keep measured usage without trusting unverified output."""
from contextlib import nullcontext
from hashlib import sha256
import io
import json
from pathlib import Path

import pytest

from anaconda_harness import codex, ledger, prompt_privacy
from anaconda_harness.circuit_breaker import CircuitBreaker
from anaconda_harness.conversation import ChatSettings, Conversation
from anaconda_harness.review import ProviderError
from anaconda_harness.rsi_budget import spending


_MODEL = "fixture-model"
_SESSION = "01a2af0f-6a77-7353-a926-fd4016f651aa"
_MARKER = "synthetic-diagnostic-do-not-keep"
_COUNTS = {"total_input_tokens": 51, "cached_input_tokens": 47, "cache_write_input_tokens": 0,
           "reasoning_output_tokens": 29, "total_tokens": 159}


def _events(text, outcome):
    class Stream(io.BytesIO):
        def readline(self, size):
            line = super().readline(size)
            if not line and outcome == "cancel":
                raise KeyboardInterrupt
            return line

    rows = [
        {"type": "thread.started", "thread_id": _SESSION, "model": _MODEL},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": text, "model": _MODEL}},
        {"type": "turn.failed" if outcome == "failure" else "turn.completed", "reported_model": _MODEL,
         "error": {"message": "stream disconnected " + _MARKER},
         "usage": {**_COUNTS, "input_tokens": True, "output_tokens": -1, "debug": _MARKER}},
    ]
    if outcome == "trailing":
        rows.append({"type": "turn.completed", "usage": {"total_tokens": 0}})
    return Stream(b"".join(json.dumps(row).encode() + b"\n" for row in rows))


@pytest.mark.parametrize("outcome,kind", [
    ("failure", "network_error"), ("exit", "rate_limited"), ("trailing", "invalid_response"), ("cancel", None),
])
def test_replaying_failed_turns_keeps_only_measured_usage(outcome, kind):
    with pytest.raises(ProviderError if kind else KeyboardInterrupt) as caught:
        codex.check_events(_events(_MARKER, outcome), returncode=int(outcome == "exit"),
                           diagnostics="HTTP 429 " + _MARKER)
    error = caught.value
    assert getattr(error, "kind", None) == kind
    assert error.usage == _COUNTS
    assert spending(error, "codex", 10) == (159, 0.00159, "estimativa_bytes_4")
    assert _MARKER not in str(error) + repr(vars(error))


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("outcome,state,kind", [
    ("success", "completed", "completed"), ("blank", "failed", "invalid_response"),
    ("failure", "failed", "network_error"), ("trailing", "failed", "invalid_response"),
    ("cancel", "interrupted", "interrupted"),
])
def test_turn_receipt_agrees_with_the_answer_and_identity(tmp_path, monkeypatch, private, outcome, state, kind):
    text = "\u2003\xa0\t\u3000" if outcome == "blank" else "\u2003Resposta sintética 🐍\n"
    calls = []

    def capture(args, cwd, data, read, deadline, **kwargs):
        calls.append(sha256(data).hexdigest())
        if private:
            assert "-o" not in args and "--output-last-message" not in args
        else:
            Path(args[args.index("-o") + 1]).write_bytes(text.encode())
        return read(_events(text, outcome))

    monkeypatch.setattr(codex, "_BREAKER", CircuitBreaker())
    monkeypatch.setattr(codex, "verified_binary", lambda: (["fixture"], "a" * 64))
    monkeypatch.setattr(codex, "_login_status", lambda *args: True)
    monkeypatch.setattr(codex, "capture", capture)
    chat = Conversation()
    with prompt_privacy.private_turn() if private else nullcontext():
        if state == "completed":
            result = chat.ask("Teste sintético", ChatSettings(model=_MODEL), data_dir=tmp_path)
            assert result["answer"] == text
        else:
            with pytest.raises(KeyboardInterrupt if state == "interrupted" else ProviderError):
                chat.ask("Teste sintético", ChatSettings(model=_MODEL), data_dir=tmp_path)
            assert chat.history == []
    row, = ledger.recent_attempts(tmp_path)
    assert row["state"] == state and row["receipt_seal"]["root"]
    run = row["provider_execution"]
    assert run["outcome"] == ("incomplete_response" if outcome == "blank" and not private else kind)
    assert run["requested_model"] == _MODEL and run["reported_model"] is None
    assert run["identity_status"] == "unreported" and run["evaluation_status"] == "inconclusive"
    assert run["provider_session_id"] == _SESSION and run["usage"] == _COUNTS
    assert run["provider_calls"] == 1 and calls == [run["prompt_sha256"]]
    assert run.get("response_sha256") == (sha256(text.encode()).hexdigest() if state == "completed" else None)
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert _MARKER.encode() not in file.read_bytes() and text.encode() not in file.read_bytes()


_DRAFT = "~~~python\nprint('obsolete draft')\n~~~"
_FINAL = "~~~python\nprint('corrected version')\n~~~"


def _message(text, event="item.completed", **details):
    return {"type": event, "item": {"type": "agent_message", "text": text, **details}}


def _public_turn(monkeypatch, events, output):
    def capture(args, cwd, data, read, deadline, **kwargs):
        Path(args[args.index("-o") + 1]).write_bytes(output.encode())
        rows = [{"type": "turn.started"}, *events, {"type": "turn.completed", "usage": _COUNTS}]
        return read(io.BytesIO(b"".join(json.dumps(row).encode() + b"\n" for row in rows)))

    monkeypatch.setattr(codex, "_BREAKER", CircuitBreaker())
    monkeypatch.setattr(codex, "verified_binary", lambda: (["fixture"], "a" * 64))
    monkeypatch.setattr(codex, "_login_status", lambda *args: True)
    monkeypatch.setattr(codex, "capture", capture)


@pytest.mark.parametrize("last", [
    _message(_DRAFT, status="failed"), _message(_DRAFT, status="incomplete"),
    _message(_DRAFT, status="in_progress"), _message(_DRAFT, phase="commentary"),
    _message(_DRAFT, "item.started"), _message(_DRAFT, "item.updated"), _message(None), _message(""),
    {"type": "error", "message": "Reconnecting... 1/3"}, {"type": "turn.started"},
], ids=["failed", "incomplete", "pending", "commentary", "started", "updated", "missing", "empty",
        "reconnecting", "restart"])
def test_withdrawn_public_message_cannot_be_recovered_from_the_output_file(tmp_path, monkeypatch, capsys, last):
    from anaconda_harness import terminal

    _public_turn(monkeypatch, [_message(_DRAFT), last], _DRAFT)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile", model=_MODEL)
    with pytest.raises(ProviderError) as refused:
        state.ask("Explain the example.", authorized=True)
    assert refused.value.kind == "incomplete_response"
    assert refused.value.usage == _COUNTS
    assert not state.chat.history and not state.transcript and not state.last_answer
    with pytest.raises(ValueError, match="no answer"):
        state.execute("/copy")
    assert "obsolete draft" not in "".join(capsys.readouterr())
    row, = ledger.recent_attempts(state.data_dir)
    run = row["provider_execution"]
    assert row["state"] == "failed" and run["outcome"] == "incomplete_response"
    assert run["usage"] == _COUNTS and run["provider_calls"] == 1
    assert not run.get("response_sha256") and "obsolete draft" not in repr(row)


@pytest.mark.parametrize("messages", [
    [],
    [{"type": "error", "message": "Reconnecting... 1/3"}],
    [_message(_DRAFT, status="failed"), _message(_FINAL, phase="final_answer", status="completed")],
    [_message(_DRAFT), {"type": "error", "message": "retry"}, _message(_FINAL)],
    [_message(_DRAFT, "item.started"), _message(_FINAL), {"type": "item.completed", "item": {"type": "reasoning"}}],
], ids=["file-only", "file-after-retry", "replacement", "reconnected", "trailing-reasoning"])
def test_a_fresh_final_message_or_a_legacy_file_can_still_complete(monkeypatch, messages):
    _public_turn(monkeypatch, messages, _FINAL)
    reply = codex.native("Question", _MODEL, False)
    assert reply.text == _FINAL and reply.usage == _COUNTS
    assert reply.execution["response_sha256"] == sha256(_FINAL.encode()).hexdigest()
