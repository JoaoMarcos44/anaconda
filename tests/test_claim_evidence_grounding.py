"""Citations must not acquire a different literal while their lines are repaired."""

import tokenize

import pytest

from anaconda_harness import repository_actions, review_answer


PATH = "src/value.py"


def _answer(quote, *, reference=False, line=2, observation="Synthetic observation."):
    finding = {
        "path": PATH,
        "line": 1 if reference else line,
        "quote": "def value():" if reference else quote,
        "observation": observation,
        "recommendation": "Review the value.",
    }
    if reference:
        finding["references"] = [{"role": "definition", "path": PATH, "line": line, "quote": quote}]
    return {"summary": "Synthetic review.", "findings": [finding], "limitations": []}


def _citation(answer, reference):
    finding = answer["findings"][0]
    return finding["references"][0] if reference else finding


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
@pytest.mark.parametrize("delimiter", ["'", '"'], ids=["single", "double"])
@pytest.mark.parametrize(
    ("actual", "claimed"),
    [("a b", "a  b"), ("a\tb", "a b")],
    ids=["extra-space", "tab-versus-space"],
)
def test_significant_whitespace_in_a_string_is_not_repaired_to_another_value(
    reference, delimiter, actual, claimed,
):
    source = f"def value():\n    return {delimiter}{actual}{delimiter}\n"
    quote = f"return {delimiter}{claimed}{delimiter}"
    answer = _answer(quote, reference=reference, observation=f"The return value is {delimiter}{claimed}{delimiter}.")

    assert quote not in source
    with pytest.raises(ValueError):
        repository_actions.verify(review_answer.settled(answer, {PATH: source}), {PATH: source})


@pytest.mark.parametrize("reference", [False, True], ids=["primary", "reference"])
@pytest.mark.parametrize(
    ("indent", "newline", "quote", "line"),
    [
        ("    ", "\n", "    return  1 +  2", 2),
        ("    ", "\n", "\treturn 1 + 2", 2),
        ("\t", "\r\n", "    return 1 + 2", 2),
        ("    ", "\r\n", "return 1 + 2", 1),
    ],
    ids=["spaces", "reported-tab", "source-tab-crlf", "shifted-line-crlf"],
)
def test_formatting_and_line_correction_preserve_a_real_citation(reference, indent, newline, quote, line):
    source = f"def value():{newline}{indent}return 1 + 2{newline}"
    files = {PATH: source}

    answer = review_answer.settled(_answer(quote, reference=reference, line=line), files)
    repository_actions.verify(answer, files)

    citation = _citation(answer, reference)
    assert citation["line"] == 2
    assert citation["quote"] in source.splitlines()[1]


@pytest.mark.parametrize("delimiter", ["'", '"'], ids=["single", "double"])
def test_formatting_outside_a_string_can_change_without_changing_its_value(delimiter):
    source = f"def value():\n    return {delimiter}a b{delimiter}\n"
    files = {PATH: source}
    quote = f"return  {delimiter}a b{delimiter}"

    answer = review_answer.settled(_answer(quote), files)
    repository_actions.verify(answer, files)

    assert answer["findings"][0]["quote"] in source.splitlines()[1]
    assert f"{delimiter}a b{delimiter}" in answer["findings"][0]["quote"]


@pytest.mark.parametrize(
    ("source_line", "quote"),
    [
        ("return 1 + 2", "return 1 + 3"),
        ("return first", "return second"),
        ("return 'a b'", "return 'a c'"),
    ],
    ids=["number", "name", "string"],
)
def test_a_different_literal_or_name_is_not_accepted_as_a_citation(source_line, quote):
    files = {PATH: f"def value():\n    {source_line}\n"}

    with pytest.raises(ValueError):
        repository_actions.verify(review_answer.settled(_answer(quote), files), files)


@pytest.mark.parametrize("source_line, quote", [
    ('return "a b"', 'a  b'),
    ('return "a  b"', 'a b'),
    ('return "a\\" b  c"', 'return "a\\" b c"'),
    ("return `a  b`", "return `a b`"),
    ("return 'a  b' + 'c'", "return 'a b' + 'c'"),
    ("return 'a\u00a0b'", "return 'a b'"),
])
def test_partial_or_escaped_literals_cannot_hide_different_whitespace(source_line, quote):
    files = {PATH: f"def value():\n    {source_line}\n"}
    assert quote not in files[PATH]
    with pytest.raises(ValueError):
        repository_actions.verify(review_answer.settled(_answer(quote), files), files)


@pytest.mark.parametrize("delimiter", ['"""', "'''"])
def test_inner_line_of_multiline_literal_must_keep_each_space(delimiter):
    files = {PATH: f"def value():\n    return {delimiter}first\na  b\nlast{delimiter}\n"}
    with pytest.raises(ValueError):
        repository_actions.verify(review_answer.settled(_answer("a b", line=3), files), files)
    result = review_answer.settled(_answer("a  b", line=3), files)
    repository_actions.verify(result, files)
    assert result["findings"][0]["quote"] == "a  b"


def test_formatting_many_quotes_reads_literal_boundaries_once_per_review(monkeypatch):
    original = tokenize.generate_tokens
    calls = []

    def counted(readline):
        calls.append(True)
        yield from original(readline)

    monkeypatch.setattr(tokenize, "generate_tokens", counted)
    value = _answer("return  'a b'")
    value["findings"] *= 32
    for index in (1, 2):
        files = {PATH: f"def value():\n    return 'a b'  # {index}\n"}
        result = review_answer.settled(value, files)
        repository_actions.verify(result, files)
        assert all(item["quote"] == f"return 'a b'  # {index}" for item in result["findings"])
        assert len(calls) == index
