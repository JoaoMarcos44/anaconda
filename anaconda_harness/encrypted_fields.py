"""Record encryption inside SQLCipher. Only explicitly selected payloads use this layer."""
from __future__ import annotations

import base64
from functools import cache
import json
import secrets

from review_ledger.models import LedgerError

_PREFIX = "ACF1:"
_WRAP_CONTEXT = b"anaconda:field-key:1"
_INVALID = "Não foi possível autenticar os registros protegidos. Confira a integridade do perfil."
_MISSING = "A proteção dos registros precisa do PyNaCl. Reinstale as dependências do Anaconda."
_KDF_LIMIT = "Não há recursos suficientes para abrir a chave do perfil com Argon2id."

# Only constants from this list are used as SQL identifiers. The associated data
# for mutable repository names remains stable when a profile is moved.
_PAYLOADS = (
    ("anaconda_audits", ("audit_id",), ("report_json",)),
    ("anaconda_provider_receipts", ("receipt_id",), ("data_json",)),
    ("anaconda_findings", ("finding_id",), ("identity_json",)),
    ("anaconda_audit_findings", ("audit_id", "finding_id"), ("finding_json",)),
    ("anaconda_patches", ("id",), ("arquivos", "recibo_provedor", "desfechos", "motivo", "transicoes")),
    ("anaconda_claim_records", ("audit_id", "record_key"), ("record_json",)),
    ("anaconda_finding_events", ("finding_id",), ("note",)),
    ("anaconda_investigations", ("investigation_id",), ("state_json",)),
    ("anaconda_investigation_revisions", ("investigation_id", "revision"), ("event_json", "checkpoint_json")),
    ("anaconda_scope_policy", (), ("allow_json", "deny_json")),
    ("anaconda_session_state", (), ("scope", "read_path", "objective")),
    ("anaconda_encrypted_journal", ("seq",), ("line",)),
    ("anaconda_vault", ("id",), ("payload",)),
    ("ledger_meta", ("key",), ("value",)),  # Only the map of previous locations.
)


@cache
def _sodium():
    try:
        from nacl import bindings, exceptions
        from nacl.pwhash import argon2id
        return bindings, exceptions, argon2id
    except (ImportError, OSError):
        raise LedgerError("profile_driver", _MISSING) from None


def _invalid() -> LedgerError:
    return LedgerError("profile_record", _INVALID)


def _derive(secret: bytearray, salt: bytes) -> bytes:
    _, _, argon2id = _sodium()
    try:
        return argon2id.kdf(32, bytes(secret), salt, opslimit=3, memlimit=64 * 1024 * 1024)
    except (MemoryError, RuntimeError, ValueError):
        raise LedgerError("profile_resources", _KDF_LIMIT) from None


def _encrypt(key, data: bytes, context: bytes) -> bytes:
    sodium, _, _ = _sodium()
    nonce = secrets.token_bytes(sodium.crypto_aead_xchacha20poly1305_ietf_NPUBBYTES)
    return nonce + sodium.crypto_aead_xchacha20poly1305_ietf_encrypt(data, context, nonce, bytes(key))


def _decrypt(key, block: bytes, context: bytes) -> bytes:
    sodium, errors, _ = _sodium()
    n = sodium.crypto_aead_xchacha20poly1305_ietf_NPUBBYTES
    if len(block) < n + sodium.crypto_aead_xchacha20poly1305_ietf_ABYTES:
        raise _invalid()
    try:
        return sodium.crypto_aead_xchacha20poly1305_ietf_decrypt(block[n:], context, block[:n], bytes(key))
    except (errors.CryptoError, ValueError):
        raise _invalid() from None


def active(conn) -> bool:
    return getattr(type(conn), "_requires_field_key", False) is True


def _key(conn) -> bytearray:
    key = getattr(conn, "_field_key", None)
    if not isinstance(key, bytearray) or len(key) != 32:
        raise _invalid()
    return key


def _context(field: str, identity: tuple) -> bytes:
    return json.dumps([1, field, identity], separators=(",", ":"), allow_nan=False).encode("ascii")


def seal(conn, field: str, identity: tuple, value: str | None) -> str | None:
    if not active(conn) or value is None:
        return value
    if not isinstance(value, str):
        raise _invalid()
    block = _encrypt(_key(conn), value.encode("utf-8"), _context(field, identity))
    return _PREFIX + base64.b64encode(block).decode("ascii")


def unseal(conn, field: str, identity: tuple, value: str | None) -> str | None:
    if not active(conn) or value is None:
        return value
    if not isinstance(value, str) or not value.startswith(_PREFIX):
        raise _invalid()
    try:
        payload = value[len(_PREFIX):]
        block = base64.b64decode(payload, validate=True)
        if base64.b64encode(block).decode("ascii") != payload:
            raise _invalid()
        return _decrypt(_key(conn), block, _context(field, identity)).decode("utf-8")
    except (ValueError, UnicodeError):
        raise _invalid() from None


def installed(db) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='anaconda_field_keys'").fetchone() is not None


def envelope(db) -> tuple[bytes, bytes]:
    if not installed(db):
        raise _invalid()
    rows = db.execute("SELECT version,salt,wrapped FROM anaconda_field_keys LIMIT 2").fetchall()
    if len(rows) != 1:
        raise _invalid()
    version, salt, wrapped = rows[0]
    if (type(version) is not int or version != 1 or not isinstance(salt, bytes) or len(salt) != 16
            or not isinstance(wrapped, bytes) or len(wrapped) != 72):
        raise _invalid()
    return salt, wrapped


def load_key(db, secret: bytearray) -> bytearray:
    salt, wrapped = envelope(db)
    return bytearray(_decrypt(_derive(secret, salt), wrapped, _WRAP_CONTEXT + salt))


def require_key(db) -> None:
    """An open session may not write with a key from a replaced profile."""
    _key(db)
    if getattr(db, "_field_envelope", None) != envelope(db):
        raise _invalid()


def _records(db):
    for table, ids, fields in _PAYLOADS:
        columns = {r[1] for r in db.execute(f"PRAGMA main.table_info({table})")}
        if not columns:
            continue
        # Earlier session schemas omit newer optional columns.
        names = tuple(name for name in fields if name in columns)
        if not names:
            continue
        selected = ",".join((*ids, *names))
        where = " WHERE key='anaconda_moved_from'" if table == "ledger_meta" else ""
        rows = db.execute(f"SELECT rowid,{selected} FROM {table}{where} ORDER BY rowid")
        for row in rows:
            yield table, row[0], tuple(row[1:1 + len(ids)]), names, row[1 + len(ids):]


def initialize(db, secret: bytearray) -> None:
    """Protect a staged copy. Never interpret existing plaintext as an encrypted envelope."""
    if installed(db):
        raise _invalid()
    salt = secrets.token_bytes(16)
    db._field_key = bytearray(secrets.token_bytes(32))
    wrapped = _encrypt(_derive(secret, salt), bytes(_key(db)), _WRAP_CONTEXT + salt)
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE anaconda_field_keys(version INTEGER PRIMARY KEY, salt BLOB NOT NULL, wrapped BLOB NOT NULL)")
    db.execute("INSERT INTO anaconda_field_keys VALUES (1,?,?)", (salt, wrapped))
    for table, rowid, identity, names, values in _records(db):
        encrypted = [seal(db, f"{table}.{name}", identity, text) for name, text in zip(names, values, strict=True)]
        assignments = ",".join(name + "=?" for name in names)
        db.execute(f"UPDATE {table} SET {assignments} WHERE rowid=?", (*encrypted, rowid))
    db.execute("COMMIT")


def verify(db) -> None:
    for table, _, identity, names, values in _records(db):
        for name, value in zip(names, values, strict=True):
            unseal(db, f"{table}.{name}", identity, value)
