"""Convert historical profiles without inventing sealed receipts or replacing unsupported formats."""
from contextlib import closing
from importlib.resources import files
import sqlite3
from uuid import uuid4

import pytest
from review_ledger.models import LedgerError
from review_ledger.storage import MIGRATIONS, SCHEMA_VERSION
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import encrypted_profile, ledger, ledger_schema, policy, rsi
from anaconda_harness.ledger_store import profile_key


DB = "review-ledger.sqlite3"


def _history(tmp_path, version):
    """Build from published SQLite migrations, before per-component version tracking."""
    data, repo = tmp_path / "Histórico anterior", tmp_path / "loja"
    data.mkdir()
    repo.mkdir()
    migrations = files("review_ledger").joinpath("migrations")
    with closing(sqlite3.connect(data / DB)) as db, db:
        for name in MIGRATIONS[:version]:
            db.executescript(migrations.joinpath(name).read_text(encoding="utf-8"))
        db.execute("INSERT INTO ledger_meta VALUES ('profile_key', ?)", (profile_key(str(data.resolve())),))
        db.execute(f"PRAGMA user_version={version}")
        db.execute(ledger_schema.MIGRATIONS["policy"][0])
        db.execute("INSERT INTO anaconda_scope_policy VALUES (?, ?, ?, ?)",
                   (policy.repository_key(str(repo.resolve())), '["src","ações"]', '["src/old"]', 0))
        for step in ledger_schema.MIGRATIONS["audits"][:3]:
            db.execute(step)
        for index, state in enumerate(("failed", "interrupted", "started")):
            started = f"2024-01-01T00:0{index}:00Z"
            finished = None if state == "started" else f"2024-01-01T00:0{index}:10Z"
            db.execute("INSERT INTO anaconda_attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                       (f"attempt_{index}", "b" * 64, "c" * 40, "fixture", "example", started, finished, state))
        if version == 3:
            db.execute(ledger_schema.MIGRATIONS["audits"][3])
            db.execute("INSERT INTO anaconda_provider_receipts VALUES (?, ?, ?, ?)",
                       ("attempt_0", "attempt_0", "2024-01-01T00:00:00Z", '{"provider_execution":{"elapsed_ms":73}}'))
    return data, repo


def _native_version(data, password):
    with closing(driver.connect((data / DB).as_uri() + "?mode=ro", uri=True)) as db:
        db.set_key(password.encode("utf-8"))
        return db.execute("PRAGMA user_version").fetchone()[0]


@pytest.mark.parametrize("version", [1, 2, 3])
def test_prior_attempts_and_policy_survive_conversion_and_the_first_new_receipt(tmp_path, version):
    data, repo = _history(tmp_path, version)
    attempts = ledger.recent_attempts(data)
    assert [row["state"] for row in attempts] == ["started", "interrupted", "failed"]
    assert all(row["receipt_integrity"]["status"] == "unsealed" for row in attempts)
    if version == 3:
        assert attempts[-1]["provider_execution"] == {"elapsed_ms": 73}
    expected = policy.policy_for(data, repo)
    assert expected.configured and expected.includes("ações/a.py") and not expected.allow_send
    assert not expected.includes("src/old/a.py") and not expected.includes("tests/a.py")

    password = uuid4().hex
    encrypted_profile.protect(data, password)
    assert encrypted_profile.protected(data)
    with encrypted_profile.unlock(data, password):
        assert ledger.recent_attempts(data) == attempts
        assert policy.policy_for(data, repo) == expected
    assert _native_version(data, password) == version

    with encrypted_profile.unlock(data, password):
        binding = {"selection_id": "d" * 64, "commit": "e" * 40, "provider": "fixture", "model": "example",
                   "started_at": "2025-01-01T12:00:00Z"}
        with ledger.audit_attempt(data, **binding) as aid:
            saved = ledger.save(data, {**binding, "repository": str(repo), "scope": "src",
                                       "finished_at": "2025-01-01T12:00:01Z", "findings": []}, attempt_id=aid)
    assert _native_version(data, password) == SCHEMA_VERSION
    with encrypted_profile.unlock(data, password):
        recent, *historical = ledger.recent_attempts(data)
        assert historical == attempts
        assert recent["attempt_id"] == aid and recent["audit_id"] == saved["audit_id"]
        assert recent["state"] == "completed" and recent["receipt_integrity"]["status"] == "verified"
        assert ledger.load(data, saved["audit_id"]) == saved and policy.policy_for(data, repo) == expected


def _refuse_without_conversion(data, code):
    rsi.record(data, "fim", {"parada": "max_ciclos"})
    journal = rsi.journal_path(data)
    original, records = (data / DB).read_bytes(), journal.read_bytes()
    with pytest.raises(LedgerError) as failure:
        encrypted_profile.protect(data, uuid4().hex)
    assert failure.value.code == code
    assert not encrypted_profile.protected(data)
    assert (data / DB).read_bytes() == original and journal.read_bytes() == records
    assert not list(data.glob(".anaconda-encrypt-*"))


@pytest.mark.parametrize(("version", "code"), [
    (SCHEMA_VERSION + 1, "schema_too_new"), (0, "unknown_schema"), (-1, "unknown_schema"),
])
def test_future_or_invalid_database_version_does_not_replace_either_file(tmp_path, version, code):
    data, _ = _history(tmp_path, SCHEMA_VERSION)
    with closing(sqlite3.connect(data / DB)) as db, db:
        db.execute(f"PRAGMA user_version={version}")
    _refuse_without_conversion(data, code)


@pytest.mark.parametrize("group", tuple(ledger_schema.MIGRATIONS))
@pytest.mark.parametrize("future", [True, False], ids=["future", "fractional"])
def test_unsupported_component_is_refused_before_the_profile_changes(tmp_path, group, future):
    data, repo = _history(tmp_path, SCHEMA_VERSION)
    with closing(sqlite3.connect(data / DB)) as db, db:
        if group != "audits":
            ledger_schema.migrate(db, "audits")
        ledger_schema.migrate(db, group)
        version = len(ledger_schema.MIGRATIONS[group]) + 1 if future else 1.5
        db.execute("UPDATE anaconda_schema_versions SET version=? WHERE component=?", (version, group))
    attempts, rules = ledger.recent_attempts(data), policy.policy_for(data, repo)
    assert len(attempts) == 3 and rules.configured
    _refuse_without_conversion(data, "newer_schema" if future else "storage_corrupt")
    assert ledger.recent_attempts(data) == attempts and policy.policy_for(data, repo) == rules
