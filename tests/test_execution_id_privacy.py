"""An execution ID is typed metadata. A look-alike in an arbitrary prompt is not."""
import pytest

from anaconda_harness import ledger, ledger_privacy, prompt_privacy
from anaconda_harness.review import ProviderError


_IDS = ("12345678-1234-4111-8acb-cafeabcdabcd", "badcdeff-cafe-4fed-9012-345678901234")
_FIELDS = ("invocation_id", "provider_session_id")


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("value", [*_IDS, _IDS[0].upper()])
@pytest.mark.parametrize("status", ["completed", "failed", "interrupted"])
def test_execution_ids_are_preserved_on_success_failure_and_interrupt(tmp_path, field, value, status):
    settings = dict(selection_id="sel_1", commit="fa" * 20, provider="codex", model="fixture")
    def request():
        with ledger.conversation_receipt(tmp_path, **settings) as (_, execution):
            execution.update({field: value, "provider_calls": 1, "usage": {"output_tokens": 2}})
            if status == "failed":
                raise ProviderError("transport_error", "Service unavailable")
            if status == "interrupted":
                raise KeyboardInterrupt
    if status == "completed":
        request()
    else:
        with pytest.raises(KeyboardInterrupt if status == "interrupted" else ProviderError):
            request()
    row, = ledger.recent_attempts(tmp_path)
    assert row["state"] == status and row["receipt_seal"]
    assert row["provider_execution"][field] == value
    assert row["provider_execution"]["usage"] == {"output_tokens": 2}
    assert ledger.recent_attempts(tmp_path, row["attempt_id"]) == [row]


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("value", _IDS)
def test_typed_id_exception_is_confined_to_the_execution_schema(field, value):
    assert prompt_privacy.sensitive(value)
    ledger_privacy.check_report({"findings": [], "provider_execution": {field: value}})
    ledger_privacy.check_receipt({"provider_execution": {field: value}})
    for parent in [{field: value}, {"provider_execution": {"reported_model": value}},
                   {"other": {"provider_execution": {field: value}}},
                   {"provider_execution": {"notes": [{field: value}]}}]:
        with pytest.raises(prompt_privacy.SensitivePrompt):
            ledger_privacy.check_receipt(parent)
        with pytest.raises(prompt_privacy.SensitivePrompt):
            ledger_privacy.check_report({"findings": [], **parent})
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger_privacy.check_payload({"provider_execution": {field: value}})
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger_privacy.check_report({"findings": [{"provider_execution": {field: value}}]})


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("value", [
    _IDS[0] + "\n", " " + _IDS[1], _IDS[0].replace("8acb", "8acx"), _IDS[1].replace("cafe-", "caf-"),
    "12345678901", "000.000.000-00", "123-456-7890", "person@fixture.invalid",
    _IDS[0] + " password=synthetic", [_IDS[1]], {"part": _IDS[0]}, 12345678901,
])
def test_numeric_or_annotated_values_cannot_impersonate_execution_ids(field, value):
    data = {"provider_execution": {field: value}}
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger_privacy.check_receipt(data)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger_privacy.check_report({"findings": [], **data})


@pytest.mark.parametrize("first, second", [_IDS, _IDS[::-1]])
def test_saved_audit_keeps_numeric_uuid_groups_and_still_validates_other_locations(tmp_path, first, second):
    from copy import deepcopy
    from tests.test_private_audit_payloads import _report

    report = _report(tmp_path)
    execution = dict(client="fixture", requested_model=report["model"], reported_model=report["model"],
                     identity_status="matched", invocation_id=first, provider_session_id=second)
    report.update(provider="fixture", provider_execution=execution)
    original = deepcopy(report)
    saved = ledger.save(tmp_path, report)
    assert report == original
    assert saved["provider_execution"] == execution
    assert ledger.load(tmp_path, saved["audit_id"]) == saved
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger_privacy.check_report({**report, "details": execution})
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger_privacy.check_receipt({"provider_execution": execution, "notes": [execution]})
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger.save(tmp_path, {**report, "summary": first})
    assert ledger.load(tmp_path, saved["audit_id"]) == saved
