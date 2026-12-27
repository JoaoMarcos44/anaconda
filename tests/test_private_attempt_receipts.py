"""Receipt metadata must not become another copy of a prompt or a provider diagnostic."""
from __future__ import annotations

from contextlib import contextmanager
import json
from uuid import uuid4

import pytest

from anaconda_harness import ledger, prompt_privacy
from anaconda_harness.review import ProviderError


_BINDING = {"selection_id": "sel_1", "commit": "fa" * 20, "provider": "fixture", "model": "mock-model"}
_START = "2026-01-01T00:00:00+00:00"


@contextmanager
def _open(profile, channel, *, metrics=None, **changes):
    args = {**_BINDING, **changes}
    if channel == "chat":
        with ledger.conversation_receipt(profile, **args) as ticket:
            yield ticket
    else:
        args.setdefault("started_at", _START)
        execution = {} if metrics is None else metrics
        with ledger.audit_attempt(profile, execution=execution, **args) as rid:
            yield rid, execution


def _clean(profile, marker):
    for file in profile.rglob("*"):
        assert marker not in str(file)
        if file.is_file():
            data = file.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert marker.encode(encoding) not in data
    assert marker not in json.dumps(ledger.recent_attempts(profile))


def _secret(kind):
    marker = "X6" + uuid4().hex[:18]
    return marker, {"token": "gh" + "p_" + marker + "T8Yt", "email": marker + "@contato.invalid",
                    "hidden": "[privado]" + marker + "[/privado]", "encoded": "senha%3D" + marker,
                    "assignment": "token=" + marker}[kind]


@pytest.mark.parametrize("channel", ["chat", "audit"])
@pytest.mark.parametrize("field", list(_BINDING))
@pytest.mark.parametrize("kind", ["token", "email", "hidden", "encoded", "assignment"])
def test_private_identity_stops_before_initial_write_or_transport(tmp_path, channel, field, kind):
    profile = tmp_path / "profile"
    marker, text = _secret(kind)
    called = []
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        with _open(profile, channel, **{field: text}):
            called.append(True)
    assert not called
    assert str(failure.value) == prompt_privacy.BLOCKED
    assert marker not in repr(failure.value)
    assert not profile.exists()


@pytest.mark.parametrize("field", ["started_at", "metrics"])
def test_initial_audit_settings_are_checked_before_entering_the_attempt(tmp_path, field):
    profile = tmp_path / "profile"
    marker, text = _secret("assignment")
    options = {"started_at": text} if field == "started_at" else {"metrics": {"reported_model": text}}
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        with _open(profile, "audit", **options):
            pytest.fail("transport should not start")
    assert marker not in repr(failure.value)
    assert not profile.exists()


def _change(execution, field, marker, text):
    execution.update(provider_calls=1, estimated_cost_usd=0.034, usage={"input_tokens": 127, "output_tokens": 8})
    if field == "nested":
        execution["options"] = [{"name": "API_KEY", "value": marker}]
    elif field == "argument":
        execution["args"] = ["client", "--password", marker]
    elif field == "usage":
        execution["usage"]["diagnostic"] = text
    elif field == "key":
        execution[text] = 17
    else:
        execution[field] = text


_FIELDS = ["reported_model", "requested_model", "client", "session", "nested", "argument", "usage", "key"]


def _retained(profile, rid, marker, state):
    _clean(profile, marker)
    row, = ledger.recent_attempts(profile, rid)
    assert row["state"] == state
    assert row["finished_at"] and row["audit_id"] is None
    if row.get("kind") == "conversation":
        assert row["receipt_seal"]
    else:
        assert row["receipt_integrity"]["status"] == "verified"
        assert row["receipt_integrity"]["coverage"] == "execution_and_attempt_metadata"
    measurements = row["provider_execution"]
    assert measurements["provider_calls"] == 1 and measurements["estimated_cost_usd"] == 0.034
    assert measurements["usage"] == {"input_tokens": 127, "output_tokens": 8}
    assert marker not in repr(row)


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("kind", ["token", "hidden", "assignment"])
def test_a_private_result_is_not_a_completed_chat(tmp_path, field, kind):
    marker, text = _secret(kind)
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        with _open(tmp_path, "chat") as (rid, execution):
            _change(execution, field, marker, text)
    assert marker not in repr(failure.value)
    _retained(tmp_path, rid, marker, "failed")


@pytest.mark.parametrize("channel", ["audit", "chat"])
@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize(("error", "state"), [
    (RuntimeError, "failed"), (KeyboardInterrupt, "interrupted"), (SystemExit, "interrupted"),
])
def test_private_metrics_do_not_replace_the_original_failure(tmp_path, channel, field, error, state):
    marker, text = _secret("email")
    original = error("synthetic")
    with pytest.raises(error) as failure:
        with _open(tmp_path, channel) as (rid, execution):
            _change(execution, field, marker, text)
            raise original
    assert failure.value is original
    _retained(tmp_path, rid, marker, state)


@pytest.mark.parametrize("channel", ["audit", "chat"])
def test_even_an_untrusted_error_category_cannot_reach_the_journal(tmp_path, channel):
    marker, text = _secret("token")
    error = ProviderError(text, "synthetic")
    with pytest.raises(ProviderError) as failure:
        with _open(tmp_path, channel) as (rid, execution):
            execution.update(provider_calls=1)
            raise error
    assert failure.value is error
    _clean(tmp_path, marker)
    row, = ledger.recent_attempts(tmp_path, rid)
    assert row["state"] == "failed" and row["provider_execution"]["provider_calls"] == 1


@pytest.mark.parametrize("channel", ["audit", "chat"])
@pytest.mark.parametrize("field", ["prompt", "messages", "question", "response", "diagnostics", "stderr", "unknown"])
def test_untyped_adapter_fields_are_not_saved_even_if_a_detector_cannot_recognize_them(tmp_path, channel, field):
    marker = uuid4().hex
    if channel == "audit":
        with pytest.raises(RuntimeError, match="synthetic"):
            with _open(tmp_path, channel) as (rid, execution):
                execution.update({field: marker, "provider_calls": 1})
                raise RuntimeError("synthetic")
    else:
        with _open(tmp_path, channel) as (rid, execution):
            execution.update({field: marker, "provider_calls": 1})
    _clean(tmp_path, marker)
    row, = ledger.recent_attempts(tmp_path, rid)
    assert row["provider_execution"]["provider_calls"] == 1
    assert field not in row["provider_execution"]


@pytest.mark.parametrize("channel", ["audit", "chat"])
@pytest.mark.parametrize("field", ["model", "selection_id", "provider", "execution"])
@pytest.mark.parametrize("by_id", [True, False])
def test_old_private_receipts_stop_before_returning_a_history(tmp_path, channel, field, by_id):
    marker, text = _secret("assignment")
    if channel == "chat":
        with _open(tmp_path, channel) as (rid, _):
            pass
    else:
        with pytest.raises(RuntimeError, match="synthetic"):
            with _open(tmp_path, channel) as (rid, _):
                raise RuntimeError("synthetic")
    store = ledger._store(tmp_path)
    with store.connect() as db, store.transaction(db):
        if channel == "chat":
            old = dict(_BINDING, attempt_id=rid, started_at=_START, state="completed", kind="conversation")
        else:
            old = {}
        if field == "execution":
            old["provider_execution"] = {"reported_model": text}
        elif channel == "chat":
            old[field] = text
        else:
            db.execute(f"UPDATE anaconda_attempts SET {field}=? WHERE attempt_id=?", (text, rid))
        db.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?", (json.dumps(old), rid))
    before = store.path.read_bytes()
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        ledger.recent_attempts(tmp_path, rid if by_id else "")
    assert marker not in repr(failure.value)
    assert store.path.read_bytes() == before


def test_legitimate_usage_and_identity_survive_unchanged(tmp_path):
    with _open(tmp_path, "chat") as (rid, metrics):
        metrics.update(provider_calls=1, reported_model=_BINDING["model"], estimated_cost_usd=0.0,
                       usage={"input_tokens": 2 ** 63 + 5, "output_tokens": 0})
    row, = ledger.recent_attempts(tmp_path)
    assert row["attempt_id"] == rid and row["state"] == "completed"
    assert row["provider_execution"] == metrics
    assert {field: row[field] for field in _BINDING} == _BINDING


class _Loop(dict):
    """Stop a defective walk instead of leaving the test process hung on a cycle."""
    traversals = 0

    def items(self):
        self.traversals += 1
        assert self.traversals < 32, "repeated traversal of circular data"
        return super().items()


@pytest.mark.parametrize("channel", ["audit", "chat"])
@pytest.mark.parametrize("kind", ["cycle", "bytes", "non-finite", "object"])
def test_incomplete_metadata_cannot_hang_or_partially_serialize(tmp_path, channel, kind):
    profile = tmp_path / "profile"
    marker = "Z7" + uuid4().hex
    invalid = _Loop()
    invalid["field"] = {"cycle": invalid, "bytes": marker.encode(), "non-finite": float("nan"),
                        "object": object()}[kind]
    with pytest.raises(ValueError, match="integridade") as failure:
        if channel == "audit":
            with _open(profile, channel, metrics={"invalid": invalid}):
                pytest.fail("invalid initial metrics should stop a call")
        else:
            with _open(profile, channel) as (rid, execution):
                execution.update(invalid=invalid, provider_calls=1)
    assert marker not in repr(failure.value)
    _clean(profile, marker)
    if channel == "audit":
        assert not profile.exists()
    else:
        row, = ledger.recent_attempts(profile, rid)
        assert row["state"] == "failed" and row["provider_execution"]["provider_calls"] == 1
        assert "invalid" not in row["provider_execution"]


def test_history_only_reuses_checks_within_one_read_and_still_visits_the_last_receipt(tmp_path, monkeypatch):
    with _open(tmp_path, "chat"):
        pass
    label = "synthetic-model-for-history-check"
    store = ledger._store(tmp_path)
    with store.connect() as db, store.transaction(db):
        for number in range(99):
            rid = f"old_{number}"
            old = dict(_BINDING, model=label, attempt_id=rid, started_at=_START, state="completed", kind="conversation")
            db.execute("INSERT INTO anaconda_provider_receipts VALUES (?, NULL, ?, ?)", (rid, _START, json.dumps(old)))
    count = 0
    original = prompt_privacy.check

    def counted(text):
        nonlocal count
        if text == label:
            count += 1
        original(text)

    monkeypatch.setattr(prompt_privacy, "check", counted)
    for reads in (1, 2):
        rows = ledger.recent_attempts(tmp_path)
        assert len(rows) == 100
        assert sum(row.get("model") == label for row in rows) == 99
        assert count == reads
    marker, text = _secret("assignment")
    with store.connect() as db, store.transaction(db):
        old.update(attempt_id="old_0", provider_execution={"reported_model": text})
        db.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id='old_0'", (json.dumps(old),))
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        ledger.recent_attempts(tmp_path)
    assert marker not in repr(error.value)
    assert ledger.recent_attempts(tmp_path, "old_1")[0]["model"] == label


@pytest.mark.parametrize("channel", ["audit", "chat"])
@pytest.mark.parametrize("kind", ["token", "dict", "list", "long", "missing", "none"])
def test_mutated_provider_error_preserves_original_exception_and_safe_measurements(tmp_path, channel, kind):
    marker, text = _secret("token")
    error = ProviderError("provider_refusal", "synthetic")
    if kind == "missing":
        del error.kind
    else:
        error.kind = {"token": text, "list": [text], "dict": {"label": text},
                      "long": "a" * 81, "none": None}[kind]
    with pytest.raises(ProviderError) as failure:
        with _open(tmp_path, channel) as (rid, execution):
            execution.update(provider_calls=1, estimated_cost_usd=0.034, usage={"input_tokens": 127, "output_tokens": 8})
            raise error
    assert failure.value is error
    _retained(tmp_path, rid, marker, "failed")
    row, = ledger.recent_attempts(tmp_path, rid)
    assert row["provider_execution"]["category"] == "infrastructure"
    assert row["provider_execution"]["outcome"] == "provider_error"


@pytest.mark.parametrize("category", ["text from a reply", "a" * 81, "note/diagnostic", None])
def test_successful_chat_never_copies_arbitrary_category_text(tmp_path, category):
    with _open(tmp_path, "chat") as (rid, execution):
        execution.update(category=category, outcome="old status", provider_calls=1)
    if category:
        _clean(tmp_path, category)
    row, = ledger.recent_attempts(tmp_path, rid)
    assert row["state"] == "completed"
    assert row["provider_execution"] == {"requested_model": _BINDING["model"], "outcome": "completed",
                                         "provider_calls": 1}
