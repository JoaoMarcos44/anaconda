"""Vault consent and the complete prompt delivered to each conversation adapter."""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import (
    console_ui, encrypted_profile, ledger, private_prompt, prompt_privacy, providers, terminal, vault_store,
)
from anaconda_harness.chat_context import GitScope, SourceContext
from anaconda_harness.provenance import Reply
from anaconda_harness.review import DEFAULT_MODELS, input_bytes


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("send", [False, True])
def test_vault_question_reaches_only_the_chosen_adapter_after_separate_consent(
        tmp_path, monkeypatch, capsys, provider, send):
    profile, repo = tmp_path / "profile", tmp_path / "repo"
    repo.mkdir()
    key = "Exemplo para o cofre do cais"
    model = DEFAULT_MODELS[provider]
    state = terminal.Session(data_dir=profile, repo=repo, provider=provider, model=model, use_sources=True)
    prior, old_answer = "Mapa da praça", "Jardim de pedra"
    state.chat.history = [(prior, old_answer)]
    state.transcript.append((prior, old_answer, provider))
    state.last_answer = old_answer
    state.chat.approved = True
    state.chat.context = SourceContext(None, ("estoque.py",), "contagem_da_prateleira = 12")
    state.chat.excerpts = ("Resumo da feira",)
    original = deepcopy((state.chat, state.transcript, state.last_answer))
    first, second = "  Cais de âmbar  ", "Trem do poente"
    question = f'Explique "ação" 🌿. [confidencial]{first}[/confidencial] e [private]{second}[/private]?'
    public = 'Explique "ação" 🌿. <redacted> e <redacted>?'
    message = json.dumps({"role": "user", "content": public}, ensure_ascii=False, separators=(",", ":"))
    expected = (state.chat_settings().instructions + "\n" + message).encode("utf-8")
    answer = "Cotação das nuvens"
    consent = Mock(side_effect=[True, send])
    check_client = Mock(return_value=True)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(console_ui, "ask", lambda _: "2")
    monkeypatch.setattr(console_ui, "agreed", consent)
    monkeypatch.setattr(private_prompt, "read_hidden", lambda *_: question)
    monkeypatch.setattr(terminal, "client_present", check_client)
    revision = Mock(side_effect=AssertionError("unexpected Git access"))
    monkeypatch.setattr(GitScope, "revision", revision)

    def capture(prompt, selected, *args, **kwargs):
        assert consent.call_count == 2 and send and prompt_privacy.in_private_turn()
        assert input_bytes(prompt) == expected and selected == model
        if provider == "codex":
            assert args == (False,) and kwargs == {"execution": {}}
            return answer, None
        assert not args and kwargs == {"authorized": True, "retries": providers.claude_code.CHAT_RETRIES}
        return Reply(answer, execution={"reported_model": model})

    codex, claude = Mock(side_effect=capture), Mock(side_effect=capture)
    monkeypatch.setattr(providers.codex, "complete", codex)
    monkeypatch.setattr(providers.claude_code, "complete", claude)
    encrypted_profile.protect(profile, key)
    with encrypted_profile.unlock(profile, key):
        state.execute_command("/cofre", "", authorized=True)
        ids = [entry.id for entry in reversed(vault_store.entries(profile))]
        assert [vault_store.reveal(profile, ident) for ident in ids] == [first, second]
        receipts = ledger.recent_attempts(profile)

    assert consent.call_count == 2 and not prompt_privacy.in_private_turn()
    revision.assert_not_called()
    assert (state.chat, state.transcript, state.last_answer) == original
    assert codex.call_count == int(send and provider == "codex")
    assert claude.call_count == int(send and provider == "claude-code")
    view = capsys.readouterr()
    assert view.out.count(answer) == int(send)
    for marker in (key, first.strip(), second, prior, old_answer, "estoque.py", "contagem_da_prateleira",
                   "Resumo da feira", "Explique"):
        assert marker not in view.out + view.err
        assert marker not in repr(receipts)
    if not send:
        check_client.assert_not_called()
        assert not receipts
        return
    check_client.assert_called_once_with(provider)
    receipt, = receipts
    assert all(marker not in repr(receipt) for marker in (answer, *ids))
    assert receipt["kind"] == "conversation" and receipt["state"] == "completed" and receipt["receipt_seal"]
    assert receipt["provider"] == providers.get(provider).client and receipt["model"] == model
    assert receipt["commit"] is receipt["selection_id"] is receipt["audit_id"] is None
    assert receipt["provider_execution"]["prompt_bytes"] == len(expected)
