"""Numbered migrations keep older histories readable and never leave half a step behind."""
import hashlib
import sqlite3

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import ledger_schema
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger_store import _store
from anaconda_harness.policy import set_policy
from anaconda_harness.session_state import checkpoint, resume

BASE = ledger_schema.MIGRATIONS["session"][0]
COLUMNS = ledger_schema.MIGRATIONS["session"][1:]

# (published steps, digest). Append a step and add its new digest. Changing an old one breaks existing histories.
PUBLISHED = {
    "audits": (11, "0170f68bbbc3e0b9"),
    "claims": (1, "d647b194cef3b3f5"),
    "finding_events": (2, "4b6b92bea521db27"),
    "investigations": (3, "366a8ed3850aea9e"),
    "policy": (1, "affe43c4df740da4"),
    "classes": (2, "b6bd509157f5f863"),
    "session": (11, "97f8a8bc53dfa799"),
}


@pytest.fixture
def repo(tmp_path):
    fixture_repository(tmp_path / "repo", {"src/app.py": "value = 1\n"}, "Schema [skip ci]")
    return tmp_path / "repo"


def _version(profile, group):
    with _store(profile).connect() as conn:
        row = conn.execute("SELECT version FROM anaconda_schema_versions WHERE component = ?", (group,)).fetchone()
        return row and row[0]


def _digest(steps):
    plain = [" ".join(step.split()) if isinstance(step, str) else tuple(step) for step in steps]
    return hashlib.sha256(repr(plain).encode()).hexdigest()[:16]


def test_published_steps_never_change():
    assert set(PUBLISHED) == set(ledger_schema.MIGRATIONS)
    for group, (count, digest) in PUBLISHED.items():
        steps = ledger_schema.MIGRATIONS[group]
        assert len(steps) >= count and _digest(steps[:count]) == digest, group


@pytest.mark.parametrize("known", range(len(COLUMNS) + 1))
def test_a_checkpoint_from_any_earlier_release_keeps_its_row(repo, tmp_path, known):
    profile = tmp_path / "profile"
    saved = checkpoint(profile, repo, "src", "older-model", 5000)
    # Rebuild the table as a release that only knew the first columns left it, without the version table.
    with _store(profile).connect() as conn, _store(profile).transaction(conn):
        row = conn.execute("SELECT * FROM anaconda_session_state").fetchone()
        conn.execute("DROP TABLE anaconda_session_state")
        conn.execute("DROP TABLE anaconda_schema_versions")
        conn.execute(BASE)
        for step in COLUMNS[:known]:
            step(conn)
        names = [column[1] for column in conn.execute("PRAGMA table_info(anaconda_session_state)")]
        conn.execute(f"INSERT INTO anaconda_session_state ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                     [row[name] for name in names])
    assert resume(profile, repo)["model"] == "older-model"
    fixture = repo.with_name("second")
    fixture_repository(fixture, {"src/app.py": "value = 2\n"}, "Second [skip ci]")
    checkpoint(profile, fixture, "src", "newer-model", 6000, use_sources=False)
    assert _version(profile, "session") == 1 + len(COLUMNS)
    older, newer = resume(profile, repo), resume(profile, fixture)
    assert (older["model"], older["commit"], older["use_sources"]) == ("older-model", saved["commit"], True)
    assert (newer["model"], newer["use_sources"]) == ("newer-model", False)


def test_groups_are_created_only_when_they_are_written(repo, tmp_path):
    profile = tmp_path / "profile"
    set_policy(profile, repo, ["."], [], False)
    assert _version(profile, "policy") == 1
    assert _version(profile, "session") is None
    with _store(profile).connect() as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'anaconda%'")}
    assert names == {"anaconda_schema_versions", "anaconda_scope_policy"}


def test_a_failed_step_leaves_the_previous_version(repo, tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    checkpoint(profile, repo, "src", "model", 5000)
    steps = ledger_schema.MIGRATIONS["session"]
    monkeypatch.setitem(ledger_schema.MIGRATIONS, "session", (
        *steps, ledger_schema._Column("anaconda_session_state", "extra", "TEXT"), "CREATE TABLE broken ("))
    with pytest.raises((LedgerError, sqlite3.Error)):
        checkpoint(profile, repo, "src", "other", 6000)
    assert _version(profile, "session") == len(steps)
    with _store(profile).connect() as conn:
        assert "extra" not in {row[1] for row in conn.execute("PRAGMA table_info(anaconda_session_state)")}
    assert resume(profile, repo)["model"] == "model"


def test_a_newer_history_is_refused_before_writing(repo, tmp_path):
    profile = tmp_path / "profile"
    checkpoint(profile, repo, "src", "model", 5000)
    with _store(profile).connect() as conn, _store(profile).transaction(conn):
        conn.execute("UPDATE anaconda_schema_versions SET version = 99")
    with pytest.raises(LedgerError, match="anaconda update"):
        checkpoint(profile, repo, "src", "other", 6000)
    assert resume(profile, repo)["model"] == "model"
