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


_PATIENCE = 4  # each attempt already waits two seconds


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


def storage_failure(exc: sqlite3.OperationalError, path: Path) -> LedgerError:
    """What stopped the local history, and what the person can do about it."""
    text = str(exc)
    if "locked" in text or "busy" in text:
        failure = LedgerError("storage_busy", f"Outro programa está usando o histórico local: {path}. Espere alguns segundos e tente de novo.")
        failure.reason = "outro programa está usando o histórico local"
    elif "full" in text:
        failure = LedgerError("storage_error", f"O disco está cheio, e o histórico local não pôde ser gravado: {path}. Libere espaço e tente de novo.")
        failure.reason = "o disco está cheio"
    elif "readonly" in text or "unable to open" in text:
        failure = LedgerError("storage_error", f"O histórico local não pode ser gravado: {path}. Confira as permissões da pasta e se o disco está só para leitura.")
        failure.reason = "a pasta do histórico não aceita gravação"
    else:
        failure = LedgerError("storage_error", f"O histórico local não respondeu: {path}. Tente de novo. Se continuar, confira o disco.")
        failure.reason = "o histórico local não respondeu"
    return failure


class _Store(Store):
    """The Ledger store; opening it in the default ``.anaconda/`` folder also keeps that folder out of Git."""

    def _schema_version(self, conn):
        try:
            return super()._schema_version(conn)
        except LedgerError as exc:
            if exc.code != "profile_mismatch":
                raise
            raise LedgerError(exc.code, f"O histórico local em {self.data_dir} foi criado em outra pasta. Se você moveu, renomeou ou copiou o projeto, "
                              "abra o console do anaconda nele e responda sim para continuar com esse histórico. Para começar outro, mova essa pasta para outro lugar.") from exc

    @contextmanager
    def connect(self):
        self._directory()  # The folder must exist before its .gitignore, and that before the database.
        ignore_default_profile(Path(self.data_dir))
        try:
            with damaged_database(self.path), super().connect() as connection:
                yield connection
        except sqlite3.OperationalError as exc:
            raise storage_failure(exc, self.path) from exc
        except LedgerError as exc:
            if isinstance(exc.__cause__, sqlite3.OperationalError) and exc.code in {"storage_busy", "storage_error"}:
                raise storage_failure(exc.__cause__, self.path) from exc.__cause__
            raise


def patiently(action):
    """Save what a provider already answered. Another program can hold the history for longer than one wait of SQLite."""
    for _ in range(_PATIENCE):
        try:
            return action()
        except LedgerError as exc:
            if exc.code != "storage_busy":
                raise
    return action()


def profile_key(folder: str) -> str:
    """The name of a history folder inside its own database."""
    return hashlib.sha256(folder.encode()).hexdigest()


def _store(data_dir: Path) -> Store:
    data_dir = Path(data_dir)
    return _Store(data_dir, profile_key(str(data_dir.resolve())))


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
