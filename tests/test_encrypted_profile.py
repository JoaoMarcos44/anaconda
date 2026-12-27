"""Profile protection uses real SQLCipher files and the production Ledger APIs."""
from contextlib import closing
from contextvars import copy_context
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest
from review_ledger.models import LedgerError

from anaconda_harness.ledger_store import _store
from tests.field_oracle import data_key, read_field
from anaconda_harness.policy import policy_for, set_policy

PASSPHRASE = "Frase fictícia 𐀀 com 'aspas' e espaços"
CONTROL = "pasta-com-marcador-ficticio-73a9"
HEADER = b"SQLite format 3\0"


@pytest.fixture
def crypto(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    from anaconda_harness import encrypted_profile
    return encrypted_profile


def plain(profile, root):
    policy = set_policy(profile, root, [], [CONTROL], False)
    path = _store(profile).path
    assert path.read_bytes().startswith(HEADER)
    assert CONTROL.encode() in path.read_bytes()
    return path, policy


def private_bytes(profile):
    for item in profile.rglob("*"):
        if item.is_file():
            raw = item.read_bytes()
            assert PASSPHRASE.encode() not in raw
            assert CONTROL.encode() not in raw
            assert HEADER not in raw


@pytest.mark.parametrize("existing", [True, False])
def test_native_encryption_and_independent_authenticated_reads(crypto, tmp_path, existing):
    from sqlcipher3 import dbapi2 as driver

    profile = tmp_path / "acervo à parte #2"
    path = _store(profile).path
    if existing:
        _, expected = plain(profile, tmp_path)
    assert not crypto.protected(profile)
    crypto.protect(profile, PASSPHRASE)
    assert crypto.protected(profile)
    assert path.stat().st_size > 4096
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    private_bytes(profile)
    with closing(sqlite3.connect(path)) as opaque, pytest.raises(sqlite3.DatabaseError, match="not a database"):
        opaque.execute("SELECT count(*) FROM sqlite_master").fetchall()
    with crypto.unlock(profile, PASSPHRASE):
        if existing:
            assert policy_for(profile, tmp_path) == expected
        else:
            expected = set_policy(profile, tmp_path, [], [CONTROL], False)
        with _store(profile).connect() as db:
            assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
            assert db.execute("PRAGMA temp_store").fetchone()[0] == 2
            assert db.execute("PRAGMA cipher_memory_security").fetchone()[0] == "1"
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM anaconda_scope_policy")
            assert path.with_name(path.name + "-journal").stat().st_size > 512
            private_bytes(profile)
            db.rollback()
    with closing(driver.connect(str(path))) as db:
        db.set_key(PASSPHRASE.encode())
        assert db.execute("PRAGMA cipher").fetchone() == ("AES-256-CBC",)
        assert db.execute("PRAGMA cipher_use_hmac").fetchone() == ("1",)
        assert db.execute("PRAGMA cipher_hmac_algorithm").fetchone() == ("HMAC_SHA512",)
        assert db.execute("PRAGMA cipher_kdf_algorithm").fetchone() == ("PBKDF2_HMAC_SHA512",)
        assert int(db.execute("PRAGMA kdf_iter").fetchone()[0]) >= 256000
        assert db.execute("PRAGMA cipher_integrity_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert CONTROL not in str(db.execute("SELECT * FROM anaconda_scope_policy").fetchall())
        denial, = db.execute("SELECT deny_json FROM anaconda_scope_policy").fetchone()
        _, key = data_key(db, PASSPHRASE)
        assert json.loads(read_field(key, denial, "anaconda_scope_policy.deny_json", ())) == [CONTROL]
    with crypto.unlock(profile, PASSPHRASE):
        assert policy_for(profile, tmp_path) == expected
    private_bytes(profile)


@pytest.mark.parametrize("value", ["", "12345678901234", "a" * 15 + "\0b", "x'" + "a" * 64 + "'"])
def test_invalid_new_passphrase_makes_no_files(crypto, tmp_path, value):
    profile = tmp_path / "absent"
    with pytest.raises(LedgerError) as failure:
        crypto.protect(profile, value)
    assert failure.value.code == "profile_passphrase"
    assert not profile.exists()


def test_relock_copied_context_exit_and_wrong_key(crypto, tmp_path, capfd):
    profile = tmp_path / "history"
    path, expected = plain(profile, tmp_path)
    crypto.protect(profile, PASSPHRASE)
    snapshot = path.read_bytes()
    with pytest.raises(LedgerError) as wrong:
        with crypto.unlock(profile, PASSPHRASE + "wrong"):
            pytest.fail("incorrect passphrase accepted")
    assert wrong.value.code == "profile_authentication"
    assert PASSPHRASE not in str(wrong.value)
    assert capfd.readouterr() == ("", "")
    with pytest.raises(KeyboardInterrupt):
        with crypto.unlock(profile, PASSPHRASE):
            context = copy_context()
            assert policy_for(profile, tmp_path) == expected
            raise KeyboardInterrupt
    for action in (
        lambda: policy_for(profile, tmp_path),
        lambda: context.run(policy_for, profile, tmp_path),
        lambda: set_policy(profile, tmp_path, [], [], True),
    ):
        with pytest.raises(LedgerError) as locked:
            action()
        assert locked.value.code == "profile_locked"
    assert path.read_bytes() == snapshot


def test_session_is_local_to_one_profile(crypto, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for profile in first, second:
        crypto.protect(profile, PASSPHRASE)
    with crypto.unlock(first, PASSPHRASE):
        with pytest.raises(LedgerError) as locked:
            policy_for(second, tmp_path)
        assert locked.value.code == "profile_locked"
        with crypto.unlock(second, PASSPHRASE):
            set_policy(second, tmp_path, [], [CONTROL], False)
        set_policy(first, tmp_path, [], [CONTROL], False)
    private_bytes(tmp_path)


def test_driver_unavailable_never_reinitializes(crypto, tmp_path, monkeypatch):
    profile = tmp_path / "history"
    path, _ = plain(profile, tmp_path)
    crypto.protect(profile, PASSPHRASE)
    snapshot = path.read_bytes()
    monkeypatch.setitem(sys.modules, "sqlcipher3", None)
    with pytest.raises(LedgerError) as err:
        with crypto.unlock(profile, PASSPHRASE):
            pytest.fail("missing native driver")
    assert err.value.code == "profile_driver"
    assert path.read_bytes() == snapshot


def test_authentication_covers_non_header_pages(crypto, tmp_path):
    profile = tmp_path / "history"
    path, _ = plain(profile, tmp_path)
    crypto.protect(profile, PASSPHRASE)
    data = bytearray(path.read_bytes())
    data[4113] ^= 1
    path.write_bytes(data)
    with pytest.raises(LedgerError) as err:
        with crypto.unlock(profile, PASSPHRASE):
            pytest.fail("a damaged page was accepted")
    assert err.value.code == "profile_authentication"
    assert path.read_bytes() == data


def test_missing_protected_database_cannot_reset_policy(crypto, tmp_path):
    profile = tmp_path / "history"
    path, _ = plain(profile, tmp_path)
    crypto.protect(profile, PASSPHRASE)
    path.unlink()
    for action in (
        lambda: policy_for(profile, tmp_path),
        lambda: set_policy(profile, tmp_path, [], [], True),
        lambda: crypto.protect(profile, PASSPHRASE),
    ):
        with pytest.raises(LedgerError) as err:
            action()
        assert err.value.code == "profile_incomplete"
        assert not path.exists()


def test_migration_refuses_foreign_or_already_encrypted_history(crypto, tmp_path):
    profile, copy = tmp_path / "original", tmp_path / "other"
    path, _ = plain(profile, tmp_path)
    shutil.copytree(profile, copy)
    with pytest.raises(LedgerError) as mismatch:
        crypto.protect(copy, PASSPHRASE)
    assert mismatch.value.code == "profile_mismatch"
    assert (copy / path.name).read_bytes() == path.read_bytes()
    crypto.protect(profile, PASSPHRASE)
    before = path.read_bytes()
    with pytest.raises(LedgerError) as err:
        crypto.protect(profile, PASSPHRASE + "new")
    assert err.value.code == "profile_encrypted"
    assert path.read_bytes() == before


@pytest.mark.parametrize("sidecar", ["-wal", "-shm", "-journal"])
def test_unresolved_sqlite_sidecars_are_preserved(crypto, tmp_path, sidecar):
    profile = tmp_path / "history"
    path, _ = plain(profile, tmp_path)
    previous = path.read_bytes()
    pending = path.with_name(path.name + sidecar)
    pending.write_bytes(b"pending")
    with pytest.raises(LedgerError) as failure:
        crypto.protect(profile, PASSPHRASE)
    assert failure.value.code == "profile_busy"
    assert pending.read_bytes() == b"pending"
    assert previous == path.read_bytes()
    assert not crypto.protected(profile)


def test_aborted_swap_keeps_original_usable_and_removes_temporary(crypto, tmp_path, monkeypatch):
    profile = tmp_path / "history"
    path, expected = plain(profile, tmp_path)
    previous = path.read_bytes()
    initial = set(profile.iterdir())
    calls = []

    def abort(src, dst):
        assert Path(dst) == path
        assert Path(src).parent == profile
        assert CONTROL.encode() not in Path(src).read_bytes()
        calls.append(dst)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", abort)
    with pytest.raises(KeyboardInterrupt):
        crypto.protect(profile, PASSPHRASE)
    assert calls == [path]
    assert set(profile.iterdir()) - initial <= {profile / ".anaconda.lock"}
    assert not crypto.protected(profile)
    assert path.read_bytes() == previous
    assert policy_for(profile, tmp_path) == expected
