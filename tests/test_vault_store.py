"""Synthetic local text only. Exercise both real encryption layers and the public vault API."""
from contextlib import closing, contextmanager
from dataclasses import FrozenInstanceError, fields
from datetime import datetime, timezone
import re
from uuid import uuid4

import pytest
from review_ledger.models import LedgerError
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import encrypted_profile, vault_store as vault
from anaconda_harness.ledger_store import _store
from anaconda_harness.locking import audit_lock
from tests.field_oracle import data_key, read_field


_DATABASE = "review-ledger.sqlite3"
_MARKER = "amostra-ficticia-" + uuid4().hex
_UNKNOWN = "0" * 32


@pytest.fixture
def protected(tmp_path):
    profile, password = tmp_path / "Histórico #3", uuid4().hex
    encrypted_profile.protect(profile, password)
    return profile, password


@contextmanager
def _outer(profile, password):
    with closing(driver.connect(str(profile / _DATABASE), isolation_level=None)) as db:
        db.set_key(password.encode())
        yield db


def _refused(code, action, *args):
    with pytest.raises(LedgerError) as error:
        action(*args)
    assert error.value.code == code
    safe = _MARKER not in repr(error.value) and _MARKER not in repr(error.value.hints)
    assert safe


def _all_refused(profile, code):
    _refused(code, vault.require, profile)
    _refused(code, vault.save, profile, (_MARKER,))
    _refused(code, vault.entries, profile)
    _refused(code, vault.reveal, profile, _UNKNOWN)
    _refused(code, vault.remove, profile, _UNKNOWN)


def test_never_initialize_or_write_an_unprotected_profile(tmp_path):
    profile = tmp_path / "ordinary"
    _all_refused(profile, "vault_required")
    assert not profile.exists()
    with _store(profile).connect():
        pass
    before = {p.name: p.read_bytes() for p in profile.iterdir() if p.is_file()}
    assert before[_DATABASE].startswith(b"SQLite format 3\0")
    _all_refused(profile, "vault_required")
    assert {p.name: p.read_bytes() for p in profile.iterdir() if p.is_file()} == before


def test_session_is_required_and_bound_to_one_profile_even_with_the_same_password(protected, tmp_path):
    profile, password = protected
    other = tmp_path / "other"
    encrypted_profile.protect(other, password)
    _all_refused(profile, "profile_locked")
    with encrypted_profile.unlock(profile, password):
        _all_refused(other, "profile_locked")
        ident, = vault.save(profile, (_MARKER,))
    _all_refused(profile, "profile_locked")
    with encrypted_profile.unlock(other, password):
        assert vault.entries(other) == ()
        for operation in vault.reveal, vault.remove:
            _refused("vault_missing", operation, other, ident)
        _refused("profile_locked", vault.reveal, profile, ident)
    with encrypted_profile.unlock(profile, password):
        assert vault.reveal(profile, ident) == _MARKER


def test_validation_precedes_creation_and_counts_utf8_across_the_whole_batch(protected):
    profile, password = protected
    prefix = "á" * 32766
    with encrypted_profile.unlock(profile, password):
        assert vault.require(profile) is None
        assert vault.entries(profile) == ()
        for operation in vault.reveal, vault.remove:
            _refused("vault_missing", operation, profile, _UNKNOWN)
        for invalid in (_MARKER, (), None, b"bytes", (_MARKER, None), (_MARKER, ""),
                        (" \t\r\n",), (_MARKER + "\0",), (_MARKER + "\ud800",),
                        ("界" * 21846,), (prefix, "🧪", "x")):
            _refused("vault_text", vault.save, profile, invalid)
        with _outer(profile, password) as db:
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='anaconda_vault'").fetchall()
        exact = (prefix, "🧪")
        assert sum(len(item.encode()) for item in exact) == 65536
        ids = vault.save(profile, exact)
        assert tuple(vault.reveal(profile, ident) for ident in ids) == exact


def test_metadata_only_listing_exact_reopening_and_deletion(protected, capfd, caplog):
    profile, password = protected
    originals = ("  " + _MARKER + "\r\n  café 👩🏾‍🔬\n", _MARKER, _MARKER)
    with encrypted_profile.unlock(profile, password):
        ids = vault.save(profile, originals[:2]) + vault.save(profile, originals[2:])
        assert type(ids) is tuple and len(set(ids)) == len(originals)
        assert all(re.fullmatch("[0-9a-f]{32}", ident) for ident in ids)
        listing = vault.entries(profile)
        assert type(listing) is tuple and tuple(row.id for row in listing) == ids[::-1]
        assert all(type(row) is vault.Entry for row in listing)
        assert [f.name for f in fields(vault.Entry)] == ["id", "created_at"]
        assert all(datetime.fromisoformat(row.created_at).tzinfo == timezone.utc for row in listing)
        with pytest.raises(FrozenInstanceError):
            listing[0].id = _UNKNOWN
        assert _MARKER not in repr(listing)

    assert not (profile / _DATABASE).read_bytes().startswith(b"SQLite format 3\0")
    for path in profile.rglob("*"):
        if path.is_file():
            confidential = _MARKER.encode() not in path.read_bytes()
            assert confidential
    with _outer(profile, password) as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(anaconda_vault)")]
        assert columns == ["id", "created_at", "payload"]
        rows = db.execute("SELECT id,created_at,payload FROM anaconda_vault ORDER BY rowid DESC").fetchall()
        assert [(ident, date) for ident, date, _ in rows] == [(row.id, row.created_at) for row in listing]
        assert len({value for _, _, value in rows}) == len(originals)
        _, key = data_key(db, password)
        for (ident, _, value), expected in zip(rows, reversed(originals), strict=True):
            opaque = value.startswith("ACF1:") and _MARKER not in value
            assert opaque
            exact = read_field(key, value, "anaconda_vault.payload", (ident,)) == expected
            assert exact
    with encrypted_profile.unlock(profile, password):
        assert vault.entries(profile) == listing
        exact = tuple(vault.reveal(profile, ident) for ident in ids) == originals
        assert exact
        assert vault.remove(profile, ids[1]) is None
    with encrypted_profile.unlock(profile, password):
        for operation in vault.reveal, vault.remove:
            _refused("vault_missing", operation, profile, ids[1])
        assert vault.entries(profile) == (listing[0], listing[2])
        assert vault.reveal(profile, ids[2]) == originals[2]
    out, err = capfd.readouterr()
    assert not out and not err and _MARKER not in caplog.text


def test_only_complete_lowercase_ids_can_select_or_remove_a_record(protected):
    profile, password = protected
    with encrypted_profile.unlock(profile, password):
        ident, = vault.save(profile, (_MARKER,))
        for value in (ident[:31], ident + "0", ident + "\n", "A" * 32, "g" * 32, None, _MARKER):
            for operation in vault.reveal, vault.remove:
                _refused("vault_id", operation, profile, value)
        assert vault.reveal(profile, ident) == _MARKER


def test_writer_lock_and_failed_second_insert_leave_the_existing_entry_unchanged(protected):
    profile, password = protected
    with encrypted_profile.unlock(profile, password):
        old, = vault.save(profile, (_MARKER,))
        with audit_lock(profile):
            with pytest.raises(ValueError):
                vault.save(profile, (_MARKER,))
            with pytest.raises(ValueError):
                vault.remove(profile, old)
        with _outer(profile, password) as db:
            db.execute("""CREATE TRIGGER fixture_capacity BEFORE INSERT ON anaconda_vault
                          WHEN (SELECT count(*) FROM anaconda_vault) = 2
                          BEGIN SELECT RAISE(ABORT, 'fixture capacity reached'); END""")
        _refused("integrity_conflict", vault.save, profile, (_MARKER, _MARKER))
    with encrypted_profile.unlock(profile, password):
        row, = vault.entries(profile)
        assert row.id == old and vault.reveal(profile, old) == _MARKER
        new, = vault.save(profile, (_MARKER,))
        assert [row.id for row in vault.entries(profile)] == [new, old]


def test_referenced_payload_is_bound_to_its_own_id_and_listing_does_not_open_it(protected):
    profile, password = protected
    with encrypted_profile.unlock(profile, password):
        first, second = vault.save(profile, (_MARKER, "outro lote"))
        expected = vault.entries(profile)
    with _outer(profile, password) as db:
        db.execute("UPDATE anaconda_vault SET payload=(SELECT payload FROM anaconda_vault WHERE id=?) WHERE id=?",
                   (first, second))
    with encrypted_profile.unlock(profile, password):
        assert vault.entries(profile) == expected
        _refused("profile_record", vault.reveal, profile, second)
        assert vault.reveal(profile, first) == _MARKER


def test_malformed_saved_metadata_cannot_be_returned_in_a_listing(protected):
    profile, password = protected
    with encrypted_profile.unlock(profile, password):
        vault.save(profile, (_MARKER,))
        with _outer(profile, password) as db:
            db.execute("UPDATE anaconda_vault SET created_at=?", (_MARKER,))
        _refused("vault_record", vault.entries, profile)


def test_preflight_refuses_a_profile_that_has_not_been_rebound_after_a_move(protected):
    profile, password = protected
    moved = profile.rename(profile.with_name("other"))
    with encrypted_profile.unlock(moved, password):
        _all_refused(moved, "profile_mismatch")
    with _outer(moved, password) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='anaconda_vault'").fetchall()


def test_preflight_refuses_a_session_that_has_lost_its_key_record(protected):
    profile, password = protected
    with encrypted_profile.unlock(profile, password):
        assert vault.require(profile) is None
        with _outer(profile, password) as db:
            db.execute("DELETE FROM anaconda_field_keys")
        _all_refused(profile, "profile_record")
    with _outer(profile, password) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='anaconda_vault'").fetchall()
