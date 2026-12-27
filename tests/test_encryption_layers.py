"""Open just the outer database and independently verify the second layer."""
import base64
from contextlib import closing
import json

import pytest
from review_ledger.models import LedgerError
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import encrypted_profile, rsi
from tests.field_oracle import data_key, open_block

PASSPHRASE = "teste sintético de duas camadas 🧪"
CANARY = "amostra-de-diario-9eb206"
DATABASE = "review-ledger.sqlite3"


def _raw(profile):
    db = driver.connect(str(profile / DATABASE), isolation_level=None)
    db.set_key(PASSPHRASE.encode())
    return closing(db)


@pytest.mark.parametrize("migrate", [True, False])
def test_journal_is_still_encrypted_with_sqlcipher_already_open(tmp_path, migrate):
    if migrate:
        rsi.record(tmp_path, "inicio", {"tag": CANARY})
    encrypted_profile.protect(tmp_path, PASSPHRASE)
    with encrypted_profile.unlock(tmp_path, PASSPHRASE):
        if not migrate:
            rsi.record(tmp_path, "inicio", {"tag": CANARY})
        rsi.record(tmp_path, "fim", {"tag": CANARY})
        with rsi.journal_stream(rsi.journal_path(tmp_path)) as stream:
            expected = list(stream)
        assert len(expected) == 2 and all(CANARY in s for s in expected)
    with _raw(tmp_path) as db:
        actual = db.execute("SELECT seq,line FROM anaconda_encrypted_journal ORDER BY seq").fetchall()
        assert len(actual) == 2 and CANARY not in str(actual)
        assert all(raw.startswith("ACF1:") for seq, raw in actual)
        salt, key = data_key(db, PASSPHRASE)
        nonces = set()
        for seq, raw in actual:
            block = base64.b64decode(raw[5:], validate=True)
            nonces.add(block[:24])
            aad = json.dumps([1, "anaconda_encrypted_journal.line", [seq]], separators=(",", ":")).encode()
            assert open_block(key, block, aad) == expected[seq].encode("utf-8")
        assert len(nonces) == 2
    assert not rsi.journal_path(tmp_path).exists()


def test_equal_passwords_and_records_have_independent_salts_keys_and_outputs(tmp_path):
    profiles = [tmp_path / "first", tmp_path / "other"]
    keys, salts, values = set(), set(), set()
    rsi.record(profiles[0], "inicio", {"tag": CANARY})
    other = rsi.journal_path(profiles[1])
    other.parent.mkdir(parents=True)
    other.write_bytes(rsi.journal_path(profiles[0]).read_bytes())
    for profile in profiles:
        encrypted_profile.protect(profile, PASSPHRASE)
        with _raw(profile) as db:
            salts_and_key = data_key(db, PASSPHRASE)
            salts.add(salts_and_key[0])
            keys.add(salts_and_key[1])
            values.add(db.execute("SELECT line FROM anaconda_encrypted_journal").fetchone()[0])
    assert len(keys) == len(salts) == len(values) == 2


@pytest.mark.parametrize("missing", [False, True])
def test_incomplete_or_damaged_inner_envelope_refuses_the_entire_session(tmp_path, missing):
    encrypted_profile.protect(tmp_path, PASSPHRASE)
    with _raw(tmp_path) as db:
        if missing:
            db.execute("DELETE FROM anaconda_field_keys")
        else:
            db.execute("UPDATE anaconda_field_keys SET wrapped=zeroblob(72)")
    before = (tmp_path / DATABASE).read_bytes()
    with pytest.raises(LedgerError) as error:
        with encrypted_profile.unlock(tmp_path, PASSPHRASE):
            pytest.fail("opening the database alone must never authorize a session")
    assert error.value.code == "profile_record"
    assert CANARY not in str(error.value) and PASSPHRASE not in str(error.value)
    assert (tmp_path / DATABASE).read_bytes() == before


def test_inner_record_authentication_rejects_a_different_row_before_append(tmp_path):
    encrypted_profile.protect(tmp_path, PASSPHRASE)
    with encrypted_profile.unlock(tmp_path, PASSPHRASE):
        rsi.record(tmp_path, "inicio", {"tag": CANARY})
        rsi.record(tmp_path, "fim", {"tag": CANARY})
    with _raw(tmp_path) as db:
        db.execute("UPDATE anaconda_encrypted_journal SET line=(SELECT line FROM anaconda_encrypted_journal WHERE seq=1) WHERE seq=0")
    with encrypted_profile.unlock(tmp_path, PASSPHRASE):
        with pytest.raises(rsi.IntegrityViolation, match="entrada 0"):
            rsi.record(tmp_path, "fim", {})
    with _raw(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM anaconda_encrypted_journal").fetchone() == (2,)
