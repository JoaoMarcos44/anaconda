"""Interrupted conversions, filesystem identities and protected CLI reads."""
import os
import subprocess

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import cli, console_ui, encrypted_profile, ledger_store, profile_cli, rsi

KEY = "Somente testes locais ıΩ🙂"
MARKER = ".anaconda-sqlcipher"
DB = "review-ledger.sqlite3"


@pytest.mark.parametrize("count", [1, 2])
def test_human_status_identifies_the_database_that_was_read(tmp_path, count, monkeypatch, capsys):
    for i in range(count):
        rsi.record(tmp_path, "inicio", {"check": i})
    encrypted_profile.protect(tmp_path, KEY)
    monkeypatch.setattr(profile_cli, "_password", lambda _: KEY)
    assert cli.main(["rsi", "status", "--ledger-dir", str(tmp_path)]) == 0
    out, err = capsys.readouterr()
    assert DB in out and "diario.jsonl" not in out
    assert err == "" and KEY not in out


@pytest.mark.parametrize("empty", [False, True])
def test_missing_marker_does_not_start_a_new_jsonl_journal(tmp_path, empty):
    if not empty:
        rsi.record(tmp_path, "inicio", {"origem": "original"})
    encrypted_profile.protect(tmp_path, KEY)
    database = tmp_path / DB
    state = database.read_bytes()
    (tmp_path / MARKER).unlink()
    for action in (
        lambda: rsi.record(tmp_path, "fim", {}),
        lambda: rsi.verify_journal(rsi.journal_path(tmp_path)),
    ):
        with pytest.raises(LedgerError) as failed:
            action()
        assert failed.value.code == "profile_incomplete"
        assert not rsi.journal_path(tmp_path).exists()
        assert database.read_bytes() == state


def test_interruption_between_marker_and_database_can_only_resume_explicitly(tmp_path, monkeypatch, capsys):
    store = ledger_store._store(tmp_path)
    with store.connect() as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
    rsi.record(tmp_path, "inicio", {"origem": "original"})
    original = store.path.read_bytes()
    markers = []

    def interrupt(source, destination):
        markers.append((tmp_path / MARKER).read_bytes())
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(os, "replace", interrupt)
        with pytest.raises(KeyboardInterrupt):
            encrypted_profile.protect(tmp_path, KEY)
    # Reproduce the on-disk state of a terminated process that could not run finally.
    (tmp_path / MARKER).write_bytes(markers[0])
    with pytest.raises(LedgerError) as blocked:
        with store.connect():
            pytest.fail("interrupted migration opened the plaintext database for writing")
    assert blocked.value.code == "profile_locked"
    assert original == store.path.read_bytes()
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(console_ui, "agreed", lambda *_: True)
    prompts = []
    monkeypatch.setattr(profile_cli, "_password", lambda msg: prompts.append(msg) or KEY)
    assert cli.main(["--encrypt-profile", "--ledger-dir", str(tmp_path)]) == 0
    assert len(prompts) == 2
    assert KEY not in str(capsys.readouterr())
    assert not store.path.read_bytes().startswith(b"SQLite")
    with encrypted_profile.unlock(tmp_path, KEY):
        assert rsi.verify_journal(rsi.journal_path(tmp_path)) == 1
        with store.read_only() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == version


@pytest.mark.parametrize("name", [DB, MARKER])
def test_marker_and_database_must_remain_single_regular_files(tmp_path, name):
    profile = tmp_path / "main"
    encrypted_profile.protect(profile, KEY)
    path = profile / name
    os.link(path, tmp_path / "second")
    with pytest.raises(LedgerError) as err:
        with encrypted_profile.unlock(profile, KEY):
            pytest.fail("protected files with multiple links must be refused")
    assert err.value.code == "profile_incomplete"
    assert path.read_bytes() == (tmp_path / "second").read_bytes()


def test_losing_both_files_while_open_cannot_turn_off_encryption(tmp_path):
    encrypted_profile.protect(tmp_path, KEY)
    store = ledger_store._store(tmp_path)
    with encrypted_profile.unlock(tmp_path, KEY):
        for name in (MARKER, DB):
            (tmp_path / name).unlink()
        with pytest.raises(LedgerError) as err:
            with store.connect():
                pytest.fail("the missing profile must not be replaced")
        assert err.value.code == "profile_incomplete"
    assert not (tmp_path / DB).exists()


def test_a_different_process_identity_must_unlock_again(tmp_path, monkeypatch):
    encrypted_profile.protect(tmp_path, KEY)
    profile = ledger_store._store(tmp_path)
    with encrypted_profile.unlock(tmp_path, KEY):
        pid = os.getpid()
        with monkeypatch.context() as patch:
            patch.setattr(os, "getpid", lambda: pid + 1)
            with pytest.raises(LedgerError) as err:
                with profile.read_only():
                    pytest.fail("a child process inherited the session")
            assert err.value.code == "profile_locked"
        with profile.read_only() as db:
            assert db.execute("PRAGMA query_only").fetchone()[0] == 1


def test_profile_copy_uses_a_distinct_salt_for_the_same_password(tmp_path):
    # Both histories are made on the same path, using the very same input database.
    profile = tmp_path / "profile"
    with ledger_store._store(profile).connect():
        pass
    path = profile / DB
    original = path.read_bytes()
    encrypted_profile.protect(profile, KEY)
    first = path.read_bytes()
    path.rename(tmp_path / "saved")
    (profile / MARKER).unlink()
    path.write_bytes(original)
    encrypted_profile.protect(profile, KEY)
    assert first[:16] != path.read_bytes()[:16]
    assert (tmp_path / "saved").read_bytes() == first


@pytest.mark.parametrize("part", ["database", "journal"])
def test_refuse_a_hardlinked_original_without_changing_any_bytes(tmp_path, part):
    profile = tmp_path / "profile"
    store = ledger_store._store(profile)
    with store.connect():
        pass
    rsi.record(profile, "inicio", {"origem": "original"})
    journal = rsi.journal_path(profile)
    path = store.path if part == "database" else journal
    previous = store.path.read_bytes(), journal.read_bytes()
    other = tmp_path / "other"
    os.link(path, other)
    with pytest.raises(LedgerError) as err:
        encrypted_profile.protect(profile, KEY)
    assert err.value.code == ("profile_conversion" if part == "database" else "profile_journal")
    assert (store.path.read_bytes(), journal.read_bytes()) == previous
    assert other.read_bytes() == path.read_bytes()
    assert not encrypted_profile.protected(profile)


def test_system_alias_above_the_selected_profile_remains_usable(tmp_path):
    parent = tmp_path / "real"
    parent.mkdir()
    alias = tmp_path / "alias"
    if os.name == "nt":
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(alias), str(parent)], check=True, timeout=15)
    else:
        alias.symlink_to(parent, target_is_directory=True)
    profile = alias / "project" / ".anaconda"
    rsi.record(profile, "inicio", {"origem": "original"})
    encrypted_profile.protect(profile, KEY)
    with encrypted_profile.unlock(profile, KEY):
        assert rsi.verify_journal(rsi.journal_path(profile)) == 1
        assert rsi.verify_journal(rsi.journal_path(profile.resolve())) == 1
        assert not rsi.journal_path(profile).exists()
    assert encrypted_profile.protected(profile.resolve())
