"""Integrity and compatibility of synthetic audit-attempt receipts."""

import json

import pytest

from anaconda_harness.integrity import merkle
from anaconda_harness.ledger import _store, audit_attempt, conversation_receipt, recent_attempts, save
from anaconda_harness.review import ProviderError


STARTED = "2026-01-01T00:00:00+00:00"
FINISHED = "2026-01-01T00:01:00+00:00"
COMMIT = "a" * 40
SELECTION = "synthetic-selection"
MODEL = "synthetic-model"
PROVIDER = "synthetic-provider"


def report(profile, *, execution=True):
    value = {"repository": str(profile), "commit": COMMIT, "scope": "src", "model": MODEL,
             "provider": PROVIDER, "findings": [], "selection_id": SELECTION,
             "started_at": STARTED, "finished_at": FINISHED}
    if execution:
        value["provider_execution"] = {"provider_calls": 1}
    return value


def failed(profile, exc=None, *, execution=True):
    exc = exc or RuntimeError("synthetic failure")
    with pytest.raises(type(exc)):
        with audit_attempt(profile, selection_id=SELECTION, commit=COMMIT, provider=PROVIDER, model=MODEL,
                           started_at=STARTED, execution={} if execution else None) as attempt_id:
            raise exc
    return attempt_id


def completed(profile, *, execution=True):
    with audit_attempt(profile, selection_id=SELECTION, commit=COMMIT, provider=PROVIDER, model=MODEL,
                       started_at=STARTED, execution={} if execution else None) as attempt_id:
        saved = save(profile, report(profile, execution=execution), attempt_id=attempt_id)
    return attempt_id, saved


def integrity(row, version, coverage, status="verified"):
    assert row["receipt_integrity"] == {"version": version, "status": status, "coverage": coverage,
                                        "authenticity": "not_established"}


@pytest.mark.parametrize("field,value", [
    ("state", "interrupted"), ("started_at", "2025-12-31T00:00:00+00:00"),
    ("finished_at", "2026-01-01T00:02:00+00:00"), ("selection_id", "different-selection"),
    ("commit_oid", "b" * 40), ("provider", "another-provider"), ("model", "another-model"),
])
def test_final_attempt_metadata_is_covered(profile, field, value):
    attempt_id = failed(profile)
    row, = recent_attempts(profile, attempt_id)
    integrity(row, 2, "execution_and_attempt_metadata")
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute(f"UPDATE anaconda_attempts SET {field}=? WHERE attempt_id=?", (value, attempt_id))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(profile, attempt_id)


@pytest.fixture
def profile(tmp_path):
    return tmp_path / "profile"


def test_completed_attempt_binds_the_report_id(profile):
    attempt_id, saved = completed(profile)
    other = save(profile, report(profile))
    assert saved["audit_id"] != other["audit_id"]
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_attempts SET audit_id=? WHERE attempt_id=?", (other["audit_id"], attempt_id))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(profile, attempt_id)


def test_receipt_start_timestamp_matches_the_attempt(profile):
    attempt_id = failed(profile)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_provider_receipts SET started_at=? WHERE receipt_id=?", (FINISHED, attempt_id))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(profile, attempt_id)


@pytest.mark.parametrize("execution", [True, False])
def test_success_is_sealed_even_without_provider_metrics(profile, execution):
    attempt_id, saved = completed(profile, execution=execution)
    row, = recent_attempts(profile, attempt_id)
    assert row["state"] == "completed" and row["audit_id"] == saved["audit_id"]
    assert ("provider_execution" in row) is execution
    integrity(row, 2, "execution_and_attempt_metadata")


def test_success_without_report_start_keeps_attempt_start(profile):
    value = report(profile, execution=False)
    del value["started_at"]
    with audit_attempt(profile, selection_id=SELECTION, commit=COMMIT, provider=PROVIDER, model=MODEL,
                       started_at=STARTED) as attempt_id:
        saved = save(profile, value, attempt_id=attempt_id)
    row, = recent_attempts(profile, attempt_id)
    assert row["started_at"] == STARTED and row["audit_id"] == saved["audit_id"]
    integrity(row, 2, "execution_and_attempt_metadata")


@pytest.mark.parametrize("exc,state", [
    (RuntimeError("synthetic"), "failed"),
    (ProviderError("access_rejected", "synthetic"), "refused"),
    (KeyboardInterrupt(), "interrupted"),
    (SystemExit(1), "interrupted"),
])
def test_failure_refusal_and_interruption_are_sealed(profile, exc, state):
    attempt_id = failed(profile, exc)
    row, = recent_attempts(profile, attempt_id)
    assert row["state"] == state and row["finished_at"] and row["audit_id"] is None
    integrity(row, 2, "execution_and_attempt_metadata")


def test_failure_without_metrics_is_still_sealed(profile):
    attempt_id = failed(profile, execution=False)
    row, = recent_attempts(profile, attempt_id)
    assert row["state"] == "failed" and "provider_execution" not in row
    integrity(row, 2, "execution_and_attempt_metadata")


def test_unfinished_context_is_finalized_with_a_seal(profile):
    with pytest.raises(RuntimeError, match="without a saved report"):
        with audit_attempt(profile, selection_id=SELECTION, commit=COMMIT, provider=PROVIDER, model=MODEL,
                           started_at=STARTED, execution={}) as attempt_id:
            open_row, = recent_attempts(profile, attempt_id)
            integrity(open_row, None, "none", status="unsealed")
    row, = recent_attempts(profile, attempt_id)
    assert row["state"] == "failed" and row["provider_execution"]["elapsed_ms"] is None
    integrity(row, 2, "execution_and_attempt_metadata")


@pytest.mark.parametrize("stage", ["success", "failure"])
def test_failed_receipt_insert_rolls_back_final_state_and_report(profile, stage):
    store = _store(profile)
    with pytest.raises(RuntimeError, match="desfecho da tentativa"):
        with audit_attempt(profile, selection_id=SELECTION, commit=COMMIT, provider=PROVIDER, model=MODEL,
                           started_at=STARTED, execution={}) as attempt_id:
            with store.connect() as conn, store.transaction(conn):
                conn.execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON anaconda_provider_receipts "
                             "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
            if stage == "success":
                save(profile, report(profile), attempt_id=attempt_id)
            else:
                raise RuntimeError("synthetic failure")
    with store.connect() as conn:
        row = conn.execute("SELECT state, finished_at, audit_id FROM anaconda_attempts WHERE attempt_id=?",
                           (attempt_id,)).fetchone()
        assert tuple(row) == ("started", None, None)
        assert conn.execute("SELECT count(*) FROM anaconda_audits").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM anaconda_provider_receipts").fetchone()[0] == 0


def test_v1_receipt_is_readable_but_does_not_claim_final_metadata_is_covered(profile):
    attempt_id = failed(profile)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        binding = dict(conn.execute('SELECT provider, model, commit_oid AS "commit", selection_id '
                                    'FROM anaconda_attempts WHERE attempt_id=?', (attempt_id,)).fetchone())
        data = json.loads(conn.execute("SELECT data_json FROM anaconda_provider_receipts WHERE receipt_id=?",
                                       (attempt_id,)).fetchone()[0])
        data.pop("receipt_seal")
        data.pop("receipt_version")
        data["receipt_seal"] = merkle([{"kind": "provider-receipt-v1", "id": attempt_id, **binding}, data])
        conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?",
                     (json.dumps(data), attempt_id))
        conn.execute("UPDATE anaconda_attempts SET state='interrupted' WHERE attempt_id=?", (attempt_id,))
    row, = recent_attempts(profile, attempt_id)
    assert row["state"] == "interrupted"
    integrity(row, 1, "execution_and_binding")
    with store.connect() as conn, store.transaction(conn):
        data["provider_execution"]["outcome"] = "changed"
        conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?",
                     (json.dumps(data), attempt_id))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(profile, attempt_id)


@pytest.mark.parametrize("version", [None, 3])
def test_v2_version_cannot_be_downgraded_or_reinterpreted(profile, version):
    attempt_id = failed(profile)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        data = json.loads(conn.execute("SELECT data_json FROM anaconda_provider_receipts WHERE receipt_id=?",
                                       (attempt_id,)).fetchone()[0])
        if version is None:
            data.pop("receipt_version")
        else:
            data["receipt_version"] = version
        conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?",
                     (json.dumps(data), attempt_id))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(profile, attempt_id)


def test_versioned_receipt_without_metrics_cannot_lose_its_seal(profile):
    attempt_id = failed(profile, execution=False)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        data = json.loads(conn.execute("SELECT data_json FROM anaconda_provider_receipts WHERE receipt_id=?",
                                       (attempt_id,)).fetchone()[0])
        data.pop("receipt_seal")
        conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?",
                     (json.dumps(data), attempt_id))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(profile, attempt_id)


def test_listing_checks_receipts_for_returned_attempts_despite_out_of_order_dates(profile):
    failed(profile)
    store = _store(profile)
    future = "2030-01-01T00:00:00+00:00"
    with store.connect() as conn, store.transaction(conn):
        for index in range(101):
            decoy = f"attempt_old_{index}"
            conn.execute("INSERT INTO anaconda_attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (decoy, SELECTION, COMMIT, PROVIDER, MODEL, future, future, "failed", None))
            conn.execute("INSERT INTO anaconda_provider_receipts VALUES (?, ?, ?, ?)",
                         (decoy, decoy, future, json.dumps({"provider_execution": {}})))
    attempt_id = failed(profile)
    rows = recent_attempts(profile)
    selected = next(row for row in rows if row["attempt_id"] == attempt_id)
    integrity(selected, 2, "execution_and_attempt_metadata")


def test_listing_keeps_attempt_receipt_amid_many_legacy_conversations(profile):
    attempt_id = failed(profile)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        for index in range(101):
            rid = f"chat_{index}"
            data = {"attempt_id": rid, "kind": "conversation", "provider": PROVIDER, "model": MODEL,
                    "commit": COMMIT, "selection_id": SELECTION, "audit_id": None,
                    "started_at": "2025-01-01T00:00:00+00:00", "finished_at": FINISHED, "state": "completed"}
            subject = {key: data[key] for key in ("provider", "model", "commit", "selection_id")}
            data["receipt_seal"] = merkle([{"kind": "provider-receipt-v1", "id": rid, **subject}, data])
            conn.execute("INSERT INTO anaconda_provider_receipts VALUES (?, NULL, ?, ?)",
                         (rid, "2030-01-01T00:00:00+00:00", json.dumps(data)))
    row = next(item for item in recent_attempts(profile) if item["attempt_id"] == attempt_id)
    integrity(row, 2, "execution_and_attempt_metadata")


def test_legacy_receipt_without_a_seal_stays_explicitly_unsealed(profile):
    attempt_id = failed(profile, execution=False)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?", ("{}", attempt_id))
    row, = recent_attempts(profile, attempt_id)
    assert row["state"] == "failed" and "provider_execution" not in row
    integrity(row, None, "none", status="unsealed")


def test_attempt_receipt_id_mismatch_is_detected_by_attempt_id(profile):
    attempt_id = failed(profile)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_provider_receipts SET receipt_id=? WHERE audit_attempt_id=?",
                     ("changed-receipt-id", attempt_id))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(profile, attempt_id)


def test_conversation_receipt_remains_the_original_sealed_object(profile):
    with conversation_receipt(profile, provider=PROVIDER, model=MODEL, commit=COMMIT, selection_id=SELECTION) as (rid, execution):
        execution["provider_calls"] = 1
    store = _store(profile)
    with store.connect() as conn:
        saved = json.loads(conn.execute("SELECT data_json FROM anaconda_provider_receipts WHERE receipt_id=?",
                                        (rid,)).fetchone()[0])
    row, = recent_attempts(profile, rid)
    assert row == saved and row["state"] == "completed" and "receipt_version" not in row
