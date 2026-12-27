"""Keep the RSI chain inside the encrypted Ledger, one UTF-8 record per row."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path

from review_ledger.models import LedgerError

from . import encrypted_fields
from .contained_files import regular_file
from .encrypted_profile import physical_directory
from .ledger_store import _store

_FIELD = "anaconda_encrypted_journal.line"
_INVALID = "Não foi possível validar o diário RSI. A conversão foi cancelada."
_PENDING = ("Há um diário RSI externo ao banco criptografado. Guarde esse arquivo em local seguro "
            "e retire-o da pasta do perfil antes de continuar.")


def _path(directory: Path) -> Path:
    return directory / "rsi" / "diario.jsonl"


def _manifest(stream):
    info = os.fstat(stream.fileno())
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _stamp(directory: Path):
    try:
        with regular_file(_path(directory), single_link=True) as stream:
            return _manifest(stream)
    except FileNotFoundError:
        return None


def require_no_external_journal(directory: Path) -> None:
    try:
        if _stamp(directory) is None:
            return
    except OSError:
        pass
    raise LedgerError("profile_journal_pending", _PENDING)


class Journal:
    def __init__(self, db):
        self._db = db

    def __iter__(self):
        from .rsi_dataset import IntegrityViolation
        rows = self._db.execute("SELECT seq,line FROM anaconda_encrypted_journal ORDER BY seq")
        for expected, (seq, line) in enumerate(rows):
            if seq != expected or not isinstance(line, str):
                raise IntegrityViolation(f"Diário RSI adulterado na entrada {expected}.")
            try:
                yield encrypted_fields.unseal(self._db, _FIELD, (seq,), line)
            except LedgerError:
                raise IntegrityViolation(f"Diário RSI adulterado na entrada {expected}.") from None

    def append(self, seq: int, line: str, separator: str) -> None:
        if separator:
            raw = self._db.execute("SELECT line FROM anaconda_encrypted_journal WHERE seq=?", (seq - 1,)).fetchone()[0]
            previous = encrypted_fields.unseal(self._db, _FIELD, (seq - 1,), raw)
            updated = encrypted_fields.seal(self._db, _FIELD, (seq - 1,), previous + separator)
            self._db.execute("UPDATE anaconda_encrypted_journal SET line=? WHERE seq=?", (updated, seq - 1))
        block = encrypted_fields.seal(self._db, _FIELD, (seq,), line)
        self._db.execute("INSERT INTO anaconda_encrypted_journal(seq,line) VALUES (?,?)", (seq, block))


@contextmanager
def opened(directory: Path, *, create: bool):
    store = _store(physical_directory(directory))
    require_no_external_journal(store.data_dir)
    if create:
        with store.connect() as db, store.transaction(db):
            yield Journal(db)
    else:
        with store.read_only() as db:
            db.execute("BEGIN")
            store._checked_version(db)
            yield Journal(db)


def migrate(db, directory: Path):
    """Copy and verify the chain while the original file is still in place."""
    from .rsi import _chain, IntegrityViolation
    path = _path(directory)
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE anaconda_encrypted_journal(seq INTEGER PRIMARY KEY, line TEXT NOT NULL)")
    stamp = None
    try:
        try:
            with regular_file(path, single_link=True) as stream:
                stamp = _manifest(stream)
                rows = ((seq, encrypted_fields.seal(db, _FIELD, (seq,), line.decode("utf-8")))
                        for seq, line in enumerate(stream))
                db.executemany("INSERT INTO anaconda_encrypted_journal(seq,line) VALUES (?,?)", rows)
                _chain(path, stream=Journal(db))
        except FileNotFoundError:
            if stamp is not None:
                raise
        if _stamp(directory) != stamp:
            raise LedgerError("profile_journal", _INVALID)
    except (OSError, UnicodeError, IntegrityViolation):
        raise LedgerError("profile_journal", _INVALID) from None
    db.execute("COMMIT")
    return stamp


def confirm_original(directory: Path, stamp) -> None:
    if _stamp(directory) != stamp:
        raise LedgerError("profile_journal", _INVALID)


def finish(directory: Path, stamp) -> None:
    """Only remove the single original we verified, after the database was published."""
    try:
        if _stamp(directory) == stamp:
            if stamp is not None:
                _path(directory).unlink()
            return
    except OSError:
        pass
    raise LedgerError("profile_journal_pending", _PENDING)
