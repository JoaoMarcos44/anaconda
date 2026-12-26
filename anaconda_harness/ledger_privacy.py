"""Check normalized ledger data before storage or display. Only source citations carry code."""
from __future__ import annotations

from . import credential_records, privacy, prompt_privacy
from .provenance import EXECUTION_ID_FIELDS, valid_execution_id
from .provider_usage import TOKEN_FIELDS
from .snapshot import SECRET_NAME_SKIP


_USAGE = frozenset((*TOKEN_FIELDS, "cache_write_input_tokens", "reasoning_output_tokens"))


def _section(data, key):
    return data.get(key) if isinstance(data, dict) else None


def check_payload(value, *, counters=(), checked=None) -> None:
    """Inspect actual fields. JSON delimiters after a question can look like an assigned value."""
    def check(text):
        if checked is None or text not in checked:
            prompt_privacy.check(text)
            if checked is not None:
                checked.add(text)

    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if credential_records.contains_setting(item, privacy.setting_name):
                raise prompt_privacy.SensitivePrompt()
            for field, part in item.items():
                # Only the exact counters in this normalized document have numeric semantics.
                if type(part) is int and part >= 0 and any(item is source and field in names for source, names in counters):
                    continue
                if isinstance(part, (dict, list)):
                    # Only the opening delimiter belongs to the parent. Inspect each child in its own context.
                    operand = ("{" if isinstance(part, dict) else "[") if part else ""
                else:
                    operand = "" if part is None else str(part)
                check(f"{field}: {operand}")
                pending.append(part)
        elif isinstance(item, list):
            # A nested argv may separate a flag from a string or a numeric PIN.
            check(" ".join(str(arg) for arg in item if isinstance(arg, (str, int, float))))
            pending.extend(item)
        elif isinstance(item, str):
            check(item)


def _for_inspection(data):
    # A UUID can have 16 consecutive decimal digits across two or three groups.
    # Exempt only typed IDs at this exact path. Even an alias elsewhere stays subject to inspection.
    execution = data.get("provider_execution")
    if not isinstance(execution, dict):
        return data
    fields = {k: v for k, v in execution.items() if k not in EXECUTION_ID_FIELDS or not valid_execution_id(v)}
    return {**data, "provider_execution": fields}


def check_receipt(receipt: dict, *, checked=None) -> None:
    execution = receipt.get("provider_execution")
    check_payload(_for_inspection(receipt), counters=((_section(execution, "usage"), _USAGE),), checked=checked)


def check_patch_outcomes(outcomes) -> None:
    check_payload(outcomes, counters=((_section(outcomes, "uso"), _USAGE),))


def _citation(item) -> None:
    if isinstance(item, dict) and isinstance(item.get("quote"), str) and isinstance(item.get("path"), str):
        item = item.copy()
        quote = item.pop("quote")
        if prompt_privacy.sensitive_literal(quote) or privacy.sensitive_fragment(item["path"], quote):
            raise prompt_privacy.SensitivePrompt()
    check_payload(item)


def check_report(report: dict) -> None:
    """Use source rules only for a finding's evidence, never for arbitrary metadata named quote."""
    if not isinstance(report.get("findings"), list):
        check_payload(report)
        return
    metadata = report.copy()
    findings = metadata.pop("findings")
    check_payload(_for_inspection(metadata), counters=(
        (_section(metadata.get("coverage"), "skipped"), {SECRET_NAME_SKIP}),
        (_section(metadata.get("test_spectrum"), "test_counts"), {"pass", "fail", "skip"}),
        (metadata.get("provider_usage"), _USAGE),
        (_section(metadata.get("provider_execution"), "usage"), _USAGE),
    ))
    for finding in findings:
        if isinstance(finding, dict) and isinstance(finding.get("references"), list):
            finding = finding.copy()
            for reference in finding.pop("references"):
                _citation(reference)
        _citation(finding)
