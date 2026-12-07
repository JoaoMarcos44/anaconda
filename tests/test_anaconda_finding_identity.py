"""Human decisions belong to a particular hypothesis and its evidence."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os

import pytest

from anaconda_harness.ledger import _create_tables, load, save
from anaconda_harness.workflow import status, transition
from review_ledger.storage import Store


@pytest.fixture
def report(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    return {
        "repository": str(repository.resolve()), "commit": "a" * 40,
        "scope": "repository", "model": "synthetic-model",
        "findings": [{
            "path": "src/example.py", "line": 3, "quote": "return item['id']",
            "observation": "The key may be absent.", "recommendation": "Validate the item.",
        }],
    }


def test_distinct_hypotheses_on_one_evidence_have_independent_states(tmp_path, report):
    data_dir = tmp_path / "profile"
    other = deepcopy(report["findings"][0])
    other["observation"] = "The ID may be exposed in an error."
    report["findings"].append(other)

    saved = save(data_dir, report)
    first_id, second_id = [item["finding_id"] for item in saved["findings"]]
    assert first_id != second_id
    transition(data_dir, first_id, "UNDER_REVIEW", "Investigating first hypothesis")
    assert status(data_dir, first_id)["state"] == "UNDER_REVIEW"
    assert status(data_dir, second_id)["state"] == "HYPOTHESIS"
    assert load(data_dir, saved["audit_id"]) == saved


def test_distinct_audit_hypotheses_are_isolated_but_identical_ones_reuse_history(tmp_path, report):
    data_dir = tmp_path / "profile"
    first = save(data_dir, report)
    first_id = first["findings"][0]["finding_id"]
    transition(data_dir, first_id, "UNDER_REVIEW", "Investigated")
    transition(data_dir, first_id, "SUPPORTED", "Confirmed")

    changed = deepcopy(report)
    changed["findings"][0]["observation"] = "The ID may be exposed in an error."
    second = save(data_dir, changed)
    second_id = second["findings"][0]["finding_id"]
    assert first_id != second_id
    assert status(data_dir, second_id) == {"finding_id": second_id, "state": "HYPOTHESIS", "history": []}
    assert status(data_dir, first_id)["state"] == "SUPPORTED"
    later = deepcopy(report)
    later["commit"] = "b" * 40
    later["findings"][0]["recommendation"] = "Validate before reading the item."
    assert save(data_dir, later)["findings"][0]["finding_id"] == first_id
    assert status(data_dir, first_id)["state"] == "SUPPORTED"


def test_legacy_ids_reports_and_decisions_remain_readable(tmp_path, report):
    data_dir = tmp_path / "profile"
    profile_key = hashlib.sha256(str(data_dir.resolve()).encode()).hexdigest()
    native = Store(data_dir, profile_key)
    finding = report["findings"][0]
    identity = json.dumps([os.path.normcase(report["repository"]), finding["path"], finding["line"],
                           finding["quote"]], ensure_ascii=False, separators=(",", ":"))
    legacy_id = "finding_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
    legacy_audit = "audit_legacy"
    legacy_finding = {**finding, "finding_id": legacy_id}
    metadata = {key: value for key, value in report.items() if key != "findings"}
    with native.connect() as conn, native.transaction(conn):
        _create_tables(conn)
        conn.execute("INSERT INTO anaconda_audits VALUES (?, ?)", (legacy_audit, json.dumps(metadata)))
        conn.execute("INSERT INTO anaconda_findings VALUES (?, ?)", (legacy_id, identity))
        conn.execute("INSERT INTO anaconda_audit_findings VALUES (?, ?, ?, ?)",
                     (legacy_audit, legacy_id, 0, json.dumps(legacy_finding)))
    transition(data_dir, legacy_id, "UNDER_REVIEW", "Previous review")
    expected_state = transition(data_dir, legacy_id, "SUPPORTED", "Previous decision")
    expected_report = {**metadata, "audit_id": legacy_audit, "findings": [legacy_finding]}

    matching = save(data_dir, report)
    assert matching["findings"][0]["finding_id"] == legacy_id
    assert status(data_dir, legacy_id) == expected_state
    changed = deepcopy(report)
    changed["findings"][0]["observation"] = "The ID may be exposed in an error."
    new = save(data_dir, changed)
    new_id = new["findings"][0]["finding_id"]
    assert new_id != legacy_id
    assert status(data_dir, new_id)["state"] == "HYPOTHESIS"
    assert status(data_dir, legacy_id) == expected_state
    assert load(data_dir, legacy_audit) == expected_report
    with native.connect() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_ambiguous_legacy_decision_is_not_inherited(tmp_path, report):
    data_dir = tmp_path / "profile"
    profile_key = hashlib.sha256(str(data_dir.resolve()).encode()).hexdigest()
    native = Store(data_dir, profile_key)
    finding = report["findings"][0]
    identity = json.dumps([os.path.normcase(report["repository"]), finding["path"], finding["line"],
                           finding["quote"]], ensure_ascii=False, separators=(",", ":"))
    legacy_id = "finding_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
    metadata = {key: value for key, value in report.items() if key != "findings"}
    with native.connect() as conn, native.transaction(conn):
        _create_tables(conn)
        conn.execute("INSERT INTO anaconda_findings VALUES (?, ?)", (legacy_id, identity))
        for number, observation in enumerate((finding["observation"], "A different hypothesis.")):
            audit_id = f"audit_legacy_{number}"
            legacy_finding = {**finding, "finding_id": legacy_id, "observation": observation}
            conn.execute("INSERT INTO anaconda_audits VALUES (?, ?)", (audit_id, json.dumps(metadata)))
            conn.execute("INSERT INTO anaconda_audit_findings VALUES (?, ?, ?, ?)",
                         (audit_id, legacy_id, 0, json.dumps(legacy_finding)))
    transition(data_dir, legacy_id, "UNDER_REVIEW", "Previous review")
    previous = transition(data_dir, legacy_id, "SUPPORTED", "Previous decision")

    new = save(data_dir, report)
    new_id = new["findings"][0]["finding_id"]
    assert new_id != legacy_id
    assert status(data_dir, new_id) == {"finding_id": new_id, "state": "HYPOTHESIS", "history": []}
    assert status(data_dir, legacy_id) == previous
    assert load(data_dir, "audit_legacy_0")["findings"][0]["finding_id"] == legacy_id
    assert load(data_dir, "audit_legacy_1")["findings"][0]["finding_id"] == legacy_id
