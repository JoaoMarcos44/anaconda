"""Confidential texts are stored only after an explicit local request and fresh consent."""
import json
from contextlib import closing
from copy import deepcopy
from unittest.mock import Mock

import pytest
from review_ledger.models import LedgerError
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import console_ui, encrypted_profile, private_prompt, prompt_privacy, providers, terminal, vault_store
from tests.field_oracle import data_key, read_field

KEY = "Palavras de teste do cofre 𐀀"
SECRET = "  Rascunho interno da reunião Ômega  "
PUBLIC = "Explique o projeto da semana."
TOKEN = "senha=demonstracao-cofre-81K"
DB = "review-ledger.sqlite3"


@pytest.fixture()
def vault(monkeypatch):
    from anaconda_harness import local_vault

    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    service = Mock(return_value=("Resposta sintética", None))
    monkeypatch.setattr(providers.codex, "complete", service)
    return local_vault, service


def _input(monkeypatch, actions, hidden=(), answers=()):
    reads = Mock(side_effect=hidden)
    consent = Mock(side_effect=answers)
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=actions))
    monkeypatch.setattr(console_ui, "agreed", consent)
    monkeypatch.setattr(private_prompt, "read_hidden", reads)
    return reads, consent


def _absent(profile, captured, *markers):
    for text in markers:
        assert text not in str(captured)
        for file in profile.rglob("*"):
            if file.is_file():
                assert text.encode("utf-8") not in file.read_bytes()


def test_plain_profile_or_redirection_cannot_start_text_entry(vault, tmp_path, monkeypatch):
    api, service = vault
    profile = tmp_path / "absent"
    reads, _ = _input(monkeypatch, ["1"], [SECRET], [True])
    state = terminal.Session(data_dir=profile)
    with pytest.raises((ValueError, LedgerError), match="encrypt-profile"):
        api.run(state)
    assert not profile.exists()
    encrypted_profile.protect(profile, KEY)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    with encrypted_profile.unlock(profile, KEY), pytest.raises(ValueError, match="terminal"):
        api.run(state)
    reads.assert_not_called()
    service.assert_not_called()


def test_standalone_text_has_both_layers_and_no_client_or_history(vault, tmp_path, monkeypatch, capsys):
    api, service = vault
    encrypted_profile.protect(tmp_path, KEY)
    state = terminal.Session(data_dir=tmp_path, last_answer="old")
    transcript = deepcopy(state.transcript)
    with encrypted_profile.unlock(tmp_path, KEY):
        reads, consent = _input(monkeypatch, ["1"], [SECRET], [True])
        api.run(state)
        reads.assert_called_once()
        consent.assert_called_once()
        stored, = vault_store.entries(tmp_path)
        assert vault_store.reveal(tmp_path, stored.id) == SECRET
        assert SECRET.strip() not in repr(stored)
        _input(monkeypatch, ["3"])
        api.run(state)
    service.assert_not_called()
    view = capsys.readouterr()
    assert stored.id in view.out
    assert state.transcript == transcript and state.last_answer == "old" and not state.chat.history
    _absent(tmp_path, view, KEY, SECRET.strip())
    with closing(driver.connect(str(tmp_path / DB))) as db:
        db.set_key(KEY.encode())
        row, = db.execute("SELECT id,created_at,payload FROM anaconda_vault").fetchall()
        assert SECRET.strip() not in str(row)
        assert row[0:2] == (stored.id, stored.created_at)
        _, key = data_key(db, KEY)
        assert read_field(key, row[2], "anaconda_vault.payload", (stored.id,)) == SECRET
    with pytest.raises(LedgerError) as error:
        vault_store.reveal(tmp_path, stored.id)
    assert error.value.code == "profile_locked"


@pytest.mark.parametrize("send", [True, False])
def test_only_tagged_text_is_saved_and_only_public_text_can_leave(vault, tmp_path, monkeypatch, capsys, send):
    api, service = vault
    encrypted_profile.protect(tmp_path, KEY)
    state = terminal.Session(data_dir=tmp_path, last_answer="público anterior")
    state.chat.history = [("anterior", "resposta")]
    question = f"{PUBLIC} [confidencial]{SECRET}[/confidencial] e [privado]{TOKEN}[/privado]"
    reads, confirm = _input(monkeypatch, ["2"], [question], [True, send])
    with encrypted_profile.unlock(tmp_path, KEY):
        api.run(state)
        ids = vault_store.entries(tmp_path)
        assert len(ids) == 2
        assert [vault_store.reveal(tmp_path, entry.id) for entry in reversed(ids)] == [SECRET, TOKEN]
    assert reads.call_count == 1 and confirm.call_count == 2
    assert state.chat.history == [("anterior", "resposta")] and state.last_answer == "público anterior"
    assert not state.transcript
    assert service.call_count == int(send)
    if send:
        outbound = str(service.call_args.args[0])
        assert json.loads(outbound.splitlines()[-1]) == {
            "role": "user", "content": f"{PUBLIC} {prompt_privacy.MASK} e {prompt_privacy.MASK}"}
        outbound += repr((service.call_args.args[1:], service.call_args.kwargs))
        assert all(value not in outbound for value in (SECRET.strip(), TOKEN, KEY, "anterior", *(item.id for item in ids)))
    _absent(tmp_path, capsys.readouterr(), KEY, SECRET.strip(), TOKEN, PUBLIC)
    with encrypted_profile.unlock(tmp_path, KEY):
        assert vault_store.entries(tmp_path) == ids


@pytest.mark.parametrize("invalid", [PUBLIC, PUBLIC + " [privado]incompleto",
                                     PUBLIC + " [confidencial]texto[/privado]",
                                     PUBLIC + " [privado] [/privado]",
                                     PUBLIC + " [privado]xyz-99[/privado] xyz-99",
                                     PUBLIC + " [privado]segredo[/privado] " + TOKEN])
def test_invalid_or_ambiguous_question_neither_writes_nor_sends(vault, tmp_path, monkeypatch, invalid):
    api, service = vault
    encrypted_profile.protect(tmp_path, KEY)
    before = (tmp_path / DB).read_bytes()
    _input(monkeypatch, ["2"], [invalid], [True, True])
    with encrypted_profile.unlock(tmp_path, KEY):
        with pytest.raises((ValueError, LedgerError)):
            api.run(terminal.Session(data_dir=tmp_path))
        assert not vault_store.entries(tmp_path)
    service.assert_not_called()
    assert before == (tmp_path / DB).read_bytes()


def test_store_display_and_removal_each_require_their_own_consent(vault, tmp_path, monkeypatch, capsys):
    api, service = vault
    state = terminal.Session(data_dir=tmp_path)
    encrypted_profile.protect(tmp_path, KEY)
    screen = Mock()
    monkeypatch.setattr(api, "_show", screen)
    with encrypted_profile.unlock(tmp_path, KEY):
        reads, _ = _input(monkeypatch, ["1"], [SECRET], [False])
        api.run(state)
        reads.assert_not_called()
        assert not vault_store.entries(tmp_path)
        ident, = vault_store.save(tmp_path, (SECRET,))
        for option in ("4", "5"):
            _input(monkeypatch, [option, "1"], answers=[False])
            api.run(state)
            assert vault_store.reveal(tmp_path, ident) == SECRET
        screen.assert_not_called()
        _input(monkeypatch, ["4", "1"], answers=[True])
        api.run(state)
        screen.assert_called_once_with(tmp_path, ident)
        _input(monkeypatch, ["5", "1"], answers=[True])
        api.run(state)
        assert not vault_store.entries(tmp_path)
    with encrypted_profile.unlock(tmp_path, KEY):
        with pytest.raises(LedgerError) as error:
            vault_store.reveal(tmp_path, ident)
        assert error.value.code == "vault_missing"
    service.assert_not_called()
    _absent(tmp_path, capsys.readouterr(), KEY, SECRET.strip())


@pytest.mark.parametrize("outside", ["REUNIÃO  ÔMEGA", "Reunia\u0303o O\u0302mega",
                                      "Reunião\u200b Ômega", "Ｒeunião Ômega", "reuniao omega"])
def test_equivalent_copy_cannot_be_saved_then_sent(vault, tmp_path, monkeypatch, outside, capsys):
    api, service = vault
    encrypted_profile.protect(tmp_path, KEY)
    _input(monkeypatch, ["2"], [f"Veja {outside}. [private]  Reunião Ômega  [/private]"], [True, True])
    with encrypted_profile.unlock(tmp_path, KEY):
        with pytest.raises(ValueError):
            api.run(terminal.Session(data_dir=tmp_path))
        assert not vault_store.entries(tmp_path)
    service.assert_not_called()
    _absent(tmp_path, capsys.readouterr(), KEY, "Reunião Ômega", outside)


@pytest.mark.parametrize("cancel", [EOFError, KeyboardInterrupt])
@pytest.mark.parametrize("when", ["entry", "save", "send"])
def test_interrupt_keeps_only_completed_writes_and_never_sends(vault, tmp_path, monkeypatch, when, cancel):
    api, service = vault
    encrypted_profile.protect(tmp_path, KEY)
    line = f"{PUBLIC} [privado]{SECRET}[/privado]"
    hidden = [cancel] if when == "entry" else [line]
    answers = [cancel] if when == "save" else [True, cancel]
    reads, _ = _input(monkeypatch, ["2"], hidden, answers)
    with encrypted_profile.unlock(tmp_path, KEY):
        with pytest.raises(cancel):
            api.run(terminal.Session(data_dir=tmp_path))
        entries = vault_store.entries(tmp_path)
        if when == "send":
            entry, = entries
            assert vault_store.reveal(tmp_path, entry.id) == SECRET
        else:
            assert not entries
        assert reads.call_count == int(when != "save")
    service.assert_not_called()


def test_a_terminal_that_loses_its_display_cannot_reveal(monkeypatch, vault, tmp_path):
    api, service = vault
    read = Mock(return_value=SECRET)
    monkeypatch.setattr(vault_store, "reveal", read)
    monkeypatch.setenv("TERM", "dumb")
    with pytest.raises(ValueError, match="terminal"):
        api._show(tmp_path, "a" * 32)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    with pytest.raises(ValueError, match="terminal"):
        api._show(tmp_path, "a" * 32)
    read.assert_not_called()
    service.assert_not_called()
