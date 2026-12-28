"""All invoice citations must be checked before a report is shortened."""
import pytest

from anaconda_harness import ledger, repository_actions, review_answer
from anaconda_harness.review import ProviderError
from tests.test_review_citation_grounding import OMITTED, VISIBLE, answer, partial_review
from tests.test_review_citation_grounding import PATH as PRICE_PATH


PATH = "fatura.txt"
LINES = [f"item_{number:02d} = {number}.00" for number in range(1, 41)]
FILES = {PATH: "\n".join(LINES) + "\n"}


def citation(line):
    return {"path": PATH, "line": line, "quote": LINES[line - 1]}


def reference(line):
    return {"role": "context", **citation(line)}


def finding(line=1, *, references=None):
    return {**citation(line), "observation": "A quantidade do item deve ser conferida.",
            "recommendation": "Confira o item da fatura.", "references": references or []}


def report(findings):
    return {"summary": "Revisao da fatura.", "limitations": [], "findings": findings}


def checked(answer):
    result = review_answer.settled(answer, FILES)
    repository_actions.verify(result, FILES)
    return result


@pytest.mark.parametrize("count", [9, 25])
def test_valid_references_over_the_limit_are_shortened(count):
    references = [reference(line) for line in range(2, count + 2)]
    result = checked(report([finding(references=references)]))
    assert result["findings"][0]["references"] == references[:8]


@pytest.mark.parametrize("position", [9, 25])
def test_an_invented_reference_after_the_limit_is_refused(position):
    references = [reference(line) for line in range(2, position + 2)]
    references[-1]["quote"] = "item_inexistente = 999.00"
    with pytest.raises(ValueError):
        checked(report([finding(references=references)]))


def test_valid_findings_over_the_limit_are_shortened():
    findings = [finding(line) for line in range(1, 34)]
    result = checked(report(findings))
    assert result["findings"] == findings[:32]


def test_an_invented_citation_in_the_33rd_finding_is_refused():
    findings = [finding(line) for line in range(1, 34)]
    findings[-1]["quote"] = "item_inexistente = 999.00"
    with pytest.raises(ValueError):
        checked(report(findings))


def repeated_references(position, duplicate_of):
    references = [reference(line) for line in range(2, position + 1)]
    duplicate = reference(1 if duplicate_of == "finding" else 2)
    return references, duplicate


@pytest.mark.parametrize("position", [2, 9, 25])
@pytest.mark.parametrize("duplicate_of", ["finding", "reference"])
def test_valid_duplicate_references_are_still_removed(position, duplicate_of):
    references, duplicate = repeated_references(position, duplicate_of)
    result = checked(report([finding(references=[*references, duplicate])]))
    assert result["findings"][0]["references"] == references[:8]


@pytest.mark.parametrize("position", [2, 9, 25])
@pytest.mark.parametrize("duplicate_of", ["finding", "reference"])
@pytest.mark.parametrize("invalid_field", ["role", "attribute"])
def test_a_malformed_duplicate_reference_is_refused(position, duplicate_of, invalid_field):
    references, duplicate = repeated_references(position, duplicate_of)
    if invalid_field == "role":
        duplicate["role"] = "invalido"
    else:
        duplicate["attribute"] = "indevido"
    with pytest.raises(ValueError):
        checked(report([finding(references=[*references, duplicate])]))


def test_a_corrected_quote_outside_the_saved_report_is_not_counted():
    references = [reference(number) for number in range(2, 11)]
    references[-1]["line"] = 1
    result = checked(report([finding(references=references)]))
    assert result["findings"][0]["references"] == references[:8]
    assert result["limitations"] == []


@pytest.mark.parametrize("location", ["finding", "reference"])
def test_omitted_evidence_past_the_limit_cannot_create_an_audit(tmp_path, monkeypatch, location):
    value = answer("    total = amount + tax", "primary")
    item, = value["findings"]
    if location == "finding":
        value["findings"] = [item] * 32 + [{**item, "quote": OMITTED}]
    else:
        ref, = item["references"]
        item["references"] = [ref] * 24 + [{**ref, "quote": OMITTED}]
    request, profile, seen = partial_review(tmp_path, monkeypatch, value)

    with pytest.raises(ProviderError) as error:
        repository_actions.run(request)

    assert seen == [{PRICE_PATH: VISIBLE}]
    assert error.value.kind == "invalid_response"
    attempt, = ledger.recent_attempts(profile)
    assert attempt["state"] == "failed" and attempt["audit_id"] is None
    assert OMITTED not in repr(attempt) and OMITTED not in str(error.value)
