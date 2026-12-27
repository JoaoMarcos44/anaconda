"""Review citations must not conceal text absent from the submitted source."""

import json

import pytest

from anaconda_harness import claude_code, ledger, repository_actions, review_answer
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError


PATH = "src/prices.py"
VISIBLE = "def total(amount, tax):\n    total = amount + tax\n    return total\n"
OMITTED = "    return amount * 9"
SOURCE = "def bulk_price(amount):\n" + OMITTED + "\n\n" + VISIBLE
MODEL = "claude-fixture"


def answer(quote, location):
    primary = {"path": PATH, "line": 2, "quote": quote}
    reference = {"role": "definition", "path": PATH, "line": 1, "quote": "def total(amount, tax):"}
    if location == "reference":
        primary, reference = (
            {key: value for key, value in reference.items() if key != "role"},
            {"role": "context", **primary},
        )
    return {
        "summary": "Review of price calculation.",
        "limitations": [],
        "findings": [{**primary, "observation": "Check the price calculation.",
                      "recommendation": "Confirm the expected total.", "references": [reference]}],
    }


def checked(value, files):
    result = review_answer.settled(value, files)
    repository_actions.verify(result, files)
    return result


@pytest.mark.parametrize("location", ["primary", "reference"])
def test_literal_citation_and_grounded_multiline_citation_are_accepted(location):
    files = {PATH: VISIBLE}
    for quote in ("    total = amount + tax", "    total = amount + tax\n    return total"):
        result = checked(answer(quote, location), files)
        finding, = result["findings"]
        citation = finding if location == "primary" else finding["references"][0]
        assert (citation["path"], citation["line"], citation["quote"]) == (
            PATH, 2, "    total = amount + tax")


def test_existing_line_and_whitespace_correction_remain_supported():
    value = answer("    total  = amount + tax", "primary")
    value["findings"][0].update(path="prices.py", line=1)
    result = checked(value, {PATH: VISIBLE})
    finding, = result["findings"]
    assert (finding["path"], finding["line"], finding["quote"]) == (PATH, 2, "total = amount + tax")
    assert finding["references"] == [{"role": "definition", "path": PATH, "line": 1,
                                       "quote": "def total(amount, tax):"}]
    assert any("corrected the line number" in note for note in result["limitations"])


@pytest.mark.parametrize("location", ["primary", "reference"])
@pytest.mark.parametrize("separator", ["\n", "\r\n", "\u2028"])
def test_multiline_citation_cannot_hide_invented_text(location, separator):
    invented = "    return amount * 7"
    assert invented not in VISIBLE
    value = answer("    total = amount + tax" + separator + invented, location)
    with pytest.raises(ValueError):
        checked(value, {PATH: VISIBLE})


@pytest.mark.parametrize("suffix", [
    "\n    return total\n    return invented",
    "\n\n    return total",
    "\n    return total\n\0",
    "\n    return total\u2029invented",
    "\n    return total\n    total = amount + tax",
])
def test_every_cited_line_must_match_in_order_including_internal_blank_lines(suffix):
    with pytest.raises(ValueError):
        checked(answer("    total = amount + tax" + suffix, "primary"), {PATH: VISIBLE})


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_repeated_first_line_can_only_resolve_to_the_complete_block(newline):
    source = VISIBLE + "\ndef second(amount, tax):\n    total = amount + tax\n    return total * 2\n"
    quote = newline.join(["", "    total = amount + tax", "    return total * 2", ""])
    finding, = checked(answer(quote, "primary"), {PATH: source.replace("\n", newline)})["findings"]
    assert finding["line"] == 6 and finding["quote"] == "    total = amount + tax"


def test_equal_distance_between_complete_blocks_cannot_be_resolved_by_the_first_line():
    source = VISIBLE + "\n" + VISIBLE
    value = answer("    total = amount + tax\n    return total", "primary")
    value["findings"][0]["line"] = 4
    with pytest.raises(ValueError):
        checked(value, {PATH: source})


def partial_review(tmp_path, monkeypatch, value, *, source=SOURCE, first=4, budget=32_000):
    repo, profile = tmp_path / "repository", tmp_path / "profile"
    fixture_repository(repo, {PATH: source}, "synthetic price calculation")
    seen = []

    def review(files, model, **options):
        seen.append(files.copy())
        return Reply(json.dumps(value), None, {"reported_model": model})

    monkeypatch.setattr(claude_code, "review", review)
    request = repository_actions.RepositoryRequest(
        action="audit", repo=repo, profile=profile, scope=PATH, authorized=True,
        provider="claude-code", model=MODEL, from_line=first, budget=budget,
    )
    return request, profile, seen


def test_partial_selection_persists_grounded_citations_with_original_lines(tmp_path, monkeypatch):
    value = answer("    total = amount + tax\n    return total", "primary")
    request, profile, seen = partial_review(tmp_path, monkeypatch, value)
    report = repository_actions.run(request)

    assert seen == [{PATH: VISIBLE}]
    assert report["selection_status"] == "partial"
    assert report["source_excerpt"]["first_line"] == 4
    finding, = report["findings"]
    assert (finding["line"], finding["quote"]) == (5, "    total = amount + tax")
    assert (finding["references"][0]["line"], finding["references"][0]["quote"]) == (
        4, "def total(amount, tax):")
    assert ledger.load(profile, report["audit_id"]) == report


@pytest.mark.parametrize("location", ["primary", "reference"])
def test_partial_selection_rejects_citation_with_omitted_source(tmp_path, monkeypatch, location):
    assert OMITTED in SOURCE and OMITTED not in VISIBLE
    value = answer("    total = amount + tax\n" + OMITTED, location)
    request, profile, seen = partial_review(tmp_path, monkeypatch, value)

    with pytest.raises(ProviderError) as failure:
        repository_actions.run(request)

    assert failure.value.kind == "invalid_response"
    assert seen == [{PATH: VISIBLE}]
    attempt, = ledger.recent_attempts(profile)
    assert attempt["state"] == "failed" and attempt["audit_id"] is None


@pytest.mark.parametrize("exact", [True, False], ids=["exact", "altered"])
@pytest.mark.parametrize("location", ["primary", "reference"])
def test_excerpt_inside_a_literal_cannot_rewrite_spaces(tmp_path, monkeypatch, exact, location):
    line = "    total = amount  + tax"
    example = VISIBLE.replace("    total = amount + tax", line)
    source = 'EXAMPLE = """\n' + example + "amount = 10\n" * 600 + '"""\n'
    value = answer(line if exact else line.replace("  +", " +"), location)
    request, profile, seen = partial_review(tmp_path, monkeypatch, value, source=source, first=2, budget=5200)

    if exact:
        report = repository_actions.run(request)
        finding, = report["findings"]
        citation = finding if location == "primary" else finding["references"][0]
        assert (citation["line"], citation["quote"]) == (3, line)
        assert ledger.load(profile, report["audit_id"]) == report
    else:
        with pytest.raises(ProviderError) as failure:
            repository_actions.run(request)
        assert failure.value.kind == "invalid_response"
        attempt, = ledger.recent_attempts(profile)
        assert attempt["state"] == "failed" and attempt["audit_id"] is None
    submitted, = seen
    assert submitted[PATH].startswith(example) and '"""' not in submitted[PATH]
