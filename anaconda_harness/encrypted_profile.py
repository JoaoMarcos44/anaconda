"""SQLCipher 4 profiles. Only a live, profile-bound foreground session holds the passphrase."""
from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import os
from pathlib import Path
import sqlite3

from review_ledger.models import LedgerError

from . import encrypted_fields
from .contained_files import regular_file

_MARKER = ".anaconda-sqlcipher"
_SINGLE = b"ANACONDA SQLCipher 4\n"
_FORMAT = b"ANACONDA SQLCipher 4 + XChaCha20-Poly1305 1\n"
_DATABASE = "review-ledger.sqlite3"
_LOCKED = "Este perfil está criptografado. Abra o Anaconda e digite a senha do perfil."
_INCOMPLETE = "Perfil criptografado incompleto. Restaure a pasta inteira de uma cópia protegida."
_AUTH = "Não foi possível abrir o perfil criptografado. Confira a senha e a integridade do banco."
_DRIVER = "O perfil precisa do SQLCipher 4. Reinstale as dependências do Anaconda."


@dataclass(frozen=True, slots=True)
class _Session:
    directory: Path
    pid: int
    secret: bytearray = field(repr=False)
    field_key: bytearray = field(repr=False)
    envelope: tuple[bytes, bytes] = field(repr=False)


_current: ContextVar[_Session | None] = ContextVar("anaconda_profile", default=None)


def _wipe(secret: bytearray) -> None:
    secret[:] = bytes(len(secret))
    secret.clear()


def _passphrase(password: str) -> bytearray:
    # SQLCipher also recognizes x'...' as a raw key. This interface accepts
    # passphrases only, so every new profile gets its own salt and full KDF.
    if (isinstance(password, str) and len(password) >= 15 and "\0" not in password
            and password[:2].lower() != "x'"):
        try:
            return bytearray(password, "utf-8")
        except UnicodeEncodeError:
            pass
    raise LedgerError("profile_passphrase", "Use uma senha de pelo menos 15 caracteres, sem NUL ou prefixo de chave SQL.")


def _driver():
    try:
        from sqlcipher3 import dbapi2
    except (ImportError, OSError):
        pass
    else:
        if hasattr(dbapi2.Connection, "set_key"):
            return dbapi2
    raise LedgerError("profile_driver", _DRIVER)


def physical_directory(data_dir: Path) -> Path:
    """Resolve system aliases above the profile but preserve its own no-link check."""
    path = Path(data_dir).absolute()
    return path.parent.resolve() / path.name


def _marked(directory: Path) -> bool:
    return _marker_format(directory) is not None


def single_layer(directory: Path) -> bool:
    return _marker_format(directory) == _SINGLE


def _marker_format(directory: Path) -> bytes | None:
    marker = directory / _MARKER
    try:
        marker.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise LedgerError("profile_incomplete", _INCOMPLETE) from None
    try:
        with regular_file(physical_directory(directory) / _MARKER, single_link=True) as stream:
            tag = stream.read(len(_FORMAT) + 1)
            if tag in (_FORMAT, _SINGLE):
                return tag
    except OSError:
        pass
    raise LedgerError("profile_incomplete", _INCOMPLETE)


def _matches(session: _Session | None, directory: Path) -> bool:
    return session is not None and session.directory == directory.resolve()


def protected(data_dir: Path) -> bool:
    """A missing component of a protected profile must not create an empty replacement."""
    directory = Path(data_dir)
    # Avoid resolving aliases and walking the full path on every ordinary read.
    if not _marked(directory):
        if _matches(_current.get(), directory):
            raise LedgerError("profile_incomplete", _INCOMPLETE)
        return False
    directory = physical_directory(directory)
    try:
        with regular_file(directory / _DATABASE, single_link=True) as stream:
            if os.fstat(stream.fileno()).st_size:
                return True
    except OSError:
        pass
    raise LedgerError("profile_incomplete", _INCOMPLETE)


def require_plain_journal(directory: Path) -> None:
    """Without a marker, never create a side journal alongside a non-SQLite file."""
    try:
        with regular_file(physical_directory(directory) / _DATABASE, single_link=True) as stream:
            if stream.read(16) != b"SQLite format 3\0":
                raise LedgerError("profile_incomplete", _INCOMPLETE)
    except FileNotFoundError:
        return


def _configure(db, secret: bytearray) -> None:
    # Native binary binding only. Neither SQL text nor traces contain a password.
    if not secret:
        raise LedgerError("profile_locked", _LOCKED)
    db.set_key(secret)
    db.execute("PRAGMA cipher_log_level=NONE")
    db.execute("PRAGMA cipher_memory_security=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA secure_delete=ON")
    expected = (
        ("cipher", "AES-256-CBC"), ("cipher_use_hmac", "1"),
        ("cipher_hmac_algorithm", "HMAC_SHA512"), ("cipher_kdf_algorithm", "PBKDF2_HMAC_SHA512"),
        ("kdf_iter", "256000"), ("cipher_memory_security", "1"), ("cipher_plaintext_header_size", "0"),
    )
    version = db.execute("PRAGMA cipher_version").fetchone()
    if not version or not version[0].startswith("4.") or any(
        db.execute(f"PRAGMA {option}").fetchone() != (value,) for option, value in expected
    ):
        raise LedgerError("profile_driver", _DRIVER)


@contextmanager
def _database(path: Path, mode: str, secret: bytearray, timeout: float = 2, *, rows: bool = False,
              session: _Session | None = None):
    driver = _driver()

    class ProtectedConnection(driver.Connection):
        _requires_field_key = True

    try:
        with closing(driver.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=timeout,
                                    isolation_level=None, factory=ProtectedConnection)) as db:
            _configure(db, secret)
            if rows:
                db.row_factory = driver.Row
            field_key = session.field_key if session else None
            db._field_key = field_key
            try:
                if session:
                    db._field_envelope = session.envelope
                    encrypted_fields.require_key(db)
                yield db
            finally:
                if db._field_key is not None and db._field_key is not field_key:
                    _wipe(db._field_key)
                db._field_key = None
    except driver.IntegrityError:
        raise LedgerError("integrity_conflict", "Um registro viola as regras do histórico local.") from None
    except driver.OperationalError as exc:
        reason = next((s for s in ("locked", "busy", "full", "readonly", "unable to open") if s in str(exc)), None)
        if reason:
            from .ledger_store import storage_failure
            raise storage_failure(sqlite3.OperationalError(reason), path) from None
        raise LedgerError("profile_authentication", _AUTH) from None
    except driver.Error:
        raise LedgerError("profile_authentication", _AUTH) from None


def _authenticate(db) -> None:
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    # A schema query alone would authenticate only the pages it touches.
    if not db.execute("SELECT 1 FROM ledger_meta LIMIT 1").fetchone() or db.execute(
        "PRAGMA cipher_integrity_check"
    ).fetchone() is not None or db.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
        raise LedgerError("profile_authentication", _AUTH)


def unlock(data_dir: Path, password: str):
    """Verify all stored pages before letting any command run, including a profile move."""
    return _unlocked(physical_directory(data_dir), _passphrase(password))


@contextmanager
def _unlocked(directory: Path, secret: bytearray):
    field_key = None
    try:
        if not protected(directory):
            raise LedgerError("profile_incomplete", _INCOMPLETE)
        from .profile_conversion import interrupted
        if interrupted(directory):
            raise LedgerError("profile_interrupted", "Conversão interrompida. Repita --encrypt-profile para concluir.")
        with _database(directory / _DATABASE, "ro", secret) as db:
            _authenticate(db)
            if single_layer(directory) and not encrypted_fields.installed(db):
                raise LedgerError("profile_upgrade", "Adicione a segunda camada com --encrypt-profile e a senha atual.")
            field_key = encrypted_fields.load_key(db, secret)
            envelope = encrypted_fields.envelope(db)
        from .encrypted_journal import require_no_external_journal
        require_no_external_journal(directory)
        token = _current.set(_Session(directory.resolve(), os.getpid(), secret, field_key, envelope))
        try:
            yield
        finally:
            _current.reset(token)
    finally:
        if field_key is not None:
            _wipe(field_key)
        _wipe(secret)


def connect(path: Path, mode: str, timeout: float, *, rows: bool):
    session = _current.get()
    if (not _matches(session, path.parent) or session.pid != os.getpid() or not session.secret):
        raise LedgerError("profile_locked", _LOCKED)
    return _database(path, mode, session.secret, timeout, rows=rows, session=session)


def protect(data_dir: Path, password: str) -> None:
    """Explicit one-way opt-in. Never generate or store a recovery key."""
    from .profile_conversion import convert
    secret = _passphrase(password)
    del password
    try:
        _driver()
        convert(physical_directory(data_dir), secret)
    finally:
        _wipe(secret)
