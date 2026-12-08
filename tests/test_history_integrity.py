"""Integrity checks for repository audit history using synthetic records."""

import json

import pytest

from anaconda_harness.inspection import history
from anaconda_harness.ledger import _store, save


@pytest.fixture
def audit(tmp_path):
    repo = tmp_path / "repo"
    profile = tmp_path / "ledger"
    report = {
        "repository": str(repo),
        "commit": "a" * 40,
        "scope": "src",
        "model": "synthetic-model",
        "provider": "synthetic-provider",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "findings": [{"path": "src/example.py", "line": 1, "quote": "synthetic",
                      "observation": "Synthetic observation", "recommendation": "Review"}],
    }
    return profile, repo, save(profile, report)


@pytest.mark.parametrize("directory", ["unspecified", "root", "subdirectory"])
@pytest.mark.parametrize("changed", ["metadata", "finding"])
def test_history_rejects_tampered_audits(audit, directory, changed):
    profile, repo, report = audit
    with _store(profile).connect() as conn, _store(profile).transaction(conn):
        if changed == "metadata":
            raw = conn.execute("SELECT report_json FROM anaconda_audits WHERE audit_id=?",
                               (report["audit_id"],)).fetchone()[0]
            document = json.loads(raw)
            document["model"] = "altered-model"
            conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?",
                         (json.dumps(document), report["audit_id"]))
        else:
            raw = conn.execute("SELECT finding_json FROM anaconda_audit_findings WHERE audit_id=?",
                               (report["audit_id"],)).fetchone()[0]
            finding = json.loads(raw)
            finding["observation"] = "Altered observation"
            conn.execute("UPDATE anaconda_audit_findings SET finding_json=? WHERE audit_id=?",
                         (json.dumps(finding), report["audit_id"]))

    boundary = {"unspecified": None, "root": repo, "subdirectory": repo / "src"}[directory]
    with pytest.raises(ValueError, match="integridade"):
        history(profile, repo, directory=boundary)


def test_history_keeps_other_repositories_isolated(audit, tmp_path):
    profile, repo, report = audit
    other = {**report, "repository": str(tmp_path / "other")}
    foreign = save(profile, other)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        raw = conn.execute("SELECT report_json FROM anaconda_audits WHERE audit_id=?",
                           (foreign["audit_id"],)).fetchone()[0]
        document = json.loads(raw)
        document["model"] = "altered-model"
        conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?",
                     (json.dumps(document), foreign["audit_id"]))

    assert [row["audit_id"] for row in history(profile, repo)] == [report["audit_id"]]


def test_history_accepts_legacy_unsealed_audits(audit):
    profile, repo, report = audit
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        raw = conn.execute("SELECT report_json FROM anaconda_audits WHERE audit_id=?",
                           (report["audit_id"],)).fetchone()[0]
        document = json.loads(raw)
        del document["evidence_seal"]
        conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?",
                     (json.dumps(document), report["audit_id"]))
        conn.execute("DELETE FROM anaconda_audit_seals WHERE audit_id=?", (report["audit_id"],))

    assert [row["audit_id"] for row in history(profile, repo)] == [report["audit_id"]]
