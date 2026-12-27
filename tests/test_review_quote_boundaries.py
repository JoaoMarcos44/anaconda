"""Citations must preserve complete multiline evidence and literal whitespace."""

import pytest

from anaconda_harness import repository_actions, review_answer


PATH = "src/invoice.py"
HEADER = "# Invoice calculation"
SOURCE = (
    f"{HEADER}\n"
    "def invoice_total(amount):\n"
    "    fee = 5\n"
    "    return amount + fee\n"
)


def _answer(quote, line, *, reference):
    target = {"path": PATH, "line": line, "quote": quote}
    anchor = {"path": PATH, "line": 1, "quote": HEADER}
    finding, context = (anchor, target) if reference else (target, anchor)
    return {
        "summary": "Review of invoice calculation.",
        "limitations": [],
        "findings": [{
            **finding,
            "observation": "Check the invoice calculation.",
            "recommendation": "Confirm the intended amount.",
            "references": [{"role": "context", **context}],
        }],
    }


def _checked(quote, source, line, *, reference):
    files = {PATH: source}
    result = review_answer.settled(_answer(quote, line, reference=reference), files)
    repository_actions.verify(result, files)
    finding, = result["findings"]
    return finding["references"][0] if reference else finding


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
def test_multiline_continuation_cannot_stop_at_a_prefix_of_a_longer_line(reference):
    quote = "    fee = 5\n    return amount"
    assert SOURCE.splitlines()[3].startswith("    return amount")
    assert quote in SOURCE

    with pytest.raises(ValueError):
        _checked(quote, SOURCE, 3, reference=reference)


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
def test_multiline_citation_cannot_skip_a_real_intermediate_statement(reference):
    quote = "def invoice_total(amount):\n    return amount + fee"
    assert quote not in SOURCE

    with pytest.raises(ValueError):
        _checked(quote, SOURCE, 2, reference=reference)


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
def test_multiline_citation_cannot_remove_a_newline_between_source_lines(reference):
    source = (
        f"{HEADER}\n"
        "def invoice_total(amount, fee):\n"
        "    total = amount + (\n"
        "        fee\n"
        "    )\n"
        "    return total\n"
    )
    quote = "    total = amount + (\n        fee    )"
    assert quote not in source

    with pytest.raises(ValueError):
        _checked(quote, source, 3, reference=reference)


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
@pytest.mark.parametrize(
    ("source", "quote", "line"),
    [
        pytest.param(
            f'{HEADER}\ndef status():\n    return "pending  dispatch"\n',
            'def status():\n    return "pending dispatch"',
            2,
            id="single-line-string-in-continuation",
        ),
        pytest.param(
            f'{HEADER}\ndef status():\n    return """pending\nawaiting  dispatch\ndone"""\n',
            '    return """pending\nawaiting dispatch\ndone"""',
            3,
            id="inside-multiline-string",
        ),
    ],
)
def test_multiline_citation_cannot_change_whitespace_inside_a_literal(source, quote, line, reference):
    assert quote not in source

    with pytest.raises(ValueError):
        _checked(quote, source, line, reference=reference)


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
def test_exact_multiline_citation_can_correct_its_line(reference):
    quote = "    fee = 5\n    return amount + fee"
    citation = _checked(quote, SOURCE, 2, reference=reference)

    assert (citation["line"], citation["quote"]) == (3, "    fee = 5")


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
def test_single_line_partial_quote_still_corrects_its_line(reference):
    citation = _checked("return amount", SOURCE, 2, reference=reference)

    assert (citation["line"], citation["quote"]) == (4, "return amount")


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
def test_exact_multiline_string_citation_is_accepted(reference):
    source = f'{HEADER}\ndef status():\n    return """pending\nawaiting  dispatch\ndone"""\n'
    quote = '    return """pending\nawaiting  dispatch\ndone"""'
    citation = _checked(quote, source, 3, reference=reference)

    assert (citation["line"], citation["quote"]) == (3, '    return """pending')
