"""Upgrade a real SQLCipher-only database without changing the passphrase or dropping the journal."""
from contextlib import closing
import os

import pytest
from review_ledger.models import LedgerError
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import cli, console_ui, encrypted_profile, ledger_store, profile_cli, rsi
from tests.field_oracle import data_key, read_field

ORIGINAL = "Senha de teste de antes da segunda camada"
MARKER = ".anaconda-sqlcipher"
LEGACY = b"ANACONDA SQLCipher 4\n"


def legacy_profile(tmp_path):
    directory = tmp_path / "Loja antiga"
    directory.mkdir()
    store = ledger_store._store(directory)
    rsi.record(directory, "inicio", {"nota": "item interno no diário de teste"})
    log = rsi.journal_path(directory)
    line = log.read_bytes().decode()
    with closing(driver.connect(str(store.path), isolation_level=None)) as db:
        db.set_key(ORIGINAL.encode())
        store._initialize(db)
        db.execute("CREATE TABLE anaconda_encrypted_journal(seq INTEGER PRIMARY KEY, line TEXT NOT NULL)")
        db.execute("INSERT INTO anaconda_encrypted_journal VALUES (0,?)", (line,))
        assert db.execute("PRAGMA cipher_integrity_check").fetchall() == []
    log.unlink()
    (directory / MARKER).write_bytes(LEGACY)
    return directory, store.path, line


def test_previous_layer_needs_explicit_upgrade_with_current_password(tmp_path, capsys, monkeypatch):
    profile, database, line = legacy_profile(tmp_path)
    prior = database.read_bytes()
    assert encrypted_profile.protected(profile)
    with pytest.raises(LedgerError) as err:
        with encrypted_profile.unlock(profile, ORIGINAL):
            pytest.fail("a single layer is not enough")
    assert err.value.code == "profile_upgrade"
    with pytest.raises(LedgerError) as err:
        encrypted_profile.protect(profile, ORIGINAL + "different")
    assert err.value.code == "profile_authentication"
    assert database.read_bytes() == prior
    assert (profile / MARKER).read_bytes() == LEGACY
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "agreed", lambda *_: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    attempts = []
    monkeypatch.setattr(profile_cli, "_password", lambda prompt: attempts.append(prompt) or ORIGINAL)
    assert cli.main(["--encrypt-profile", "--ledger-dir", str(profile)]) == 0
    output = capsys.readouterr()
    assert len(attempts) == 1 and "Current" in attempts[0]
    assert ORIGINAL not in str(output) and output.err == ""
    assert (profile / MARKER).read_bytes() != LEGACY
    assert database.read_bytes() != prior
    with closing(driver.connect(str(database))) as db:
        db.set_key(ORIGINAL.encode())
        _, key = data_key(db, ORIGINAL)
        value = db.execute("SELECT line FROM anaconda_encrypted_journal").fetchone()[0]
        assert "item interno" not in value
        assert read_field(key, value, "anaconda_encrypted_journal.line", (0,)) == line
    with encrypted_profile.unlock(profile, ORIGINAL):
        assert rsi.verify_journal(rsi.journal_path(profile)) == 1
        rsi.record(profile, "fim", {})
        assert rsi.verify_journal(rsi.journal_path(profile)) == 2


@pytest.mark.parametrize("before", [True, False])
def test_interrupted_upgrade_can_resume_without_double_encryption(tmp_path, before, monkeypatch):
    profile, database, expected = legacy_profile(tmp_path)
    prior = database.read_bytes()
    actual = os.replace

    def stop(source, destination):
        if destination == database:
            if not before:
                actual(source, destination)
            raise KeyboardInterrupt
        actual(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", stop)
        with pytest.raises(KeyboardInterrupt):
            encrypted_profile.protect(profile, ORIGINAL)
    assert (database.read_bytes() == prior) is before
    assert not list(profile.glob(".anaconda-encrypt-*"))
    encrypted_profile.protect(profile, ORIGINAL)
    with encrypted_profile.unlock(profile, ORIGINAL):
        with rsi.journal_stream(rsi.journal_path(profile)) as entries:
            assert list(entries) == [expected]
    assert not rsi.journal_path(profile).exists()
