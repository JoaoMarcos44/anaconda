"""Shared SQLite storage and schema for local ledger records."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from review_ledger.models import LedgerError
from review_ledger.storage import Store

from . import ledger_schema
from .integrity import BROKEN_EVIDENCE
from .locking import ignore_default_profile


@contextmanager
def damaged_database(path: Path):
    """Report a corrupt file as a Ledger error. SQLite raises the bare DatabaseError only for that."""
    try:
        yield
    except sqlite3.DatabaseError as exc:
        if type(exc) is not sqlite3.DatabaseError:
            raise
        raise LedgerError("storage_corrupt", f"The local history is damaged: {path}. Restore a copy of this file, or move "
                          "it away to start a new history. A new history has no saved policy, so set it again.") from exc


class _Store(Store):
    """The Ledger store; opening it in the default ``.anaconda/`` folder also keeps that folder out of Git."""

    @contextmanager
    def connect(self):
        self._directory()  # The folder must exist before its .gitignore, and that before the database.
        ignore_default_profile(Path(self.data_dir))
        with damaged_database(self.path), super().connect() as connection:
            yield connection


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


def _object(raw, failure: str) -> dict:
    """Decode a stored JSON object. Another value means an altered record, so it fails like a broken seal."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise ValueError(failure)
    return value


def _audit_metadata(raw) -> dict:
    metadata = _object(raw, BROKEN_EVIDENCE)
    if not isinstance(metadata.get("repository"), str):
        raise ValueError(BROKEN_EVIDENCE)
    return metadata


def _create_tables(conn) -> None:
    ledger_schema.migrate(conn, "audits")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
