"""Retry private commands with fresh input without replacing the active public conversation."""
from copy import deepcopy
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import cli, clipboard, console_ui, i18n, ledger, private_prompt, prompt_privacy, providers, terminal
from anaconda_harness.conversation import ChatSettings
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.review import DEFAULT_MODELS, ProviderError


@pytest.fixture
def offline(monkeypatch):
    read, send, copied, private = Mock(), Mock(), Mock(return_value=True), []

    def complete(*args, **kwargs):
        private.append(prompt_privacy.in_private_turn())
        return send(*args, **kwargs)

    for provider in providers.PROVIDERS.values():
        monkeypatch.setattr(provider, "_complete", complete)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", read)
    monkeypatch.setattr(clipboard, "copy", copied)
    return read, send, copied, private


def _receipts(profile, send, states, forbidden):
    rows = ledger.recent_attempts(profile)[::-1]
    assert [row["state"] for row in rows] == states
    for row, request in zip(rows, send.call_args_list, strict=True):
        assert row["kind"] == "conversation" and row["finished_at"] and row["receipt_seal"]
        assert row["model"] == request.args[1]
        assert row["provider_execution"]["prompt_bytes"] == len(request.args[0].encode())
        assert all(token not in json.dumps(row) for token in forbidden)
    for path in profile.rglob("*"):
        assert all(token not in str(path) for token in forbidden)
        if path.is_file():
            data = path.read_bytes()
            assert all(token.encode(encoding) not in data for token in forbidden
                       for encoding in ("utf-8", "utf-16-le", "utf-16-be"))
    return rows


@pytest.mark.parametrize("language, command, retry", [("en", "private", "try again"), ("pt", "privado", "tente de novo")])
@pytest.mark.parametrize("stop", ["input", "consent", "decline", "transport", "offline"])
def test_retry_after_initial_private_command_reopens_hidden_input_and_requires_new_consent(
        tmp_path, monkeypatch, offline, capsys, language, command, retry, stop):
    read, send, copied, private = offline
    monkeypatch.chdir(tmp_path)
    profile = tmp_path / "profile"
    console = Mock()
    console.read.side_effect = [retry, retry, "/copy", "/copy chat", "/attempts", "/quit"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    first, rejected, last, omitted, answer = (uuid4().hex for _ in range(5))
    read.side_effect = [
        KeyboardInterrupt() if stop == "input" else f"Antes {first} [private]{omitted}[/private]?",
        f"Depois {rejected} [private]{omitted}[/private]?",
        f"Final {last} [privado]{omitted}[/privado]?",
    ]
    initial = {"consent": [KeyboardInterrupt()], "decline": ["no"]}.get(stop, [])
    console.confirm.side_effect = [*initial, "no", "sim"]
    error = {"transport": KeyboardInterrupt(), "offline": ProviderError("unavailable", "Offline.")}.get(stop)

    def respond(*args, **kwargs):
        assert prompt_privacy.in_private_turn(), "Retry was sent as a public question"
        if send.call_count == 1 and error:
            raise error
        return Reply(answer)

    send.side_effect = respond
    args = ["--authorized"] if error else []
    with i18n.using(language):
        assert cli.main(["--console", "--ledger-dir", str(profile), *args, command]) == 0
    out, err = capsys.readouterr()
    assert not err and out.count(answer) == 1
    assert read.call_count == 3 and console.confirm.call_count == len(initial) + 2
    restored = [call.args[0] for call in console.bring_back.call_args_list]
    assert restored == ["/" + command, "/" + command, "/copy", "/copy chat"]
    copied.assert_not_called()
    assert private == [True] * (int(error is not None) + 1) and not prompt_privacy.in_private_turn()
    expected = [f"Antes {first} <redacted>?"] if error else []
    expected.append(f"Final {last} <redacted>?")
    for request, question in zip(send.call_args_list, expected, strict=True):
        wire = request.args[0]
        assert json.loads(wire.removeprefix(ChatSettings().instructions + "\n")) == {"role": "user", "content": question}
    assert all(token not in out for token in (first, rejected, last, omitted))
    states = {"transport": ["interrupted"], "offline": ["failed"]}.get(stop, [])
    rows = _receipts(profile, send, [*states, "completed"], (first, rejected, last, omitted, answer))
    assert all(row["commit"] is None and row["selection_id"] is None for row in rows)


@pytest.mark.parametrize("alias", ["privado", "private", "/privado", "/private"])
@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_private_command_preserves_an_interrupted_public_request_and_approved_git_context(
        tmp_path, monkeypatch, offline, capsys, alias, provider):
    read, send, copied, private = offline
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    source = "def volume(): return 17"
    commit = fixture_repository(repo, {"volume.py": source + "\n"}, "local")
    state = terminal.Session(repo=repo, data_dir=profile, use_sources=True, skill="code-review",
                             provider=provider, model=DEFAULT_MODELS[provider])
    first, second = "Explique volume.py", "Continue sobre volume.py"
    original = "Exemplo público.\n\n```python\nprint(17)\n```"
    recovered = "Próximo passo público."
    reference, omitted, hidden = (uuid4().hex for _ in range(3))
    read.return_value = f"Compare {reference} [private]{omitted}[/private] e [privado]{omitted}[/privado]."
    confirm = Mock(return_value=True)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    send.side_effect = [Reply(original, {"input_tokens": 42}), KeyboardInterrupt(),
                        Reply(hidden, {"input_tokens": 91}, {"diagnostic": reference}), Reply(recovered)]
    state.execute("/ask " + first)
    state.execute("/compact keep 0")
    assert state.chat.approved and state.chat.excerpts and not state.chat.history
    state.execute("/perguntar " + second)
    public = deepcopy(state.chat)
    state.execute(alias)
    assert state.chat == public and state.use_sources and state.last_answer == original
    assert state.chat.last_usage == {"input_tokens": 42}
    assert state.failed_line == "/perguntar " + second
    state.execute("/copy")
    state.execute("/copiar 1")
    state.execute("/cache")
    state.execute("try again")
    state.execute("/copiar conversa")
    state.execute("/tentativas")
    assert private == [False, False, True, False] and not prompt_privacy.in_private_turn()
    assert confirm.call_count == 2 and read.call_count == 1
    before, interrupted, isolated, retried = [call.args[0] for call in send.call_args_list]
    assert interrupted == retried and all(source in request for request in (before, interrupted))
    assert json.loads(isolated.removeprefix(state.chat_settings().instructions + "\n")) == {
        "role": "user", "content": f"Compare {reference} <redacted> e <redacted>.",
    }
    assert [json.loads(line) for line in retried.splitlines()[-2:]] == [
        {"role": "history_excerpts", "content": f"Q: {first}\nA: {original}"},
        {"role": "user", "content": second},
    ]
    assert not state.failed_line and state.chat.history == [(second, recovered)]
    assert [(q, a) for q, a, _ in state.transcript] == [(first, original), (second, recovered)]
    assert state.last_answer == recovered
    answer, code, transcript = [call.args[0] for call in copied.call_args_list]
    assert answer == original and code == "print(17)\n"
    assert all(transcript.count(value) == 1 for value in (first, original, second, recovered))
    out, err = capsys.readouterr()
    assert not err and out.count(hidden) == 1 and omitted not in out and reference not in out
    forbidden = reference, omitted, hidden
    for text in (before, interrupted, transcript, *state.chat.excerpts):
        assert all(token not in text for token in forbidden)
    rows = _receipts(profile, send, ["completed", "interrupted", "completed", "completed"], forbidden)
    assert rows[2]["commit"] is None and rows[2]["selection_id"] is None
    assert rows[2]["provider_execution"]["usage"] == {"input_tokens": 91}
    assert all(rows[i]["commit"] == commit and rows[i]["selection_id"] == public.context.selection_id
               for i in (0, 1, 3))


@pytest.mark.parametrize("replacement, is_private", [
    ("/privado", True), ("Prívado", True), ("/ask Public question?", False), ("/perguntar Pergunta pública?", False),
])
def test_completed_replacement_does_not_leave_the_cancelled_private_command_pending(
        replacement, is_private, monkeypatch, tmp_path, offline):
    read, send, copied, private = offline
    read.side_effect = [KeyboardInterrupt(), "Fresh question"]
    send.return_value = Reply("Local reply.")
    monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    state.execute("/private")
    assert state.failed_line == "/private"
    state.execute(replacement)
    assert private == [is_private] and read.call_count == 1 + int(is_private)
    assert not state.failed_line and not prompt_privacy.in_private_turn()
    copied.assert_not_called()


def test_interrupted_private_transport_and_declined_retry_leave_public_history_and_usage_intact(
        monkeypatch, tmp_path, offline, capsys):
    read, send, copied, private = offline
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    state.sources_declined = True
    draft, rejected, last, omitted, withheld = (uuid4().hex for _ in range(5))
    read.side_effect = [f"Consulta {name} [private]{omitted}[/private]?" for name in (draft, rejected, last)]
    confirm = Mock(side_effect=[True, False, True])
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    interrupted = KeyboardInterrupt()
    interrupted.usage = {"input_tokens": 31, "output_tokens": 2, "diagnostics": draft}
    interrupted.execution = {"provider_calls": 1, "response": withheld}
    send.side_effect = [Reply("Primeira.", {"input_tokens": 16}), interrupted,
                        Reply(f"[privado]{withheld}[/privado]"), Reply("Segunda.")]
    state.execute("/ask Start here.")
    before = deepcopy(state.chat)
    state.execute("/private")
    assert state.chat == before and state.failed_line == "/private" and not prompt_privacy.in_private_turn()
    with pytest.raises(Cancelled):
        state.execute("try again")
    assert state.chat == before and send.call_count == 2
    state.execute("/copiar")
    state.execute("tente de novo")
    assert not state.failed_line and state.chat == before and state.last_answer == "Primeira."
    state.execute("/copy")
    state.execute("/ask Continue.")
    state.execute("/copy chat")
    assert private == [False, True, True, False] and read.call_count == confirm.call_count == 3
    assert state.chat.history == [("Start here.", "Primeira."), ("Continue.", "Segunda.")]
    requests = [call.args[0].removeprefix(state.chat_settings().instructions + "\n") for call in send.call_args_list]
    for wire, name in zip(requests[1:3], (draft, last), strict=True):
        assert json.loads(wire) == {"role": "user", "content": f"Consulta {name} <redacted>?"}
    assert [json.loads(line) for line in requests[-1].splitlines()] == [
        {"role": "user", "content": "Start here."}, {"role": "assistant", "content": "Primeira."},
        {"role": "user", "content": "Continue."},
    ]
    forbidden = draft, rejected, last, omitted, withheld
    rows = _receipts(state.data_dir, send, ["completed", "interrupted", "completed", "completed"], forbidden)
    execution = rows[1]["provider_execution"]
    assert execution["category"] == "cancelled" and execution["provider_calls"] == 1
    assert execution["usage"] == {"input_tokens": 31, "output_tokens": 2}
    state.execute("/attempts " + rows[1]["attempt_id"])
    first, again, transcript = [call.args[0] for call in copied.call_args_list]
    assert first == again == "Primeira." and "Primeira." in transcript and "Segunda." in transcript
    visible = transcript + "".join(capsys.readouterr())
    assert all(token not in visible for token in forbidden)
