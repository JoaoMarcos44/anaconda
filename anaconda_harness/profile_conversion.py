"""Create a verified SQLCipher Ledger in the profile directory before replacing the database."""
from contextlib import closing, suppress
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from review_ledger.models import LedgerError

from . import encrypted_fields, encrypted_journal, ledger_schema
from .contained_files import regular_file
from .encrypted_profile import (
    _DATABASE, _FORMAT, _MARKER, _authenticate, _database, _marked, physical_directory, protected, single_layer,
)
from .ledger_store import _has_table, _store, damaged_database, storage_failure
from .locking import audit_lock

_CHANGED = "O perfil mudou durante a conversão. Feche os outros programas e tente novamente."
_INVALID = "A verificação da cópia criptografada falhou. O histórico anterior foi preservado."
_SIDECARS = ("-journal", "-wal", "-shm")


def interrupted(data_dir: Path) -> bool:
    """A marker and the original SQLite header mean publication never completed."""
    directory = physical_directory(data_dir)
    if not _marked(directory):
        return False
    with regular_file(directory / _DATABASE, single_link=True) as stream:
        return stream.read(16) == b"SQLite format 3\0"


def _stamp(path: Path):
    for suffix in _SIDECARS:
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise LedgerError("profile_busy", _CHANGED)
    try:
        with regular_file(path, single_link=True) as stream:
            info = os.fstat(stream.fileno())
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, stream.read(20)
    except FileNotFoundError:
        return None


def _verify(db) -> None:
    if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise LedgerError("profile_verification", _INVALID)


def _original(store) -> int:
    # Query only. In particular, do not upgrade a legacy schema in the original.
    with damaged_database(store.path), closing(sqlite3.connect(
        store.path.as_uri() + "?mode=ro", uri=True, timeout=2, isolation_level=None,
    )) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return _validate_source(store, db)


def _validate_source(store, db) -> int:
    version = store._checked_version(db)
    if _has_table(db, "anaconda_schema_versions"):
        for component in ledger_schema.MIGRATIONS:
            ledger_schema.writable_version(db, component)
    _verify(db)
    return version


def _copy(db, store, version: int) -> None:
    # Empty KEY applies only to the existing plaintext source. The main database
    # was keyed before its first write. SQLCipher export does not copy header fields.
    db.execute("ATTACH DATABASE ? AS previous KEY ''", (store.path.as_uri() + "?mode=rw",))
    db.execute("BEGIN EXCLUSIVE")
    if db.execute("PRAGMA previous.user_version").fetchone()[0] != version:
        raise LedgerError("profile_busy", _CHANGED)
    app_id = db.execute("PRAGMA previous.application_id").fetchone()[0]
    db.execute("SELECT sqlcipher_export('main','previous')").fetchone()
    db.execute(f"PRAGMA main.user_version={version}")
    db.execute(f"PRAGMA main.application_id={app_id}")
    db.execute("COMMIT")
    db.execute("DETACH DATABASE previous")


def _upgrade(store, target: Path, secret: bytearray) -> None:
    """Work only on ciphertext. An interrupted marker update must not seal the same data twice."""
    encrypted_journal.require_no_external_journal(store.data_dir)
    with regular_file(store.path, single_link=True) as src, regular_file(target, update=True, single_link=True) as dst:
        shutil.copyfileobj(src, dst)
    with _database(target, "ro", secret) as db:
        _authenticate(db)
        version = _validate_source(store, db)
        if not _has_table(db, "anaconda_encrypted_journal"):
            raise LedgerError("profile_verification", _INVALID)
        layered = encrypted_fields.installed(db)
    if not layered:
        with _database(target, "rw", secret) as db:
            db.execute("PRAGMA synchronous=FULL")
            encrypted_fields.initialize(db, secret)
    _verify_copy(store, target, secret, version)


def _build(store, target: Path, secret: bytearray, version: int | None):
    with _database(target, "rw", secret) as db:
        db.execute("PRAGMA synchronous=FULL")
        if version is None:
            db.execute("PRAGMA foreign_keys=ON")
            store._initialize(db)
        else:
            _copy(db, store, version)
        encrypted_fields.initialize(db, secret)
        journal = encrypted_journal.migrate(db, store.data_dir)
    _verify_copy(store, target, secret, version)
    return journal


def _verify_copy(store, target, secret, version) -> None:
    from .rsi import _chain, IntegrityViolation, journal_path
    with _database(target, "ro", secret) as db:
        _authenticate(db)
        db._field_key = encrypted_fields.load_key(db, secret)
        encrypted_fields.verify(db)
        try:
            _chain(journal_path(store.data_dir), stream=encrypted_journal.Journal(db))
        except IntegrityViolation:
            raise LedgerError("profile_verification", _INVALID) from None
        _verify(db)
        copied = store._checked_version(db)
        if not copied or (version is not None and copied != version):
            raise LedgerError("profile_verification", _INVALID)
    with regular_file(target, update=True, single_link=True) as stream:
        os.fsync(stream.fileno())


def _sync_directory(directory: Path) -> None:
    if os.name == "posix":
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _update_marker(directory: Path) -> None:
    fd, name = tempfile.mkstemp(dir=directory, prefix=".anaconda-encrypt-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_FORMAT)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, directory / _MARKER)
        _sync_directory(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name)


def _publish(store, target: Path, previous, marked: bool, journal) -> None:
    marker = store.data_dir / _MARKER
    created = False
    try:
        if not marked:
            with regular_file(marker, create=True, exclusive=True, single_link=True) as stream:
                created = True
                stream.write(_FORMAT)
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(store.data_dir)
        if _stamp(store.path) != previous:
            raise LedgerError("profile_busy", _CHANGED)
        encrypted_journal.confirm_original(store.data_dir, journal)
        os.replace(target, store.path)
        _sync_directory(store.data_dir)
        if marked and single_layer(store.data_dir):
            _update_marker(store.data_dir)
        encrypted_journal.finish(store.data_dir, journal)
        if journal is not None:
            _sync_directory(store.data_dir / "rsi")
    except BaseException:
        # Never discard the marker if the replacement took effect, even if the
        # process was interrupted immediately after the system call returned.
        if created and target.exists() and _stamp(store.path) == previous:
            marker.unlink()
        raise


def convert(directory: Path, secret: bytearray) -> None:
    store = _store(directory)
    try:
        with audit_lock(directory):
            marked = _marked(directory)
            if marked:
                protected(directory)
            previous = _stamp(store.path)
            if marked and previous is None:
                raise LedgerError("profile_busy", _CHANGED)
            upgrade = marked and not previous[-1].startswith(b"SQLite format 3\0")
            if upgrade and not single_layer(directory):
                raise LedgerError("profile_encrypted", "Este perfil já está criptografado.")
            if previous and not upgrade and 2 in previous[-1][18:20]:
                raise LedgerError("profile_busy", _CHANGED)
            version = _original(store) if previous and not upgrade else None
            fd, temporary = tempfile.mkstemp(dir=directory, prefix=".anaconda-encrypt-")
            os.close(fd)
            target = Path(temporary)
            try:
                if upgrade:
                    _upgrade(store, target, secret)
                    journal = None
                else:
                    journal = _build(store, target, secret, version)
                _publish(store, target, previous, marked, journal)
            finally:
                for path in [target, *(Path(temporary + suffix) for suffix in _SIDECARS)]:
                    with suppress(FileNotFoundError):
                        path.unlink()
    except sqlite3.OperationalError as exc:
        raise storage_failure(exc, store.path) from None
    except OSError:
        raise LedgerError("profile_conversion", "Não foi possível converter o perfil. Confira a pasta e o espaço livre.") from None
