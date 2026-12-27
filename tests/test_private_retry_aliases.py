"""A local command between cancellation and retry keeps the question pending with or without a slash."""
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import clipboard, console_ui, i18n, ledger, private_prompt, prompt_privacy, providers, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.provenance import Reply


@pytest.fixture
def session(tmp_path, monkeypatch):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    state.sources_declined = True
    read, confirm, copied = Mock(), Mock(), Mock(return_value=True)
    sent = []

    def complete(text, model, **options):
        sent.append((prompt_privacy.in_private_turn(), text.removeprefix(state.chat_settings().instructions + "\n")))
        return Reply("Avulsa." if sent[-1][0] else "Pública.")

    for provider in providers.PROVIDERS.values():
        monkeypatch.setattr(provider, "_complete", complete)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", read)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(clipboard, "copy", copied)
    return state, read, confirm, sent, copied


@pytest.mark.parametrize("between", [
    "help", "/help", "ajuda", "/ajuda", "cache", "attempts", "tentativas",
    "copiar", "copy", "idioma en", "compact preview", "  ",
])
@pytest.mark.parametrize("private, retry", [("/private", "tente de novo"), ("PRÍVADO", "try again")])
def test_local_command_after_a_refusal_keeps_retry_private(session, capsys, private, retry, between):
    state, read, confirm, sent, copied = session
    draft, omitted, new = (uuid4().hex for _ in range(3))
    read.side_effect = [f"Draft {draft} [private]{omitted}[/private]?", f"Now {new} [privado]{omitted}[/privado]?"]
    confirm.side_effect = [False, True]
    with i18n.using("pt"):
        state.execute("/ask Public question?")
        with pytest.raises(Cancelled):
            state.execute(private)
        state.execute(between)
        state.execute(retry)
    assert [mode for mode, _ in sent] == [False, True]
    assert read.call_count == confirm.call_count == 2
    assert json.loads(sent[-1][1]) == {"role": "user", "content": f"Now {new} <redacted>?"}
    assert not state.failed_line and not prompt_privacy.in_private_turn()
    assert state.chat.history == [("Public question?", "Pública.")] and state.last_answer == "Pública."
    assert [(q, a) for q, a, _ in state.transcript] == state.chat.history
    assert [call.args[0] for call in copied.call_args_list] == (["Pública."] if between in ("copy", "copiar") else [])
    shown = "".join(capsys.readouterr())
    assert shown.count("Avulsa.") == 1
    receipts = ledger.recent_attempts(state.data_dir)
    assert len(receipts) == 2 and all(row["state"] == "completed" for row in receipts)
    assert all(value not in shown + repr(receipts) for value in (draft, omitted, new))


@pytest.mark.parametrize("question", ["copy this sentence for me?", "compact prose?", "histórico de vendas?", "/ask Next?"])
def test_an_ordinary_new_question_replaces_the_private_retry(session, question):
    state, read, confirm, sent, copied = session
    read.side_effect = KeyboardInterrupt()
    state.execute("private")
    assert state.failed_line == "private"
    state.execute(question)
    assert not state.failed_line and read.call_count == 1
    assert sent[0][0] is False and len(sent) == 1
    assert json.loads(sent[0][1]) == {"role": "user", "content": question.removeprefix("/ask ")}
    confirm.assert_not_called()
    copied.assert_not_called()


def test_valid_menu_choice_replaces_a_failed_number_instead_of_reviving_it(session, monkeypatch):
    from anaconda_harness import codex_models

    state, read, confirm, sent, copied = session
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": [
        {"id": "gpt-alpha", "reasoning_efforts": ["low"], "default_reasoning_effort": "low"},
    ]})
    state.execute("/models")
    with pytest.raises(ValueError, match="/models"):
        state.execute("09")
    assert state.failed_line == "/model 09"
    state.execute("/models")
    state.execute("1")
    assert state.model == "gpt-alpha" and not state.failed_line
    assert not sent and not read.called and not confirm.called and not copied.called
