"""The context benchmark must account for every source passage it submits."""
from dataclasses import replace
import importlib.util
import json
from pathlib import Path

import pytest

from anaconda_harness import chat_context, conversation, cross_file, envelope, line_context, target_context


_SPEC = importlib.util.spec_from_file_location(
    "_rsi_unaccounted_helpers", Path(__file__).with_name("test_rsi_prompt_line_grounding.py")
)
_helpers = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_helpers)
ab = _helpers.ab

JAVA = "src/sub/Conta (ação).java"
OTHER = "src/sub/apoio.py"
REFERENCE = "src/sub/cálculo (local).py"
JAVA_LINE = "    int saldo() { return 1; }"
OMITTED_LINE = "    int outra = 42;"
FILES = {
    JAVA: "class Conta {\n" + JAVA_LINE + "\n" + OMITTED_LINE + "\n}\n",
    OTHER: "valor = 2\n",
    REFERENCE: "ALVO = 'café \\U{41}'\r\n# α\u2028β\r\n",
}
REFERENCE_HEADER = "Referência Python integral do commit em JSON (apenas referência)"


def _prompt(context):
    return conversation.Prompt("Instrução local.", context, [{"role": "user", "content": "Explique as fontes."}])


def _layout(name):
    target = envelope.block(JAVA, "alvo", [(2, JAVA_LINE)])
    if name == "numbered":
        other = envelope.block(OTHER, "dependência", [(1, "valor = 2")])
        return [target, other], ((JAVA, (2,)), (OTHER, (1,))), ()
    if name == "reference":
        whole = _helpers._source_json({REFERENCE: FILES[REFERENCE]}, REFERENCE_HEADER)
        return [target, whole], ((JAVA, (2,)), (REFERENCE, None)), (REFERENCE,)
    whole = _helpers._source_json({REFERENCE: FILES[REFERENCE]}, chat_context._FULL_HEADER)
    return [whole, target], ((REFERENCE, None), (JAVA, (2,))), ()


def _context(name, *, extra=None, position=None):
    parts, declared, references = _layout(name)
    if extra is not None:
        index = {"before": 0, "between": 1, "after": len(parts)}[position]
        parts.insert(index, extra)
    return chat_context.SourceContext(
        None, tuple(path for path, _ in declared), "\n".join(parts),
        reference_paths=references, lines_by_path=declared,
    )


@pytest.mark.parametrize("layout", ["numbered", "reference", "whole-first"])
@pytest.mark.parametrize("position", ["before", "between", "after"])
@pytest.mark.parametrize("extra", [OMITTED_LINE, "valor_inventado = 11"], ids=["original", "invented"])
def test_unaccounted_text_around_sources_is_rejected(layout, position, extra):
    context = _context(layout, extra=extra, position=position)
    prompt = _prompt(context)
    assert extra in prompt.text

    with pytest.raises(ValueError):
        ab._verified_lines(prompt, FILES)


@pytest.mark.parametrize("position", ["before", "after"])
@pytest.mark.parametrize("extra", [OMITTED_LINE, "valor_inventado = 11"], ids=["original", "invented"])
def test_unaccounted_text_around_whole_json_is_rejected(position, extra):
    whole = _helpers._source_json({REFERENCE: FILES[REFERENCE]}, chat_context._FULL_HEADER)
    parts = [extra, whole] if position == "before" else [whole, extra]
    context = chat_context.SourceContext(None, (REFERENCE,), "\n".join(parts))
    prompt = _prompt(context)
    assert extra in prompt.text

    with pytest.raises(ValueError):
        ab._verified_lines(prompt, FILES)


@pytest.mark.parametrize("layout", ["numbered", "reference", "whole-first"])
def test_untouched_mixed_and_numbered_contexts_keep_their_lines(layout):
    context = _context(layout)
    expected = {(JAVA, 2)}
    if layout == "numbered":
        expected.add((OTHER, 1))
    else:
        expected.update({(REFERENCE, 1), (REFERENCE, 2)})

    assert ab._verified_lines(_prompt(context), FILES) == expected


def test_whole_json_preserves_unicode_crlf_escapes_and_path():
    whole = _helpers._source_json({REFERENCE: FILES[REFERENCE]})
    context = chat_context.SourceContext(None, (REFERENCE,), whole)
    assert json.loads(whole.split("\n", 1)[1]) == {REFERENCE: FILES[REFERENCE]}

    assert ab._verified_lines(_prompt(context), FILES) == {(REFERENCE, 1), (REFERENCE, 2)}


def test_notes_emitted_for_cited_lines_and_omissions_are_accepted():
    context = line_context._fit(
        None, 10_000, [line_context._Cited(JAVA, 2, 3)],
        {JAVA: ab.physical_lines(FILES[JAVA])}, {JAVA: {2}},
    )
    assert context is not None and len(context.notes) == 2
    assert "Ficaram de fora" in context.notes[1]

    assert ab._verified_lines(_prompt(context), FILES) == {(JAVA, 2)}


def test_java_candidate_note_without_notes_metadata_is_accepted():
    source = ("class Conta {\n"
              "    int saldo() { return auxiliar(); }\n"
              "    int auxiliar() { return 42; }\n"
              "}\n")
    methods = {JAVA: {"saldo": [(2, 2)], "+": [(3, 3)]}}
    context = target_context._java_target_context({JAVA: source}, None, JAVA, "saldo", 10_000, methods)
    assert context is not None and context.notes == ()
    assert envelope.AUXILIARY + "3-3" in context.text

    assert ab._verified_lines(_prompt(context), {JAVA: source}) == {(JAVA, 2), (JAVA, 3)}


def test_whole_json_may_be_followed_by_a_real_unresolved_label():
    whole = _helpers._source_json({REFERENCE: FILES[REFERENCE]}, chat_context._FULL_HEADER)
    context = chat_context.SourceContext(None, (REFERENCE,), whole)
    label = [cross_file.Omission("Decimal", "tipo", cross_file.EXTERNAL)]
    context = replace(context, text=conversation._dependency_payload(context, REFERENCE, label))
    assert envelope.UNRESOLVED in context.text

    assert ab._verified_lines(_prompt(context), FILES) == {(REFERENCE, 1), (REFERENCE, 2)}


@pytest.mark.parametrize("extra", [
    envelope.UNRESOLVED + "valor_inventado = 11",
    envelope.UNRESOLVED + "Decimal (tipo, externo)\n" + envelope.UNRESOLVED + "Extra (tipo, externo)",
    "As linhas de campo candidato mostram um campo literal candidato pelo identificador retornado.",
    envelope.GAP,
    "@@ arquivo-desconhecido.py (alvo)",
    "",
])
def test_metadata_like_lines_are_not_free_text_after_a_json_reference(extra):
    context = _context("reference", extra=extra, position="after")
    with pytest.raises(ValueError):
        ab._verified_lines(_prompt(context), FILES)


@pytest.mark.parametrize("variant", ["missing", "between", "repeated", "multiline", "moved-legend"])
def test_notes_must_match_the_single_declared_prefix(variant):
    note = f"linhas citadas na pergunta: {JAVA}:2"
    parts, declared, _ = _layout("numbered")
    notes = (note,)
    if variant == "between":
        parts.insert(1, note)
    elif variant == "repeated":
        parts[:0] = [note, note]
    elif variant == "multiline":
        notes = (note + "\n" + OMITTED_LINE,)
        parts.insert(0, notes[0])
    elif variant == "moved-legend":
        parts[:0] = [note, envelope.legend("\n".join(parts))]
    context = chat_context.SourceContext(
        None, tuple(path for path, _ in declared), "\n".join(parts), lines_by_path=declared, notes=notes,
    )
    with pytest.raises(ValueError):
        ab._verified_lines(_prompt(context), FILES)


def test_valid_whole_file_omission_must_follow_the_file_it_describes():
    whole = _helpers._source_json({REFERENCE: FILES[REFERENCE]}, chat_context._FULL_HEADER)
    text = envelope.UNRESOLVED + "Decimal (tipo, externo)\n" + whole
    context = chat_context.SourceContext(None, (REFERENCE,), text)
    with pytest.raises(ValueError):
        ab._verified_lines(_prompt(context), FILES)


def test_empty_source_or_only_a_declared_notice_never_earns_line_credit():
    bare = chat_context.SourceContext(None, (), "")
    note = "nenhuma definição encontrada"
    notice = chat_context.SourceContext(None, (), note, notes=(note,))
    assert ab._verified_lines(_prompt(bare), FILES) == set()
    assert ab._verified_lines(_prompt(notice), FILES) == set()
    with pytest.raises(ValueError):
        ab._verified_lines(_prompt(replace(bare, text=OMITTED_LINE)), FILES)


def test_unaccounted_text_fails_the_measured_arm(tmp_path, monkeypatch):
    case = _helpers._case(_helpers.SOURCE, {(_helpers.PATH, 5)})
    _helpers._alter_selection(monkeypatch, lambda context: replace(context, text=context.text + "\nvalor_inventado = 11"))

    metrics = _helpers._measure(case, tmp_path)

    assert "erro" in metrics and metrics["linhas"] == 0
    assert metrics["recall_essenciais"] == 0 and metrics["completo"] is False
