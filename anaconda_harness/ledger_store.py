"""Shared SQLite storage and schema for local ledger records."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from review_ledger.storage import Store

from .locking import ignore_default_profile


class _Store(Store):
    """The Ledger store; opening it in the default ``.anaconda/`` folder also keeps that folder out of Git."""

    def connect(self):
        connection = super().connect()  # creates the folder
        ignore_default_profile(Path(self.data_dir))
        return connection


def _store(data_dir: Path) -> Store:
    data_dir = Path(data_dir)
    profile_key = hashlib.sha256(str(data_dir.resolve()).encode()).hexdigest()
    return _Store(data_dir, profile_key)


def _missing(store) -> bool:
    return not store.path.exists() and not store.path.is_symlink() and not store.data_dir.is_symlink()


def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _create_tables(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_audits (
        audit_id TEXT PRIMARY KEY,
        report_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_audit_seals (
        audit_id TEXT PRIMARY KEY REFERENCES anaconda_audits(audit_id),
        root TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_attempts (
        attempt_id TEXT PRIMARY KEY,
        selection_id TEXT NOT NULL,
        commit_oid TEXT NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        state TEXT NOT NULL CHECK (state IN ('started','completed','failed','interrupted','refused')),
        audit_id TEXT UNIQUE REFERENCES anaconda_audits(audit_id),
        CHECK ((state = 'started') = (finished_at IS NULL)),
        CHECK ((state = 'completed') = (audit_id IS NOT NULL))
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_provider_receipts (
        receipt_id TEXT PRIMARY KEY,
        audit_attempt_id TEXT UNIQUE REFERENCES anaconda_attempts(attempt_id),
        started_at TEXT NOT NULL,
        data_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS anaconda_receipts_by_start ON anaconda_provider_receipts(started_at)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_findings (
        finding_id TEXT PRIMARY KEY,
        identity_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_audit_findings (
        audit_id TEXT NOT NULL REFERENCES anaconda_audits(audit_id),
        finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
        position INTEGER NOT NULL CHECK (position >= 0),
        finding_json TEXT NOT NULL,
        PRIMARY KEY (audit_id, finding_id),
        UNIQUE (audit_id, position)
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS anaconda_audit_findings_by_finding
        ON anaconda_audit_findings(finding_id)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_coverage (
        repository TEXT NOT NULL,
        path TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY (repository, path)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_git_blobs (
        repository TEXT NOT NULL,
        path TEXT NOT NULL,
        oid TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY (repository, path)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_patches (
        id TEXT PRIMARY KEY,
        criado_em TEXT NOT NULL,
        commit_base TEXT NOT NULL,
        pedido_sha256 TEXT NOT NULL,
        diff_sha256 TEXT,
        arquivos TEXT NOT NULL,
        estado TEXT NOT NULL CHECK (estado IN ('PROPOSTO','VALIDADO','REJEITADO','APLICADO','DESCARTADO')),
        recibo_provedor TEXT,
        desfechos TEXT,
        motivo TEXT,
        transicoes TEXT NOT NULL,
        selo TEXT NOT NULL
    )""")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
