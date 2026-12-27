"""Journal attempts and read execution receipts without storing provider diagnostics."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import time
from uuid import uuid4

from review_ledger.models import LedgerError

from . import encrypted_fields, lazy_re as re, prompt_privacy
from .integrity import merkle
from .ledger_privacy import check_receipt
from .ledger_store import _create_tables, _has_table, _json, _missing, _object, _store, patiently
from .privacy import display_path
from .provenance import adapter_metrics, failure_category, identity, measured_usage
from .review import ProviderError


_BROKEN_RECEIPT = "Falha de integridade no recibo da execução do provedor."


def _checked_execution(execution):
    """Inspect the JSON value that would be saved, including tuple fields, before any traversal."""
    try:
        normalized = _object(_json(execution), _BROKEN_RECEIPT)
    except (ValueError, TypeError, RecursionError):
        raise ValueError(_BROKEN_RECEIPT) from None
    check_receipt({"provider_execution": normalized})
    return normalized


def _valid_label(value):
    return (type(value) is str and re.fullmatch("[a-z][a-z0-9_-]{0,79}", value)
            and not prompt_privacy.sensitive(value))


def _receipt_metrics(execution):
    """Keep only adapter measurements and known fields assigned by the journal itself."""
    clean = adapter_metrics(execution)
    if execution.get("elapsed_ms", 0) is None:
        clean["elapsed_ms"] = None
    size = execution.get("prompt_bytes")
    if type(size) is int and size >= 0:
        clean["prompt_bytes"] = size
    config = execution.get("request_configuration_sha256")
    if isinstance(config, str) and re.fullmatch("[0-9a-f]{64}", config):
        clean["request_configuration_sha256"] = config
    for key in ("category", "outcome"):
        label = execution.get(key)
        if _valid_label(label):
            clean[key] = label
    return clean


def _check_binding(provider, model, commit, selection_id, started):
    values = (provider, model, commit, selection_id, started)
    if any(value is not None and type(value) is not str for value in values):
        raise prompt_privacy.SensitivePrompt()
    for value in values:
        if value is not None and (display_path(value) != value or prompt_privacy.sensitive(value)):
            raise prompt_privacy.SensitivePrompt()


def _provider_outcome(exc):
    # An adapter can still change a ProviderError after constructing it.
    kind = getattr(exc, "kind", None)
    return kind if _valid_label(kind) else "provider_error"


def _failure_state(exc):
    outcome = _provider_outcome(exc) if isinstance(exc, ProviderError) else None
    if isinstance(exc, (KeyboardInterrupt, SystemExit, GeneratorExit)) or outcome == "interrupted":
        return "interrupted"
    if outcome in {
        "authentication_rejected", "access_rejected", "provider_refusal", "permission_denied",
    }:
        return "refused"
    return "failed"


def _failure_metrics(execution, exc, started, state):
    # Only typed adapter measurements may enter the journal. Do not persist raw diagnostics.
    if isinstance(exc, (ProviderError, KeyboardInterrupt)):
        execution.update(adapter_metrics(getattr(exc, "execution", {})))
        if (usage := getattr(exc, "usage", None)) is not None:
            execution["usage"] = measured_usage(usage)
    execution.setdefault("elapsed_ms", round((time.monotonic() - started) * 1000))
    execution.setdefault("reported_model", None)
    execution.setdefault("usage", None)
    execution["outcome"] = _provider_outcome(exc) if isinstance(exc, ProviderError) else state
    execution["category"] = failure_category(execution["outcome"])
    execution["evaluation_status"] = "inconclusive"
    execution["identity_status"] = ("mismatch" if execution["outcome"] == "model_mismatch"
                                    else identity(execution.get("requested_model"), execution["reported_model"]))


def _receipt_seal(receipt_id, data, binding):
    version = data.get("receipt_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError(_BROKEN_RECEIPT)
    subject = {key: binding.get(key) for key in ("provider", "model", "commit", "selection_id")}
    if version == 2:
        subject.update({key: binding.get(key) for key in ("state", "started_at", "finished_at", "audit_id")})
    contents = {key: value for key, value in data.items() if key != "receipt_seal"}
    return merkle([{"kind": f"provider-receipt-v{version}", "id": receipt_id, **subject}, contents])


def _save_audit_metrics(conn, attempt_id, started_at, execution):
    binding = conn.execute('SELECT provider, model, commit_oid AS "commit", selection_id, '
                           'state, started_at, finished_at, audit_id FROM anaconda_attempts '
                           'WHERE attempt_id=?', (attempt_id,)).fetchone()
    if binding is None or (started_at is not None and binding["started_at"] != started_at):
        raise ValueError("A tentativa não corresponde ao recibo da execução do provedor.")
    data = {"receipt_version": 2}
    if execution is not None:
        data["provider_execution"] = _receipt_metrics(execution)
    data["receipt_seal"] = _receipt_seal(attempt_id, data, dict(binding))
    payload = encrypted_fields.seal(conn, "anaconda_provider_receipts.data_json", (attempt_id,), _json(data))
    conn.execute("INSERT INTO anaconda_provider_receipts VALUES (?, ?, ?, ?)",
                 (attempt_id, attempt_id, binding["started_at"], payload))


def _finish_open_attempt(store, attempt_id, started_at, execution, started, state, exc, *, unknown_elapsed=False):
    with store.connect() as conn:
        # A saved report already closed its attempt. Another client can now own the writer lock.
        row = conn.execute("SELECT state FROM anaconda_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is None:
            raise LedgerError("missing_attempt", "Audit attempt is missing")
        if row["state"] != "started":
            return False
        with store.transaction(conn):
            store._checked_version(conn)
            updated = conn.execute("""UPDATE anaconda_attempts SET state=?, finished_at=?
                WHERE attempt_id=? AND state='started'""",
                (state, datetime.now(timezone.utc).isoformat(), attempt_id))
            if not updated.rowcount:  # A concurrent save won while we waited.
                return False
            if execution is not None:
                if unknown_elapsed:
                    execution.setdefault("elapsed_ms", None)
                _failure_metrics(execution, exc, started, state)
            _save_audit_metrics(conn, attempt_id, started_at, execution)
            return True


@contextmanager
def conversation_receipt(data_dir, *, provider, model, commit, selection_id):
    """Journal only runtime metadata. A conversation never creates findings or a source audit."""
    store = _store(data_dir)
    receipt_id = "chat_" + uuid4().hex
    started_at = datetime.now(timezone.utc).isoformat()
    _check_binding(provider, model, commit, selection_id, started_at)
    record = {"attempt_id": receipt_id, "kind": "conversation", "model": model, "provider": provider,
              "commit": commit, "selection_id": selection_id, "audit_id": None,
              "started_at": started_at, "finished_at": None, "state": "started"}
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        payload = encrypted_fields.seal(conn, "anaconda_provider_receipts.data_json", (receipt_id,), _json(record))
        conn.execute("INSERT INTO anaconda_provider_receipts VALUES (?, NULL, ?, ?)", (receipt_id, started_at, payload))
    execution = {"requested_model": model}
    started = time.monotonic()
    try:
        yield receipt_id, execution
        snapshot = _checked_execution(execution)
        record["state"] = "completed"
        execution["outcome"] = snapshot["outcome"] = "completed"
    except BaseException as exc:
        snapshot = execution
        record["state"] = _failure_state(exc)
        _failure_metrics(execution, exc, started, record["state"])
        raise
    finally:
        if record["state"] != "started":
            record.update(provider_execution=_receipt_metrics(snapshot), finished_at=datetime.now(timezone.utc).isoformat())
            record["receipt_seal"] = _receipt_seal(receipt_id, record, record)
            contents = _json(record)

            def save_receipt():
                with store.connect() as conn, store.transaction(conn):
                    store._checked_version(conn)
                    payload = encrypted_fields.seal(conn, "anaconda_provider_receipts.data_json", (receipt_id,), contents)
                    conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?",
                                 (payload, receipt_id))
            try:
                patiently(save_receipt)
            except (LedgerError, OSError, KeyboardInterrupt) as failure:
                # The answer, or the failure of the provider, is worth more than its receipt, which stays open in the history.
                execution["receipt_error"] = getattr(failure, "reason", "o histórico local não respondeu")


@contextmanager
def audit_attempt(data_dir: Path, *, selection_id: str, commit: str, provider: str, model: str,
                 started_at: str, execution: dict | None = None):
    """Commit intent before provider access; abrupt termination leaves an open attempt."""
    store = _store(data_dir)
    _check_binding(provider, model, commit, selection_id, started_at)
    if execution is not None:
        _checked_execution(execution)
    attempt_id = "attempt_" + uuid4().hex
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        conn.execute("""INSERT INTO anaconda_attempts
            (attempt_id, selection_id, commit_oid, provider, model, started_at, state)
            VALUES (?, ?, ?, ?, ?, ?, 'started')""",
            (attempt_id, selection_id, commit, provider, model, started_at))
    started = time.monotonic()
    try:
        yield attempt_id
    except BaseException as exc:
        state = _failure_state(exc)
        try:
            _finish_open_attempt(store, attempt_id, started_at, execution, started, state, exc,
                                 unknown_elapsed=isinstance(exc, (SystemExit, GeneratorExit)))
        except (OSError, LedgerError) as journal_error:
            if isinstance(exc, (ProviderError, KeyboardInterrupt)) or getattr(exc, "code", "") in ("storage_busy", "storage_error"):
                raise exc from None  # it tells the person more than the history that did not respond
            raise RuntimeError("O desfecho da tentativa não pôde ser gravado. Consulte --attempts.") from journal_error
        raise
    else:
        error = RuntimeError("Audit attempt ended without a saved report.")
        try:
            unfinished = _finish_open_attempt(store, attempt_id, started_at, execution, started, "failed", error,
                                               unknown_elapsed=True)
        except (OSError, LedgerError) as journal_error:
            raise RuntimeError("O desfecho da tentativa não pôde ser gravado. Consulte --attempts.") from journal_error
        if unfinished:
            raise error


def _receipt(raw) -> dict:
    row = _object(raw, _BROKEN_RECEIPT)
    execution = row.get("provider_execution")
    if execution is not None and not isinstance(execution, dict):
        raise ValueError(_BROKEN_RECEIPT)
    return row


def recent_attempts(data_dir: Path, attempt_id: str = "") -> list[dict]:
    """Read recent attempts or one known ID without initializing an empty profile."""
    store = _store(data_dir)
    if _missing(store):
        return []
    with store.read_only() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_attempts"):
                return []
            query = """SELECT attempt_id, selection_id, commit_oid AS "commit", provider, model,
                       started_at, finished_at, state, audit_id FROM anaconda_attempts"""
            if attempt_id:
                rows = conn.execute(query + " WHERE attempt_id=?", (attempt_id,))
            else:
                rows = conn.execute(query + " ORDER BY rowid DESC LIMIT 100")
            attempts = [dict(row) for row in rows]
            for attempt in attempts:
                attempt["receipt_integrity"] = {"version": None, "status": "unsealed", "coverage": "none",
                                                "authenticity": "not_established"}
            if _has_table(conn, "anaconda_provider_receipts"):
                sql = "SELECT receipt_id, audit_attempt_id, started_at, data_json FROM anaconda_provider_receipts"
                audits = {row["attempt_id"]: row for row in attempts}
                if attempt_id:
                    receipts = conn.execute(sql + " WHERE receipt_id=? OR audit_attempt_id=?",
                                            (attempt_id, attempt_id)).fetchall()
                else:
                    receipts = conn.execute(sql + " WHERE audit_attempt_id IS NULL "
                                            "ORDER BY started_at DESC, rowid DESC LIMIT 100").fetchall()
                    if audits:
                        placeholders = ",".join("?" for _ in audits)
                        receipts.extend(conn.execute(sql + f" WHERE audit_attempt_id IN ({placeholders}) "
                                                     f"OR receipt_id IN ({placeholders})",
                                                     (*audits, *audits)).fetchall())
                seen = set()
                for receipt in receipts:
                    key = receipt["receipt_id"]
                    raw = encrypted_fields.unseal(conn, "anaconda_provider_receipts.data_json", (key,), receipt["data_json"])
                    row = _receipt(raw)
                    if key in seen:
                        continue
                    seen.add(key)
                    linked = receipt["audit_attempt_id"]
                    binding = (audits.get(linked) or audits.get(key)) if linked is not None else row
                    if (linked is None and key in audits) or (binding is not None and linked is not None
                                                              and (linked != key or binding["attempt_id"] != linked)):
                        raise ValueError(_BROKEN_RECEIPT)
                    if binding is None:
                        continue
                    sealed = ("receipt_version" in row or "receipt_seal" in row
                              or "evaluation_status" in (row.get("provider_execution") or {}))
                    if sealed:
                        if row.get("receipt_seal") != _receipt_seal(key, row, binding):
                            raise ValueError(_BROKEN_RECEIPT)
                        if (receipt["audit_attempt_id"] is not None and row.get("receipt_version", 1) == 2
                                and (receipt["audit_attempt_id"] != key or receipt["started_at"] != binding["started_at"])):
                            raise ValueError(_BROKEN_RECEIPT)
                    if receipt["audit_attempt_id"] is None:
                        if any(not isinstance(row.get(name), str) for name in ("attempt_id", "started_at", "state")):
                            raise ValueError(_BROKEN_RECEIPT)
                        attempts.append(row)
                    else:
                        binding.update({name: value for name, value in row.items() if name not in binding})
                        if sealed:
                            version = row.get("receipt_version", 1)
                            binding["receipt_integrity"] = {
                                "version": version, "status": "verified",
                                "coverage": "execution_and_attempt_metadata" if version == 2 else "execution_and_binding",
                                "authenticity": "not_established",
                            }
                attempts.sort(key=lambda row: str(row["started_at"]), reverse=True)
                del attempts[100:]
            # Reuse checks that passed in this read. Validate every later read afresh.
            checked = set()
            for attempt in attempts:
                check_receipt(attempt, checked=checked)
            return attempts
        finally:
            conn.rollback()
