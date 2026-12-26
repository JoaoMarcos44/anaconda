"""Patch receipts share the execution ID schema of conversations and audit reports."""
import pytest

from anaconda_harness import ledger, prompt_privacy


_NUMERIC_ID = "12345678-1234-4111-8acb-cafeabcdabcd"
_NUMERIC_COUNT = 2**63 + 5


def _record(tmp_path):
    return ledger.record_patch(tmp_path, commit_base="a" * 40, request_sha256="b" * 64)


@pytest.mark.parametrize("state", ["REJEITADO", "VALIDADO"])
@pytest.mark.parametrize("metrics", [
    {"invocation_id": _NUMERIC_ID},
    {"provider_session_id": _NUMERIC_ID.upper()},
    {"usage": {"input_tokens": _NUMERIC_COUNT}},
])
def test_patch_receipts_keep_typed_ids_and_counts(tmp_path, metrics, state):
    pid = _record(tmp_path)
    ledger.transition_patch(tmp_path, pid, state, provider_receipt=metrics)
    persisted, = ledger.patches(tmp_path)
    assert persisted["estado"] == state
    assert persisted["recibo_provedor"] == metrics
    assert ledger.verify_patch(persisted)["status"] == "verified"


@pytest.mark.parametrize("metrics", [
    {"invocation_id": _NUMERIC_ID + " "},
    {"notes": {"provider_session_id": _NUMERIC_ID}},
    {"provider_execution": {"invocation_id": _NUMERIC_ID}},
    {"provider_session_id": _NUMERIC_ID, "debug": _NUMERIC_ID},
    {"model": _NUMERIC_ID},
    {"usage": {"pin": _NUMERIC_COUNT}},
    {"usage": {"output_tokens": str(_NUMERIC_COUNT)}},
    {"notes": {"usage": {"input_tokens": _NUMERIC_COUNT}}},
])
def test_patch_receipt_cannot_reclassify_arbitrary_values_as_measurements(tmp_path, metrics):
    pid = _record(tmp_path)
    before = ledger.patch_record(tmp_path, pid)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger.transition_patch(tmp_path, pid, "REJEITADO", provider_receipt=metrics)
    assert ledger.patch_record(tmp_path, pid) == before
    for data in tmp_path.rglob("*"):
        if data.is_file():
            raw = data.read_bytes()
            assert _NUMERIC_ID.encode() not in raw
            assert str(_NUMERIC_COUNT).encode() not in raw
