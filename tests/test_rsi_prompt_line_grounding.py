"""Check that benchmarked Python lines are present in the captured conversation prompt."""
from dataclasses import replace
import importlib.util
import json
from pathlib import Path

import pytest

from anaconda_harness import chat_context, conversation, envelope
from anaconda_harness.target_context import _source_json

# The installed-wheel runner imports tests outside the checkout. The evaluator lives in this tree.
_SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_contexto.py"
_SPEC = importlib.util.spec_from_file_location("ab_contexto_prompt_lines", _SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)


PATH = "shop/precos.py"
REFERENCE = "shop/promocao.py"
BUDGET = 3_000
SOURCE = (
    "TAXA = 0.10\n"
    "def desconto(valor):\n"
    "    return valor * 0.80\n"
    "def total(valor):\n"
    "    return valor * (1 + TAXA)\n"
    + "".join(f"# Valores de estoque para a tabela {number}.\n" for number in range(180))
)
WHOLE_SOURCE = "TAXA = 0.10\ndef total(valor):\n    return valor * (1 + TAXA)\n"
REFERENCE_SOURCE = "DESCONTO = 0.15\ndef promocao(valor):\n    return valor * (1 - DESCONTO)\n"


def _case(source, essential, *, whole=False, extra_files=None):
    question = (f"Explique o arquivo `{PATH}`." if whole
                else f"Explique total() em `{PATH}`.")
    return ab.Case(
        "prompt-lines", "python", {PATH: source, **(extra_files or {})}, question, PATH, "total", "",
        frozenset(essential), frozenset(),
    )


def _capture_prompts(monkeypatch):
    prompts = []
    original = ab._capture_request

    def capture_request(captures):
        capture = original(captures)

        def record(prompt, settings, *, authorized=False, data_dir=None):
            prompts.append(prompt)
            return capture(prompt, settings, authorized=authorized, data_dir=data_dir)

        return record

    monkeypatch.setattr(ab, "_capture_request", capture_request)
    return prompts


def _alter_selection(monkeypatch, alter):
    build = conversation._build_context

    def build_then_alter(*args, **kwargs):
        return alter(build(*args, **kwargs))

    monkeypatch.setattr(conversation, "_build_context", build_then_alter)


def _measure(case, tmp_path):
    return ab._measure_arm(lambda: ab.select_anaconda(case, BUDGET, tmp_path / "work"), case, len)


def test_numbered_prompt_counts_only_rows_shown_across_a_gap(tmp_path, monkeypatch):
    prompts = _capture_prompts(monkeypatch)
    case = _case(SOURCE, {(PATH, 3)})

    metrics = _measure(case, tmp_path)

    prompt, = prompts
    context = prompt.sources
    rows = envelope.blocks(context.text, context.paths)[PATH].rows
    assert envelope.GAP in context.text.split("\n")
    assert 3 not in rows and 5 in rows
    assert all(SOURCE.splitlines()[number - 1] == text for number, text in rows.items())
    assert set(dict(context.lines_by_path)[PATH]) == set(rows)
    assert "erro" not in metrics and metrics["linhas"] == len(rows)
    assert metrics["recall_essenciais"] == 0 and metrics["completo"] is False


def test_omitted_essential_row_in_metadata_cannot_make_a_case_complete(tmp_path, monkeypatch):
    prompts = _capture_prompts(monkeypatch)
    case = _case(SOURCE, {(PATH, 3)})

    def add_omitted_row(context):
        numbers = dict(context.lines_by_path)[PATH]
        assert context.paths == (PATH,) and numbers is not None and 3 not in numbers
        return replace(context, lines_by_path=((PATH, tuple(sorted((*numbers, 3)))),))

    _alter_selection(monkeypatch, add_omitted_row)
    metrics = _measure(case, tmp_path)

    prompt, = prompts
    assert 3 in dict(prompt.sources.lines_by_path)[PATH]
    assert 3 not in envelope.blocks(prompt.sources.text, prompt.sources.paths)[PATH].rows
    assert "    return valor * 0.80" not in prompt.text
    assert metrics["recall_essenciais"] == 0 and metrics["completo"] is False
    assert "erro" in metrics and metrics["linhas"] == 0


def test_changed_row_text_cannot_count_as_original_source_evidence(tmp_path, monkeypatch):
    prompts = _capture_prompts(monkeypatch)
    case = _case(SOURCE, {(PATH, 5)})
    original = "5|    return valor * (1 + TAXA)"
    changed = "5|    return valor * (1 + 0.20)"

    def change_row(context):
        assert original in context.text and 5 in dict(context.lines_by_path)[PATH]
        return replace(context, text=context.text.replace(original, changed, 1))

    _alter_selection(monkeypatch, change_row)
    metrics = _measure(case, tmp_path)

    prompt, = prompts
    assert changed in prompt.text and original not in prompt.text
    assert 5 in dict(prompt.sources.lines_by_path)[PATH]
    assert metrics["recall_essenciais"] == 0 and metrics["completo"] is False
    assert "erro" in metrics and changed not in metrics["erro"]


def test_whole_file_json_counts_the_actual_source(tmp_path, monkeypatch):
    prompts = _capture_prompts(monkeypatch)
    case = _case(WHOLE_SOURCE, {(PATH, 3)}, whole=True)

    metrics = _measure(case, tmp_path)

    prompt, = prompts
    assert dict(prompt.sources.lines_by_path) == {PATH: None}
    assert json.loads(prompt.sources.text.split("\n", 1)[1]) == {PATH: WHOLE_SOURCE}
    assert "erro" not in metrics and metrics["linhas"] == 3
    assert metrics["recall_essenciais"] == 1 and metrics["completo"] is True


def test_whole_file_metadata_cannot_cover_a_line_missing_from_json(tmp_path, monkeypatch):
    prompts = _capture_prompts(monkeypatch)
    case = _case(WHOLE_SOURCE, {(PATH, 3)}, whole=True)

    def remove_line(context):
        assert dict(context.lines_by_path) == {PATH: None}
        header, _, body = context.text.partition("\n")
        assert json.loads(body) == {PATH: WHOLE_SOURCE}
        truncated = "TAXA = 0.10\ndef total(valor):\n"
        return replace(context, text=header + "\n" + chat_context._json({PATH: truncated}))

    _alter_selection(monkeypatch, remove_line)
    metrics = _measure(case, tmp_path)

    prompt, = prompts
    assert dict(prompt.sources.lines_by_path) == {PATH: None}
    assert json.loads(prompt.sources.text.split("\n", 1)[1])[PATH] != WHOLE_SOURCE
    assert "return valor * (1 + TAXA)" not in prompt.text
    assert metrics["recall_essenciais"] == 0 and metrics["completo"] is False
    assert "erro" in metrics


def test_numbered_selection_and_whole_json_reference_are_both_grounded(tmp_path, monkeypatch):
    prompts = _capture_prompts(monkeypatch)
    case = _case(SOURCE, {(REFERENCE, 3)}, extra_files={REFERENCE: REFERENCE_SOURCE})

    def add_reference(context):
        assert context.paths == (PATH,) and dict(context.lines_by_path)[PATH] is not None
        reference = _source_json({REFERENCE: REFERENCE_SOURCE},
                                 "Referência Python integral do commit em JSON (apenas referência)")
        return replace(context, paths=(*context.paths, REFERENCE), text=context.text + "\n" + reference,
                       reference_paths=(REFERENCE,), lines_by_path=(*context.lines_by_path, (REFERENCE, None)))

    _alter_selection(monkeypatch, add_reference)
    metrics = _measure(case, tmp_path)

    prompt, = prompts
    assert envelope.blocks(prompt.sources.text, prompt.sources.paths)[PATH].rows
    assert dict(prompt.sources.lines_by_path)[REFERENCE] is None
    assert json.loads(prompt.sources.text.split("\n")[-1]) == {REFERENCE: REFERENCE_SOURCE}
    assert "erro" not in metrics and metrics["recall_essenciais"] == 1
    assert metrics["completo"] is True


@pytest.mark.parametrize("variant", ["wrong-row", "repeated-block", "hidden-cost"])
def test_duplicate_or_unreported_rows_cannot_improve_precision(tmp_path, monkeypatch, variant):
    prompts = _capture_prompts(monkeypatch)
    case = _case(SOURCE, {(PATH, 5)})

    def change(context):
        block = envelope.blocks(context.text, context.paths)[PATH]
        assert 5 in block.rows and len(block.rows) >= 2
        if variant == "hidden-cost":
            return replace(context, lines_by_path=((PATH, (5,)),))
        if variant == "repeated-block":
            return replace(context, text=context.text + "\n" + block.render())
        row = "5|" + block.rows[5]
        return replace(context, text=context.text.replace(row, "5|    return invented\n" + row))

    _alter_selection(monkeypatch, change)
    metrics = _measure(case, tmp_path)
    assert len(prompts) == 1
    assert "erro" in metrics and "invented" not in metrics["erro"]
    assert metrics["precisao_relevantes"] == metrics["linhas"] == 0
    assert metrics["completo"] is False


def test_source_object_alone_is_not_a_submitted_prompt(tmp_path, monkeypatch):
    original = ab._capture_request
    case = _case(SOURCE, {(PATH, 5)})
    calls = []

    def recorder(captures):
        submit = original(captures)

        def omit(prompt, settings, **options):
            assert "5|    return valor" in prompt.sources.text
            calls.append(prompt)
            prompt.text = prompt.text.replace(prompt.sources.text, "", 1)
            return submit(prompt, settings, **options)

        return omit

    monkeypatch.setattr(ab, "_capture_request", recorder)
    metrics = _measure(case, tmp_path)
    assert len(calls) == 1 and "5|    return valor" not in calls[0].text
    assert "erro" in metrics and metrics["completo"] is False
    assert metrics["recall_essenciais"] == 0


def test_duplicate_json_key_cannot_replace_a_different_value(tmp_path, monkeypatch):
    prompts = _capture_prompts(monkeypatch)
    case = _case(WHOLE_SOURCE, {(PATH, 3)}, whole=True)

    def duplicate(context):
        header, _, body = context.text.partition("\n")
        duplicate_key = chat_context._json({PATH: "invented"})[:-1]
        return replace(context, text=header + "\n" + duplicate_key + "," + body[1:])

    _alter_selection(monkeypatch, duplicate)
    metrics = _measure(case, tmp_path)
    prompt, = prompts
    assert json.loads(prompt.sources.text.split("\n", 1)[1]) == {PATH: WHOLE_SOURCE}
    assert "erro" in metrics and "invented" not in metrics["erro"]
    assert metrics["completo"] is False and metrics["recall_essenciais"] == 0


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_numbered_sources_round_trip_physical_lines_and_escapes(tmp_path, monkeypatch, newline):
    source = SOURCE.replace("    return valor * (1 + TAXA)", "    return valor * (1 + TAXA)  # α\u2028β \\U{5C}")
    source = source.replace("\n", newline)
    case = _case(source, {(PATH, 5)})
    prompts = _capture_prompts(monkeypatch)
    metrics = _measure(case, tmp_path)
    prompt, = prompts
    rows = envelope.blocks(prompt.sources.text, prompt.sources.paths)[PATH].rows
    assert rows[5] == source.split(newline)[4]
    assert "erro" not in metrics and metrics["completo"] is True
    assert metrics["linhas"] == len(rows)
