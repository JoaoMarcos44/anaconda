"""Use only native libraries and the persistent format, independently from the harness."""
import base64
import json

from nacl import bindings
from nacl.pwhash import argon2id


def open_block(key, block, purpose):
    assert len(block) >= 24 + 16
    return bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(block[24:], purpose, block[:24], key)


def data_key(db, password):
    version, salt, wrapped = db.execute("SELECT version, salt, wrapped FROM anaconda_field_keys").fetchone()
    assert version == 1 and len(salt) == 16 and len(wrapped) == 72
    outer = argon2id.kdf(32, password.encode(), salt, opslimit=3, memlimit=64 * 1024 * 1024)
    data_key = open_block(outer, wrapped, b"anaconda:field-key:1" + salt)
    assert len(data_key) == 32 and data_key != outer
    return salt, data_key


def read_field(key, value, domain, identity):
    assert isinstance(value, str) and value.startswith("ACF1:")
    block = base64.b64decode(value[5:], validate=True)
    aad = json.dumps([1, domain, identity], separators=(",", ":")).encode()
    return open_block(key, block, aad).decode("utf-8")
