"""The benchmark must reject misleading numbered source structure."""
from dataclasses import replace
import importlib.util
from pathlib import Path

import pytest

from anaconda_harness import envelope


# Pytest's importlib mode also runs these tests from outside the checkout.
_SPEC = importlib.util.spec_from_file_location(
    "_rsi_prompt_line_grounding_helpers", Path(__file__).with_name("test_rsi_prompt_line_grounding.py")
)
_helpers = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_helpers)

PATH = _helpers.PATH
SOURCE = _helpers.SOURCE
SENTINEL = "DADO_SINTETICO_NAO_VAZAR"
RETURN = "    return valor * (1 + TAXA)"
GAPPED_SOURCE = SOURCE.replace(RETURN, f"{RETURN}  # {SENTINEL}")
FIRST_LINE_SOURCE = (
    "def total(valor):\n"
    f"    return valor * 2  # {SENTINEL}\n"
    + "".join(f"# Valores de estoque para a tabela {number}.\n" for number in range(180))
)


def _assert_rejected(metrics, prompts):
    prompt, = prompts
    assert SENTINEL in prompt.sources.text
    assert "erro" in metrics
    assert all(text not in repr(metrics) for text in (SENTINEL, "def total", "return valor"))
    assert metrics["completo"] is False
    assert all(metrics[key] == 0 for key in (
        "recall_essenciais", "recall_relevantes", "precisao_relevantes",
        "linhas", "bytes", "bytes_linhas", "tokens_aprox",
    ))
    return prompt


def test_reordered_original_rows_do_not_count_as_source_evidence(tmp_path, monkeypatch):
    prompts = _helpers._capture_prompts(monkeypatch)
    case = _helpers._case(GAPPED_SOURCE, {(PATH, 5)})
    changed = {}

    def swap_rows(context):
        block = envelope.blocks(context.text, context.paths)[PATH]
        rows = [f"{number}|{envelope.escape(block.rows[number])}" for number in (4, 5)]
        lines = context.text.split("\n")
        first, second = (lines.index(row, block.start, block.end) for row in rows)
        assert second == first + 1
        changed.update(rows=rows, numbers=dict(context.lines_by_path)[PATH])
        lines[first], lines[second] = lines[second], lines[first]
        return replace(context, text="\n".join(lines))

    _helpers._alter_selection(monkeypatch, swap_rows)
    metrics = _helpers._measure(case, tmp_path)

    prompt = _assert_rejected(metrics, prompts)
    sent = prompt.sources.text.split("\n")
    assert sent.index(changed["rows"][1]) + 1 == sent.index(changed["rows"][0])
    assert dict(prompt.sources.lines_by_path)[PATH] == changed["numbers"]


@pytest.mark.parametrize("number", ["05", "0005", "\u0665", "\uff15"])
def test_noncanonical_line_numbers_do_not_count_as_source_evidence(tmp_path, monkeypatch, number):
    prompts = _helpers._capture_prompts(monkeypatch)
    case = _helpers._case(GAPPED_SOURCE, {(PATH, 5)})
    changed = {}

    def change_number(context):
        block = envelope.blocks(context.text, context.paths)[PATH]
        text = envelope.escape(block.rows[5])
        original, malformed = f"5|{text}", f"{number}|{text}"
        assert context.text.split("\n").count(original) == 1
        changed.update(original=original, malformed=malformed)
        return replace(context, text=context.text.replace(original, malformed, 1))

    _helpers._alter_selection(monkeypatch, change_number)
    metrics = _helpers._measure(case, tmp_path)

    prompt = _assert_rejected(metrics, prompts)
    sent = prompt.sources.text.split("\n")
    assert changed["malformed"] in sent and changed["original"] not in sent
    assert 5 in dict(prompt.sources.lines_by_path)[PATH]


@pytest.mark.parametrize(
    ("variant", "gap_before_four", "gap_before_five"),
    [("missing", False, False), ("extra", True, True), ("shifted", False, True)],
)
def test_gap_marker_must_match_omitted_lines(
    tmp_path, monkeypatch, variant, gap_before_four, gap_before_five
):
    prompts = _helpers._capture_prompts(monkeypatch)
    case = _helpers._case(GAPPED_SOURCE, {(PATH, 5)})
    changed = {}

    def change_gap(context):
        block = envelope.blocks(context.text, context.paths)[PATH]
        rows = [f"{number}|{envelope.escape(block.rows[number])}" for number in (4, 5)]
        lines = context.text.split("\n")
        fourth, fifth = (lines.index(row, block.start, block.end) for row in rows)
        assert lines[fourth - 1] == envelope.GAP and fifth == fourth + 1
        changed.update(rows=rows, numbers=dict(context.lines_by_path)[PATH])
        if variant in ("missing", "shifted"):
            lines.pop(fourth - 1)
        if variant in ("extra", "shifted"):
            lines.insert(lines.index(rows[1]), envelope.GAP)
        return replace(context, text="\n".join(lines))

    _helpers._alter_selection(monkeypatch, change_gap)
    metrics = _helpers._measure(case, tmp_path)

    prompt = _assert_rejected(metrics, prompts)
    sent = prompt.sources.text.split("\n")
    fourth, fifth = (sent.index(row) for row in changed["rows"])
    assert (sent[fourth - 1] == envelope.GAP) is gap_before_four
    assert (sent[fifth - 1] == envelope.GAP) is gap_before_five
    assert dict(prompt.sources.lines_by_path)[PATH] == changed["numbers"]


@pytest.mark.parametrize("variant", ["duplicate", "true", "false", "out-of-order"])
def test_line_metadata_must_be_unique_ordered_integers(tmp_path, monkeypatch, variant):
    prompts = _helpers._capture_prompts(monkeypatch)
    case = _helpers._case(FIRST_LINE_SOURCE, {(PATH, 1)})
    changed = {}

    def change_metadata(context):
        numbers = dict(context.lines_by_path)[PATH]
        assert context.paths == (PATH,) and numbers is not None
        assert len(numbers) >= 2 and numbers[0] == 1
        assert tuple(sorted(set(numbers))) == numbers
        if variant == "duplicate":
            malformed = (numbers[0], *numbers)
        elif variant == "true":
            malformed = (True, *numbers[1:])
        elif variant == "false":
            malformed = (False, *numbers)
        else:
            malformed = tuple(reversed(numbers))
        changed.update(original=numbers, malformed=malformed)
        return replace(context, lines_by_path=((PATH, malformed),))

    _helpers._alter_selection(monkeypatch, change_metadata)
    metrics = _helpers._measure(case, tmp_path)

    prompt = _assert_rejected(metrics, prompts)
    numbers = dict(prompt.sources.lines_by_path)[PATH]
    assert numbers == changed["malformed"]
    if variant in ("true", "false"):
        assert any(type(number) is bool for number in numbers)
    elif variant == "duplicate":
        assert len(set(numbers)) < len(numbers)
    else:
        assert numbers == tuple(reversed(changed["original"]))


@pytest.mark.parametrize("suffix", [
    "  # left|right",
    "  # escaped \u2028 literal \\U{5C}",
    "  # left|right \u2028 literal \\U{5C}",
])
def test_authentic_rows_with_pipes_and_escapes_still_count(tmp_path, monkeypatch, suffix):
    prompts = _helpers._capture_prompts(monkeypatch)
    expected = RETURN + suffix
    source = SOURCE.replace(RETURN, expected)
    case = _helpers._case(source, {(PATH, 5)})

    metrics = _helpers._measure(case, tmp_path)

    prompt, = prompts
    rows = envelope.blocks(prompt.sources.text, prompt.sources.paths)[PATH].rows
    assert rows[5] == expected
    assert f"5|{envelope.escape(expected)}" in prompt.sources.text.split("\n")
    assert "erro" not in metrics and metrics["linhas"] == len(rows)
    assert metrics["recall_essenciais"] == 1 and metrics["completo"] is True
