"""An encrypted profile must not leave a second writable history outside SQLCipher."""
from contextlib import closing
import os
import sqlite3

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import encrypted_profile, rsi
from anaconda_harness.ledger_store import _store

PHRASE = "Acentuação e espaços sintéticos!"
MARK = "sentinela-local-003bee5"


def test_encryption_guards_before_appending_or_reading_the_first_entry(tmp_path):
    encrypted_profile.protect(tmp_path, PHRASE)
    journal = rsi.journal_path(tmp_path)
    for operation in (lambda: rsi.record(tmp_path, "inicio", {"origem": MARK}), lambda: rsi.verify_journal(journal)):
        with pytest.raises(LedgerError) as error:
            operation()
        assert error.value.code == "profile_locked"
        assert not journal.exists()
    with encrypted_profile.unlock(tmp_path, PHRASE):
        assert rsi.verify_journal(journal) == 0
        rsi.record(tmp_path, "inicio", {"origem": MARK})
        assert rsi.verify_journal(journal) == 1
    assert not journal.exists()
    assert all(MARK.encode() not in item.read_bytes() for item in tmp_path.rglob("*") if item.is_file())


@pytest.mark.parametrize("bad", [b"\xff", b"{}\n", b"not valid JSON\n"])
def test_malformed_history_aborts_before_either_file_changes(tmp_path, bad):
    path = rsi.journal_path(tmp_path)
    rsi.record(tmp_path, "inicio", {"origem": MARK})
    with path.open("ab") as out:
        out.write(bad)
    store = _store(tmp_path)
    with store.connect():
        pass
    original = path.read_bytes(), store.path.read_bytes()
    with pytest.raises(LedgerError) as err:
        encrypted_profile.protect(tmp_path, PHRASE)
    assert err.value.code == "profile_journal"
    assert (path.read_bytes(), store.path.read_bytes()) == original
    assert not encrypted_profile.protected(tmp_path)
    assert not list(tmp_path.glob(".anaconda-encrypt-*"))


def test_migration_preserves_both_originals_on_interruption(tmp_path, monkeypatch):
    journal = rsi.journal_path(tmp_path)
    rsi.record(tmp_path, "inicio", {"origem": MARK})
    before = journal.read_bytes()

    def interrupt(source, target):
        assert MARK.encode() not in source.read_bytes()
        assert journal.read_bytes() == before
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        encrypted_profile.protect(tmp_path, PHRASE)
    assert not _store(tmp_path).path.exists()
    assert journal.read_bytes() == before
    assert not encrypted_profile.protected(tmp_path)
    assert rsi.verify_journal(journal) == 1


def test_interruption_immediately_after_swap_never_reverts_to_cleartext(tmp_path, monkeypatch):
    journal = rsi.journal_path(tmp_path)
    rsi.record(tmp_path, "inicio", {"origem": MARK})
    previous = journal.read_bytes()
    replace = os.replace

    def interrupted(source, target):
        replace(source, target)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupted)
        with pytest.raises(KeyboardInterrupt):
            encrypted_profile.protect(tmp_path, PHRASE)
    assert encrypted_profile.protected(tmp_path)
    assert journal.read_bytes() == previous
    with pytest.raises(LedgerError) as err:
        with encrypted_profile.unlock(tmp_path, PHRASE):
            pytest.fail("do not mix two histories")
    assert err.value.code == "profile_journal_pending"
    assert journal.read_bytes() == previous
    journal.rename(tmp_path / "user-backup")
    with encrypted_profile.unlock(tmp_path, PHRASE):
        assert rsi.verify_journal(journal) == 1
        with rsi.journal_stream(journal) as stream:
            assert "".join(stream).encode() == previous


def test_never_discard_a_concurrent_edit_to_the_journal(tmp_path, monkeypatch):
    journal = rsi.journal_path(tmp_path)
    rsi.record(tmp_path, "inicio", {"origem": MARK})
    before = journal.read_bytes()
    replace = os.replace

    def changed(source, target):
        replace(source, target)
        journal.write_bytes(before + b"concurrent edit\n")

    monkeypatch.setattr(os, "replace", changed)
    with pytest.raises(LedgerError) as err:
        encrypted_profile.protect(tmp_path, PHRASE)
    assert err.value.code == "profile_journal_pending"
    assert encrypted_profile.protected(tmp_path)
    assert journal.read_bytes() == before + b"concurrent edit\n"


def test_encrypted_history_still_requires_an_intact_chain(tmp_path):
    encrypted_profile.protect(tmp_path, PHRASE)
    with encrypted_profile.unlock(tmp_path, PHRASE):
        rsi.record(tmp_path, "inicio", {"origem": MARK})
        rsi.record(tmp_path, "fim", {"parada": "max_ciclos"})
        with _store(tmp_path).connect() as db:
            db.execute("UPDATE anaconda_encrypted_journal SET line='{}' WHERE seq=0")
        with pytest.raises(rsi.IntegrityViolation, match="entrada 0"):
            rsi.verify_journal(rsi.journal_path(tmp_path))
        with pytest.raises(rsi.IntegrityViolation, match="entrada 0"):
            rsi.record(tmp_path, "fim", {})
        with _store(tmp_path).read_only() as db:
            assert db.execute("SELECT count(*) FROM anaconda_encrypted_journal").fetchone()[0] == 2
    assert not rsi.journal_path(tmp_path).exists()


def test_busy_plain_database_keeps_existing_journal_and_source(tmp_path):
    rsi.record(tmp_path, "inicio", {"origem": MARK})
    store = _store(tmp_path)
    with store.connect():
        pass
    journal = rsi.journal_path(tmp_path)
    original = journal.read_bytes(), store.path.read_bytes()
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("BEGIN EXCLUSIVE")
        with pytest.raises(LedgerError) as err:
            encrypted_profile.protect(tmp_path, PHRASE)
        assert err.value.code == "storage_busy"
        db.rollback()
    assert (journal.read_bytes(), store.path.read_bytes()) == original
    assert not encrypted_profile.protected(tmp_path)
