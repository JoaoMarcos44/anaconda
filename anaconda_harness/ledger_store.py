"""Shared SQLite storage and schema for local ledger records."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import ntpath
import os
from pathlib import Path
import sqlite3

from review_ledger.models import LedgerError
from review_ledger.storage import MIN_SQLITE_VERSION, Store

from . import encrypted_profile, ledger_schema
from .integrity import BROKEN_EVIDENCE
from .locking import ignore_default_profile
from .privacy import display_path


WINDOWS_FOLDER = "anaconda_windows_folder"
_PRIVATE_PROJECT = "anaconda_private_project"
_PATIENCE = 4  # each attempt already waits two seconds


def _damaged(path: Path, code: str = "storage_corrupt") -> LedgerError:
    return LedgerError(code, f"The local history is damaged: {display_path(str(path))}. Restore a copy of this file, or move "
                       "it away to start a new history. A new history has no saved policy, so set it again.")


@contextmanager
def damaged_database(path: Path):
    """Report a corrupt file as a Ledger error. SQLite raises the bare DatabaseError only for that."""
    try:
        yield
    except sqlite3.DatabaseError as exc:
        if type(exc) is not sqlite3.DatabaseError:
            raise
        raise _damaged(path) from exc


def storage_failure(exc: sqlite3.OperationalError, path: Path) -> LedgerError:
    """What stopped the local history, and what the person can do about it."""
    text = str(exc)
    shown = display_path(str(path))
    if "locked" in text or "busy" in text:
        failure = LedgerError("storage_busy", f"Outro programa está usando o histórico local: {shown}. Espere alguns segundos e tente de novo.")
        failure.reason = "outro programa está usando o histórico local"
    elif "full" in text:
        failure = LedgerError("storage_error", f"O disco está cheio, e o histórico local não pôde ser gravado: {shown}. Libere espaço e tente de novo.")
        failure.reason = "o disco está cheio"
    elif "readonly" in text or "unable to open" in text:
        failure = LedgerError("storage_error", f"O histórico local não pode ser gravado: {shown}. Confira as permissões da pasta e se o disco está só para leitura.")
        failure.reason = "a pasta do histórico não aceita gravação"
    else:
        failure = LedgerError("storage_error", f"O histórico local não respondeu: {shown}. Tente de novo. Se continuar, confira o disco.")
        failure.reason = "o histórico local não respondeu"
    return failure


def valid_profile_key(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


class _Store(Store):
    """The Ledger store; opening it in the default ``.anaconda/`` folder also keeps that folder out of Git."""

    def _private_project(self, owner, project, key):
        """Bind an opaque project to the relative position of a profile inside it."""
        try:
            relative = self.data_dir.resolve().parent.relative_to(project).as_posix()
        except ValueError:
            return None
        return profile_key("\0".join((owner, key, relative)))

    def remember_private_project(self, conn, project, key):
        if key.startswith("sha256:") and (value := self._private_project(self.profile_key, project, key)):
            conn.execute("INSERT INTO ledger_meta(key, value) VALUES (?, ?) ON CONFLICT(key) "
                         "DO UPDATE SET value=excluded.value WHERE value<>excluded.value", (_PRIVATE_PROJECT, value))

    def matches_private_project(self, conn, owner, project, key):
        expected = self._private_project(owner, project, key)
        row = conn.execute("SELECT value FROM ledger_meta WHERE key=?", (_PRIVATE_PROJECT,)).fetchone()
        return expected is not None and row is not None and row[0] == expected

    def record_windows_folder(self, conn):
        """Keep the normalized identity used by policies without storing a second copy of the path."""
        if os.name == "nt":
            digest = windows_folder_key(self.profile_key, str(self.data_dir.resolve()))
            conn.execute("INSERT INTO ledger_meta(key, value) VALUES (?, ?) ON CONFLICT(key) "
                         "DO UPDATE SET value=excluded.value WHERE value<>excluded.value", (WINDOWS_FOLDER, digest))

    @contextmanager
    def transaction(self, conn):
        with super().transaction(conn):
            before = conn.total_changes
            yield conn
            if conn.total_changes != before:
                self.record_windows_folder(conn)

    def _schema_version(self, conn):
        try:
            version = super()._schema_version(conn)
            # Only a writer initializing a new profile should see an empty database.
            if not version and conn.execute("PRAGMA query_only").fetchone()[0]:
                raise _damaged(self.path)
            return version
        except LedgerError as exc:
            if exc.code != "profile_mismatch":
                raise
            row = conn.execute("SELECT value FROM ledger_meta WHERE key='profile_key'").fetchone()
            if not row or not valid_profile_key(row[0]):
                raise _damaged(self.path, exc.code) from exc
            raise LedgerError(exc.code, f"O histórico local em {display_path(str(self.data_dir))} foi criado em outra pasta. Se você moveu, renomeou ou copiou o projeto, "
                              "abra o console do anaconda nele e responda sim para continuar com esse histórico. Para começar outro, mova essa pasta para outro lugar.") from exc

    @contextmanager
    def open_existing(self, mode: str, timeout: float, *, rows: bool = False):
        if encrypted_profile.protected(self.data_dir):
            with encrypted_profile.connect(self.path, mode, timeout, rows=rows) as db:
                yield db
            return
        with closing(sqlite3.connect(
            self.path.as_uri() + "?mode=" + mode, uri=True, timeout=timeout, isolation_level=None,
        )) as db:
            if rows:
                db.row_factory = sqlite3.Row
            yield db

    @contextmanager
    def _writing(self):
        if not encrypted_profile.protected(self.data_dir):
            with super().connect() as db:
                yield db
            return
        self._preflight_journal()
        with encrypted_profile.connect(self.path, "rw", self.busy_timeout_ms / 1000, rows=True) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
            db.execute("PRAGMA synchronous=FULL")
            self._journal_mode(db)
            self._initialize(db)
            yield db

    @contextmanager
    def read_only(self):
        """Open an existing database without initializing or migrating it.

        The caller checks the profile and schema inside its read transaction.
        """
        if self.data_dir.is_symlink() or self.path.is_symlink():
            raise LedgerError("unsafe_path", "Ledger path must not be a symlink")
        if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
            raise LedgerError("unsupported_sqlite", "SQLite 3.35 or newer is required")
        self._preflight_journal()
        try:
            with damaged_database(self.path), self.open_existing("ro", self.busy_timeout_ms / 1000, rows=True) as conn:
                conn.execute("PRAGMA query_only=ON")
                self._journal_mode(conn)
                yield conn
        except sqlite3.OperationalError as exc:
            if "unable to open" in str(exc):
                raise LedgerError("storage_error", f"Não foi possível abrir o histórico local em {display_path(str(self.path))}. "
                                  "Confira se o arquivo existe e se você tem permissão de leitura.") from exc
            raise storage_failure(exc, self.path) from exc

    @contextmanager
    def connect(self):
        self._directory()  # The folder must exist before its .gitignore, and that before the database.
        ignore_default_profile(Path(self.data_dir))
        try:
            with damaged_database(self.path), self._writing() as connection:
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


def windows_folder_key(owner: str, folder: str) -> str:
    """Bind the normalized spelling to the exact identity of this profile, including after a move."""
    return profile_key(owner + "\0" + ntpath.normcase(folder))


def _store(data_dir: Path) -> _Store:
    data_dir = Path(data_dir)
    store = _Store(data_dir, profile_key(str(data_dir.resolve())))
    if not store.path.exists():
        encrypted_profile.protected(data_dir)  # Never infer a fresh policy from a lost encrypted database.
    return store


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
