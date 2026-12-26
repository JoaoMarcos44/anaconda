"""A hidden turn must not ask the local client to put its answer in a temporary file."""
import io
import json
from pathlib import Path
import sys
from uuid import uuid4

import pytest

from anaconda_harness import codex, console_ui, ledger, private_prompt, session_state, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.review import MAX_REPLY_BYTES, ProviderError


_CLIENT = r"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
request = sys.stdin.buffer.read().decode('utf-8')
if request == 'public control':
    assert "-o" in args
    answer = 'Public answer'
else:
    assert "-o" not in args and "--output-last-message" not in args
    question = json.loads(request.splitlines()[-1])['content']
    assert '<redacted>' in question
    answer = 'Echo ' + question + ' password=' + question.split()[-1][::-1]
if '-o' in args:
    Path(args[args.index('-o') + 1]).write_bytes(answer.encode('utf-8'))
print(json.dumps({'type':'item.completed', 'item':{'id':'item_0','type':'agent_message','text':answer}}))
print(json.dumps({'type':'turn.completed','usage':{'input_tokens':131,'output_tokens':27}}))
"""


@pytest.fixture
def hidden(monkeypatch):
    omitted, unmarked = uuid4().hex, 'Q7' + uuid4().hex
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(private_prompt, "read_hidden", lambda: f"Confira [private]{omitted}[/private] ref {unmarked}")
    monkeypatch.setattr(codex, "verified_binary", lambda: ([sys.executable, "-I", "-B", "-c", _CLIENT], "a" * 64))
    monkeypatch.setattr(codex, "_login_status", lambda *args: True)
    return omitted, unmarked, unmarked[::-1]


def _containing(directory, markers):
    return [path.name for path in directory.rglob("*") if path.is_file()
            and any(marker.encode(codec) in path.read_bytes() for marker in markers
                    for codec in ("utf-8", "utf-16-le", "utf-16-be"))]


@pytest.mark.parametrize("command", ["/private", "/privado"])
@pytest.mark.parametrize("cancel", [True, False])
def test_hidden_echo_is_never_written_even_before_cleanup(tmp_path, hidden, monkeypatch, capsys, command, cancel):
    repo, profile = tmp_path / "repo", tmp_path / ".anaconda"
    fixture_repository(repo, {"app.py": "value=1\n"}, "Local")
    session_state.checkpoint(profile, repo, ".", "model", 40000, objective="Conferir a soma.")
    state = terminal.Session(repo=repo, data_dir=profile)
    capture, writes = codex.capture, []

    def observe(args, cwd, data, *rest, **kwargs):
        assert hidden[0].encode() not in data and hidden[1].encode() in data
        result = capture(args, cwd, data, *rest, **kwargs)
        writes.append(_containing(Path(cwd).parent, hidden) + _containing(profile, hidden))
        if cancel:
            raise KeyboardInterrupt
        return result

    with monkeypatch.context() as turn:
        turn.setattr(codex, "capture", observe)
        state.execute(command)
    state.execute("/resume")
    output = "".join(capsys.readouterr())
    assert "Conferir a soma." in output and not any(marker in output for marker in hidden)
    assert not state.transcript and not state.chat.history and not state.last_answer
    row, = ledger.recent_attempts(profile)
    assert row["state"] == ("interrupted" if cancel else "completed")
    assert row["provider_execution"]["usage"] == {"input_tokens": 131, "output_tokens": 27}
    assert not _containing(profile, hidden)
    assert codex.native("public control", "model", False).text == "Public answer"
    assert writes == [[]]


def _message(text, *, event="item.completed", **attributes):
    return {"type": event, "item": {"type": "agent_message", "text": text, **attributes}}


_DONE = {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 9}}
_FINAL = "Última resposta 🐍"


@pytest.mark.parametrize(("tail", "failure"), [
    ([_message(_FINAL), _DONE], None),
    ([{"type": "error", "message": "Reconnecting... 1/3"},
      {"type": "item.completed", "item": {"type": "reasoning", "text": "draft"}},
      _message("partial", event="item.started"), _message("partial", event="item.updated"),
      _message(_FINAL, phase="final_answer"), _DONE], None),
    ([_message("partial", event="item.started"), _DONE], "incomplete_response"),
    ([_message("partial", event="item.updated"), _DONE], "incomplete_response"),
    ([_message("partial", phase="commentary"), _DONE], "incomplete_response"),
    ([_message("partial", status="incomplete"), _DONE], "incomplete_response"),
    ([_message(None), _DONE], "incomplete_response"),
    ([_message(_FINAL)], "incomplete_response"),
    ([_message(_FINAL), {"type": "turn.failed", "error": {"message": "request refused"}}], "provider_refusal"),
    ([_message(_FINAL), {"type": "turn.failed", "error": {"message": "HTTP 401"}}], "authentication_rejected"),
    ([_message(_FINAL), {"type": "error", "message": "stream disconnected"}], "network_error"),
    ([_message(_FINAL), _DONE, _message("after")], "invalid_response"),
    ([_message(" " * 3), _DONE], "invalid_response"),
    ([_message("\ud800"), _DONE], "invalid_response"),
    ([_message("á" * (MAX_REPLY_BYTES // 2 + 1)), _DONE], "invalid_response"),
])
def test_only_the_last_complete_message_of_a_successful_turn_is_shown(
        tmp_path, hidden, monkeypatch, capsys, tail, failure):
    def capture(args, cwd, data, read, deadline, **kwargs):
        events = [{"type": "turn.started"}, _message("draft"), *tail]
        return read(io.BytesIO(b"".join(json.dumps(event).encode() + b"\n" for event in events)))

    monkeypatch.setattr(codex, "capture", capture)
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path)
    if failure:
        with pytest.raises(ProviderError) as failed:
            state.execute("/private")
        assert failed.value.kind == failure
    else:
        state.execute("/private")
    output = "".join(capsys.readouterr())
    assert (_FINAL in output) == (failure is None)
    assert not any(word in output for word in ("draft", "partial", *hidden))
    assert not state.transcript and not state.chat.history and not state.last_answer
    row, = ledger.recent_attempts(tmp_path)
    refused = failure in ("provider_refusal", "authentication_rejected")
    assert row["state"] == ("refused" if refused else "failed" if failure else "completed")
    assert not _containing(tmp_path, (*hidden, _FINAL, "draft", "partial"))


@pytest.mark.parametrize("ending", ["eof", "interrupt", "invalid_data", "trailing_data", "refusal"])
def test_no_draft_is_returned_when_the_private_stream_fails_after_a_message(ending):
    marker = uuid4().hex
    events = [_message(marker)]
    if ending == "trailing_data":
        events.extend([_DONE, _message("more")])
    if ending == "refusal":
        events.append({"type": "turn.failed", "error": {"message": "synthetic error"}})
    data = b"".join(json.dumps(row).encode() + b"\n" for row in events)
    if ending == "invalid_data":
        data += b"{\n"

    class Stream(io.BytesIO):
        def readline(self, size):
            line = super().readline(size)
            if not line and ending == "interrupt":
                raise KeyboardInterrupt
            return line

    reply = codex.Reply()
    if ending == "eof":
        assert codex._read_events(Stream(data), reply, stream_reply=True) is False
    else:
        with pytest.raises(KeyboardInterrupt if ending == "interrupt" else ProviderError):
            codex._read_events(Stream(data), reply, stream_reply=True)
    assert reply.text == "" and marker not in repr(reply)


def test_nested_private_turns_end_after_errors_and_release_copied_contexts():
    from contextvars import copy_context
    from anaconda_harness.prompt_privacy import in_private_turn, private_turn

    assert not in_private_turn()
    with private_turn():
        with pytest.raises(KeyboardInterrupt), private_turn():
            assert in_private_turn()
            copy = copy_context()
            assert copy.run(in_private_turn)
            raise KeyboardInterrupt
        assert in_private_turn()
        assert copy.run(in_private_turn)
    assert not in_private_turn()
    assert not copy.run(in_private_turn)
    with private_turn():
        assert in_private_turn()
        assert not copy.run(in_private_turn)
