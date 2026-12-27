"""Malformed optional selections must not prevent restoring the other choices."""
import pytest

from anaconda_harness import console_preferences as preferences
from anaconda_harness import encrypted_profile
from anaconda_harness.ledger_store import _store


@pytest.mark.parametrize(("kind", "expected"), [
    ("model", {"skill": "code-review"}),
    ("skill", {"model": "test-model", "effort": "high"}),
])
@pytest.mark.parametrize("raw", [b"\xff", b"\xed\xa0\x80", b" " * 65536 + b"\xfe"],
                         ids=["bad-byte", "surrogate", "oversized"])
def test_invalid_utf8_text_is_ignored_per_selection(tmp_path, kind, expected, raw):
    preferences.save_model(tmp_path, "codex", "test-model", "high")
    preferences.save_skill(tmp_path, "codex", "code-review")
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE ledger_meta SET value=CAST(? AS TEXT) WHERE key=?",
                     (raw, f"anaconda_console_preferences:codex:{kind}"))
    before = store.path.read_bytes()
    assert preferences.load(tmp_path, "codex") == expected
    assert store.path.read_bytes() == before


@pytest.mark.parametrize(("raw", "valid"), [
    (b'{"skill":"code-review"}', False),
    ('{"skill":"code-review"}\0ignored', False),
    ('{"skill":"code-review"}'.ljust(1025), False),
    ('{"skill":"code-review"}'.ljust(1024), True),
], ids=["blob", "embedded-nul", "too-long", "exact-limit"])
def test_only_complete_text_values_within_the_limit_are_restored(tmp_path, raw, valid):
    preferences.save_skill(tmp_path, "codex", "code-review")
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE ledger_meta SET value=? WHERE key='anaconda_console_preferences:codex:skill'", (raw,))
    assert preferences.load(tmp_path, "codex") == ({"skill": "code-review"} if valid else {})


def test_oversize_value_never_reaches_python_decoder(tmp_path, monkeypatch):
    preferences.save_skill(tmp_path, "codex", "code-review")
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE ledger_meta SET value=? WHERE key='anaconda_console_preferences:codex:skill'",
                     ('{"skill":"code-review"}\0' + " " * 65536,))
    decode = preferences._preference_text

    def bounded(raw):
        assert len(raw) <= 4096
        return decode(raw)

    monkeypatch.setattr(preferences, "_preference_text", bounded)
    assert preferences.load(tmp_path, "codex") == {}


def test_invalid_utf8_preference_does_not_report_authentication_failure(tmp_path):
    password = "synthetic passphrase for isolated test"
    encrypted_profile.protect(tmp_path, password)
    with encrypted_profile.unlock(tmp_path, password):
        preferences.save_model(tmp_path, "codex", "test-model", None)
        preferences.save_skill(tmp_path, "codex", "code-review")
        store = _store(tmp_path)
        with store.connect() as conn, store.transaction(conn):
            conn.execute("UPDATE ledger_meta SET value=CAST(x'FF' AS TEXT) "
                         "WHERE key='anaconda_console_preferences:codex:skill'")
        assert preferences.load(tmp_path, "codex") == {"model": "test-model", "effort": None}
