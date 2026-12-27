"""Git blob history for incremental local audit planning."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import hashlib
import os
import sqlite3

import pytest

from anaconda_harness.ledger import load, save
from anaconda_harness import workflow
from review_ledger.models import LedgerError


@pytest.fixture
def report(tmp_path):
    return {
        "repository": str(tmp_path / "repository"),
        "commit": "a" * 40,
        "scope": "src",
        "model": "synthetic-model",
        "findings": [{
            "path": "src/example.py", "line": 1, "quote": "example",
            "observation": "A synthetic observation.", "recommendation": "Review it.",
        }],
    }


def test_new_blob_history_is_scoped_and_handles_many_requested_paths(tmp_path, report):
    data_dir = tmp_path / "ledger"
    digests = {f"src/Case{i}.py": hashlib.sha256(str(i).encode()).hexdigest() for i in range(40)}
    blobs = {path: f"{i + 1:040x}" for i, path in enumerate(digests)}
    blobs["src/Case1.py"] = "e" * 64
    blobs["src/Case2.py"] = "invalid-oid"
    blobs["src/not-submitted.py"] = "f" * 40
    report["coverage"] = {"digests": digests, "git_blobs": blobs}
    saved = save(data_dir, report)
    other = deepcopy(report)
    other["repository"] = str(tmp_path / "other")
    other["coverage"]["git_blobs"]["src/Case0.py"] = "d" * 40
    save(data_dir, other)

    paths = [*digests, "src/case0.py", "src/not-submitted.py"]
    expected = {path: blobs[path] if path != "src/Case2.py" else None for path in digests}
    assert workflow.prior_git_blobs(data_dir, report["repository"], iter(paths)) == expected
    assert workflow.prior_git_blobs(data_dir, other["repository"], ["src/Case0.py"]) == {
        "src/Case0.py": "d" * 40
    }
    assert workflow.prior_git_blobs(data_dir, report["repository"], []) == {}
    assert load(data_dir, saved["audit_id"]) == saved


def test_missing_store_and_legacy_coverage_do_not_create_history_on_read(tmp_path, report):
    missing = tmp_path / "missing"
    assert workflow.prior_git_blobs(missing, report["repository"], ["src/example.py"]) == {}
    assert not missing.exists()

    data_dir = tmp_path / "ledger"
    report["coverage"] = {"digests": {"src/example.py": "a" * 64}}
    save(data_dir, report)
    with closing(sqlite3.connect(data_dir / "review-ledger.sqlite3")) as conn, conn:
        conn.execute("DROP TABLE IF EXISTS anaconda_git_blobs")
        before = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert workflow.prior_git_blobs(data_dir, report["repository"], ["src/example.py", "missing.py"]) == {
        "src/example.py": None
    }
    with closing(sqlite3.connect(data_dir / "review-ledger.sqlite3")) as conn, conn:
        after = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert after == before


def test_legacy_writer_invalidates_stale_oid_without_changing_coverage_schema(tmp_path, report):
    data_dir = tmp_path / "ledger"
    path = "src/example.py"
    report["coverage"] = {"digests": {path: "a" * 64}, "git_blobs": {path: "b" * 40}}
    save(data_dir, report)
    assert workflow.prior_git_blobs(data_dir, report["repository"], [path]) == {path: "b" * 40}
    repository = os.path.normcase(os.path.abspath(report["repository"]))
    with closing(sqlite3.connect(data_dir / "review-ledger.sqlite3")) as conn, conn:
        assert len(conn.execute("PRAGMA table_info(anaconda_coverage)").fetchall()) == 3
        conn.execute("""INSERT INTO anaconda_coverage VALUES (?, ?, ?)
            ON CONFLICT(repository, path) DO UPDATE SET digest = excluded.digest""",
            (repository, path, "c" * 64))
    assert workflow.prior_git_blobs(data_dir, report["repository"], [path]) == {path: None}

    report["coverage"] = {"digests": {path: "c" * 64}, "git_blobs": {path: "d" * 40}}
    save(data_dir, report)
    assert workflow.prior_git_blobs(data_dir, report["repository"], [path]) == {path: "d" * 40}


def test_failed_save_rolls_back_blob_history_with_coverage_and_audit(tmp_path, report):
    data_dir = tmp_path / "ledger"
    path = "src/example.py"
    report["coverage"] = {"digests": {path: "a" * 64}, "git_blobs": {path: "b" * 40}}
    first = save(data_dir, report)
    with closing(sqlite3.connect(data_dir / "review-ledger.sqlite3")) as conn, conn:
        conn.execute("""CREATE TRIGGER anaconda_abort_git_history
            BEFORE INSERT ON anaconda_audit_findings
            BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
    changed = deepcopy(report)
    changed["coverage"] = {"digests": {path: "c" * 64}, "git_blobs": {path: "d" * 40}}
    with pytest.raises(LedgerError):
        save(data_dir, changed)
    assert workflow.prior_git_blobs(data_dir, report["repository"], [path]) == {path: "b" * 40}
    assert workflow.prior_coverage(data_dir, report["repository"], [path]) == {path: "a" * 64}
    assert load(data_dir, first["audit_id"]) == first
    with closing(sqlite3.connect(data_dir / "review-ledger.sqlite3")) as conn, conn:
        assert conn.execute("SELECT count(*) FROM anaconda_audits").fetchone()[0] == 1
