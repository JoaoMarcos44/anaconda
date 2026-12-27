"""Explicit local storage for confidential text in an unlocked, two-layer profile."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_hex

from review_ledger.models import LedgerError

from . import encrypted_fields, encrypted_profile
from .ledger_store import _has_table, _now, _store
from .locking import audit_lock


_LIMIT = 64 * 1024
_FIELD = "anaconda_vault.payload"
_REQUIRED = "The vault requires an unlocked profile with both encryption layers."
_TEXT = "Enter one or more nonblank texts without NUL characters, up to 64 KiB of UTF-8 in total."
_INVALID = "The stored vault entry is invalid."
_MISSING = "No vault entry has that ID."


@dataclass(frozen=True, slots=True)
class Entry:
    id: str
    created_at: str


def _checked(store, conn):
    """Validate both layers and ownership in the transaction that will use them."""
    if not encrypted_fields.active(conn):
        raise LedgerError("vault_required", _REQUIRED)
    encrypted_fields.require_key(conn)
    store._checked_version(conn)
    return conn


@contextmanager
def _opened(data_dir: Path, *, write: bool = False):
    if not encrypted_profile.protected(data_dir):
        raise LedgerError("vault_required", _REQUIRED)
    store = _store(data_dir)
    if write:
        with audit_lock(store.data_dir), store.connect() as conn, store.transaction(conn):
            yield _checked(store, conn)
        return
    with store.read_only() as conn:
        conn.execute("BEGIN")
        yield _checked(store, conn)


def require(data_dir: Path) -> None:
    """Check the session and profile before asking the user for any text."""
    with _opened(data_dir):
        pass


def _size(text: str) -> int:
    if type(text) is str and len(text) <= _LIMIT and text.strip() and "\0" not in text:
        try:
            return len(text.encode("utf-8"))
        except UnicodeEncodeError:
            pass
    return 0


def save(data_dir: Path, texts: tuple[str, ...]) -> tuple[str, ...]:
    """Store a complete batch and return identifiers in the original input order."""
    if type(texts) is not tuple or not texts or len(texts) > _LIMIT:
        raise LedgerError("vault_text", _TEXT)
    remaining = _LIMIT
    for text in texts:
        size = _size(text)
        if not 0 < size <= remaining:
            raise LedgerError("vault_text", _TEXT)
        remaining -= size

    ids = []
    with _opened(data_dir, write=True) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_vault (
            id TEXT PRIMARY KEY NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL
        )""")
        for text in texts:
            ident = token_hex(16)
            payload = encrypted_fields.seal(conn, _FIELD, (ident,), text)
            conn.execute("INSERT INTO anaconda_vault (id, created_at, payload) VALUES (?, ?, ?)",
                         (ident, _now(), payload))
            ids.append(ident)
    return tuple(ids)


def _valid_id(ident: str) -> bool:
    return type(ident) is str and len(ident) == 32 and all(c in "0123456789abcdef" for c in ident)


def _entry(ident, timestamp) -> Entry:
    if _valid_id(ident) and type(timestamp) is str:
        try:
            date = datetime.fromisoformat(timestamp)
        except ValueError:
            pass
        else:
            if date.tzinfo == timezone.utc and date.isoformat() == timestamp:
                return Entry(ident, timestamp)
    raise LedgerError("vault_record", _INVALID)


def entries(data_dir: Path) -> tuple[Entry, ...]:
    """List identifiers and UTC dates in insertion order, newest first."""
    with _opened(data_dir) as conn:
        if not _has_table(conn, "anaconda_vault"):
            return ()
        rows = conn.execute("SELECT id, created_at FROM anaconda_vault ORDER BY rowid DESC")
        return tuple(_entry(*row) for row in rows)


def _require_lookup(conn, ident: str) -> None:
    if not _valid_id(ident):
        raise LedgerError("vault_id", "Use the full vault ID of 32 lowercase hexadecimal digits.")
    if not _has_table(conn, "anaconda_vault"):
        raise LedgerError("vault_missing", _MISSING)


def reveal(data_dir: Path, ident: str) -> str:
    with _opened(data_dir) as conn:
        _require_lookup(conn, ident)
        row = conn.execute("SELECT payload FROM anaconda_vault WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise LedgerError("vault_missing", _MISSING)
        text = encrypted_fields.unseal(conn, _FIELD, (ident,), row[0])
        if not 0 < _size(text) <= _LIMIT:
            raise LedgerError("vault_record", _INVALID)
        return text


def remove(data_dir: Path, ident: str) -> None:
    with _opened(data_dir, write=True) as conn:
        _require_lookup(conn, ident)
        if conn.execute("DELETE FROM anaconda_vault WHERE id=?", (ident,)).rowcount != 1:
            raise LedgerError("vault_missing", _MISSING)
