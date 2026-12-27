"""The UTF-8 history limit, wire budget and explicit copies cover different representations."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import clipboard, console_ui, private_prompt, providers, terminal
from anaconda_harness.conversation import ChatSettings, Conversation, MAX_HISTORY_BYTES, MAX_REPLY_BYTES
from anaconda_harness.provenance import Reply
from anaconda_harness.review import DEFAULT_MODELS, ProviderError


def _stored(chat):
    return sum(len(text.encode()) for question, answer in chat.history for text in (question, answer)) + sum(
        len(text.encode()) for text in chat.excerpts)


def _large_turns(count, reserve):
    # Each turn occupies 256 KiB, except for the space reserved in the first one.
    pairs = []
    for i, question in enumerate("🐍🍏🦊🦉"[:count]):
        size = MAX_REPLY_BYTES - len(question.encode()) - (reserve if i == 0 else 0)
        pairs.append((question, "🌿" * (size // 4) + "x" * (size % 4)))
    return pairs


@pytest.mark.parametrize("spare", [6, 7])
def test_shortening_a_pair_accounts_for_the_stored_question_and_answer_labels(spare):
    # Leave room for two letters and either six or seven bytes of excerpt labels.
    long_turns = _large_turns(4, reserve=2 + spare)
    initial = [("Q", "A"), *long_turns]
    chat = Conversation(history=initial.copy())
    assert _stored(chat) == MAX_HISTORY_BYTES - spare
    preview = chat.compact(keep=4, preview=True)
    assert chat.history == initial and not chat.excerpts
    assert chat.compact(keep=4) == preview
    if spare == 6:
        assert preview.before == preview.after and not preview.summarized
        assert chat.history == initial and not chat.excerpts
    else:
        assert preview.before > preview.after and preview.summarized == 1
        assert chat.history == long_turns and chat.excerpts == ("Q: Q\nA: A",)
        assert _stored(chat) == MAX_HISTORY_BYTES


def test_raw_history_limit_keeps_the_newest_whole_excerpt_without_charging_for_json(tmp_path, monkeypatch):
    settings = ChatSettings(budget=2 * MAX_HISTORY_BYTES)
    chat = Conversation(history=[("Mais cedo", "Antes"), ("Café?", '☕ "sim"')], binding=(settings, None))
    chat.compact(keep=0)
    old, latest = chat.excerpts
    question = "Último?"
    answer = "🌱" * (MAX_REPLY_BYTES // 4)
    # Leave exactly enough room for the newest excerpt after the maximum-sized reply.
    chat.history = _large_turns(3, reserve=len((latest + question).encode()))
    expected = [*chat.history, (question, answer)]
    send = Mock(return_value=(answer, None))
    monkeypatch.setattr(providers.codex, "complete", send)
    result = chat.ask(question, settings, data_dir=tmp_path)
    sent = send.call_args.args[0]
    assert result["prompt_bytes"] == len(sent.encode()) <= settings.budget
    assert json.loads(sent.removeprefix(settings.instructions + "\n").split("\n")[0]) == {
        "role": "history_excerpts", "content": old + "\n" + latest,
    }
    assert chat.history == expected and chat.excerpts == (latest,)
    assert _stored(chat) == MAX_HISTORY_BYTES


@pytest.mark.parametrize("command", ["/clear keep 0", "/limpar manter 0"])
def test_clear_zero_removes_the_answer_from_copy_and_code_export_after_compaction(
        command, monkeypatch, tmp_path):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    answer = "Exemplo público.\n\n```python\nprint('🍏')\n```"
    send = Mock(return_value=(answer, None))
    copy = Mock(return_value=True)
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(clipboard, "copy", copy)
    state.ask("Qual o exemplo público?", authorized=True)
    metrics = state.chat.last_prompt_bytes
    state.execute("/clear keep 1")
    state.execute("/copy")
    copy.assert_called_once_with(answer)
    state.execute("/compact keep 0")
    assert state.chat.excerpts and not state.chat.history
    state.execute(command)
    destination = tmp_path / "output.py"
    for line in ("/copiar", "/copy 1", f'/copiar 1 "{destination}"', "/copy chat"):
        with pytest.raises(ValueError, match="no answer to copy"):
            state.execute(line)
    assert not destination.exists() and not state.last_answer and not state.chat.excerpts
    assert not state.transcript and state.chat.last_prompt_bytes == metrics
    assert send.call_count == copy.call_count == 1


def test_private_turn_between_a_failed_public_question_and_retry_stays_out_of_every_copy(
        tmp_path, monkeypatch, capsys):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    state.sources_declined = True
    first = "Resposta inicial. " + "Público. " * 80 + "Fim."
    latest = "Exemplo público.\n\n```python\nprint('🌱')\n```"
    hidden = "Somente nesta consulta [privado]linha reservada[/privado]?"
    private_answer = "Retorno avulso 🌌"
    replies = [(first, None), (latest, None), ProviderError("unavailable", "offline"),
               (private_answer, None), ("Recuperado.", None), ("Fim da conversa.", None)]
    send, copy = Mock(side_effect=replies), Mock(return_value=True)
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(clipboard, "copy", copy)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", lambda: hidden)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
    state.execute("/ask Explique a soma.")
    state.execute("/perguntar Mostre um exemplo.")
    state.execute("/compactar manter 1")
    assert len(state.chat.excerpts) == len(state.chat.history) == 1
    failed = "/ask What is the next step?"
    with pytest.raises(ProviderError):
        state.execute(failed)
    capsys.readouterr()
    state.execute("/privado")
    shown = "".join(capsys.readouterr())
    assert shown.count(private_answer) == 1 and "linha reservada" not in shown
    assert state.failed_line == failed
    wire = send.call_args.args[0]
    assert json.loads(wire.removeprefix(state.chat_settings().instructions + "\n")) == {
        "role": "user", "content": "Somente nesta consulta <redacted>?"
    }
    state.execute("/copy")
    state.execute("/copiar 1")
    assert [call.args[0] for call in copy.call_args_list] == [latest, "print('🌱')\n"]
    state.execute("try again")
    assert send.call_args.args[0] == send.call_args_list[2].args[0]
    state.execute("/compact keep 0")
    assert len(state.chat.excerpts) == 3
    state.execute("/ask Continue.")
    state.execute("/copiar conversa")
    exported = tmp_path / "conversa.md"
    state.execute(f'/copy chat "{exported}"')
    copied = copy.call_args.args[0]
    assert copied == exported.read_text(encoding="utf-8")
    assert all(answer in copied for answer in (first, latest, "Recuperado.", "Fim da conversa."))
    assert send.call_count == 6 and copy.call_count == 3
    public = [call.args[0] for i, call in enumerate(send.call_args_list) if i != 3]
    assert "Recuperado." in public[-1] and "Resposta inicial." in public[-1]
    for marker in ("linha reservada", "Somente nesta consulta", private_answer):
        assert all(marker not in text for text in [copied, *public, *state.chat.excerpts])
        assert all(marker.encode() not in file.read_bytes() for file in state.data_dir.rglob("*") if file.is_file())


@pytest.mark.parametrize("overflow", [0, 1])
def test_json_excerpts_drop_one_whole_turn_at_the_first_byte_over_the_wire_limit(overflow):
    def size(excerpts):
        record = json.dumps({"role": "history_excerpts", "content": "\n".join(excerpts)},
                            ensure_ascii=False, separators=(",", ":"))
        return len(("\n" + record).encode())

    pairs = [(f"Etapa {i} 🌱?", "á\n" + "\x00" * 163) for i in range(4)]
    excerpts = [f"Q: {q}\nA: {a}" for q, a in pairs]
    padding = "x" * (4096 - size(excerpts) + overflow)
    q, a = pairs[-1]
    pairs[-1] = q, a + padding
    excerpts[-1] += padding
    assert size(excerpts) == 4096 + overflow and len((a + padding).encode()) <= 288
    chat = Conversation(history=pairs.copy())
    plan = chat.compact(keep=0)
    assert not chat.history and chat.excerpts == tuple(excerpts[overflow:])
    assert plan.dropped == overflow and plan.after == size(chat.excerpts) <= 4096


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_retry_of_failed_private_turn_reads_new_input_and_never_replays_old_text(
        provider, tmp_path, monkeypatch, capsys):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile",
                             provider=provider, model=DEFAULT_MODELS[provider])
    state.sources_declined = True
    hidden = Mock(side_effect=["First draft [private]omit one[/private]?",
                              "Outra tentativa [privado]omit two[/privado]?"])
    send = Mock(side_effect=[ProviderError("unavailable", "offline"), Reply("Resposta avulsa 🦉"), Reply("Public.")])
    monkeypatch.setattr(providers.get(provider), "_complete", send)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", hidden)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
    with pytest.raises(ProviderError):
        state.execute("/private")
    assert state.failed_line == "/private"
    state.execute("tente de novo")
    output = "".join(capsys.readouterr())
    assert output.count("Resposta avulsa 🦉") == 1
    assert all(word not in output for word in ("First draft", "Outra tentativa", "omit one", "omit two"))
    assert hidden.call_count == 2 and not state.failed_line
    assert not state.chat.history and not state.chat.excerpts and not state.last_answer and not state.transcript
    state.execute("/ask Public question?")
    assert send.call_count == 3
    for call, expected in zip(send.call_args_list,
                              ("First draft <redacted>?", "Outra tentativa <redacted>?", "Public question?"),
                              strict=True):
        assert json.loads(call.args[0].removeprefix(state.chat_settings().instructions + "\n")) == {
            "role": "user", "content": expected,
        }
    assert state.chat.history == [("Public question?", "Public.")]
