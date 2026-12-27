"""An annotated intermediate assignment may contribute one proven returned helper."""

import pytest

from anaconda_harness import conversation
from anaconda_harness.conversation import ChatSettings, Prompt
from anaconda_harness.slicing import _conversation_source_variants
from tests.test_python_guarded_return import LEAF, QUESTION, excerpt, revision, source


MIDDLE = "def middle(x):\n    value: int = leaf(x)\n    return value + 1\n"


@pytest.mark.parametrize("annotation,newline,documented", [
    ("", "\n", False),
    (": int", "\n", False),
    (": list[int]", "\r\n", False),
    (": typing.Mapping[str, list[int]]", "\n", True),
    (": package.types.Result", "\n", False),
], ids=["unannotated", "simple", "generic-crlf", "qualified-generic-docstring", "qualified"])
def test_intermediate_assignment_keeps_the_leaf_and_its_state(tmp_path, annotation, newline, documented):
    doc = '    """Intermediate function."""\n' if documented else ""
    middle = f"def middle(x):\n{doc}    value{annotation} = leaf(x)\n    return value + 1\n"
    context = excerpt(revision(tmp_path, source(middle=middle, newline=newline)))

    assert "def target(x):" in context.text and "def middle(x):" in context.text
    assert "def leaf(x):" in context.text
    assert "return x * RATE" in context.text and "RATE = 17" in context.text
    assert "FORA_DO_RECORTE" not in context.text


def test_typed_leaf_and_state_are_an_atomic_budget_fallback(tmp_path):
    scope = revision(tmp_path, source(middle=MIDDLE))
    expanded = excerpt(scope)
    fallback = expanded.fallback_context

    assert "def leaf(x):" in expanded.text and "RATE = 17" in expanded.text
    assert fallback is not None and "def middle(x):" in fallback.text
    assert "def leaf(x):" not in fallback.text and "RATE = 17" not in fallback.text

    exact = excerpt(scope, expanded.size_bytes)
    smaller = excerpt(scope, expanded.size_bytes - 1)
    assert "def leaf(x):" in exact.text and "RATE = 17" in exact.text
    assert "def middle(x):" in smaller.text
    assert "def leaf(x):" not in smaller.text and "RATE = 17" not in smaller.text
    assert exact.size_bytes <= expanded.size_bytes and smaller.size_bytes < expanded.size_bytes

    settings = ChatSettings()
    messages = conversation._messages([], QUESTION)
    boundary = Prompt(settings.instructions, expanded, messages).size()
    for offset, expected in ((0, expanded), (-1, fallback)):
        prompt = Prompt(settings.instructions, expanded, conversation._messages([], QUESTION))
        size = prompt.fit_history([], boundary + offset)
        assert prompt.sources.text == expected.text and prompt.sources.lines == expected.lines
        assert size == len(prompt.text.encode("utf-8")) <= boundary + offset


@pytest.mark.parametrize("annotation", [
    "annotation_only()",
    "list[annotation_only()]",
    "annotation_only() if x else int",
], ids=["call", "nested-call", "conditional-call"])
def test_unevaluated_local_annotation_does_not_hide_the_real_helper(tmp_path, annotation):
    prefix = "def annotation_only():\n    return 'ANNOTATION_ONLY_MARKER'\n"
    middle = f"def middle(x):\n    value: {annotation} = leaf(x)\n    return value + 1\n"
    context = excerpt(revision(tmp_path, source(prefix=prefix, middle=middle)))

    assert "def middle(x):" in context.text and "def leaf(x):" in context.text
    assert "RATE = 17" in context.text
    assert "def annotation_only():" not in context.text and "ANNOTATION_ONLY_MARKER" not in context.text


def test_call_in_annotation_is_not_added_alongside_the_actual_callee(tmp_path):
    middle = "def middle(x):\n    value: leaf(x) = actual(x)\n    return value + 1\n"
    leaf = LEAF + "def actual(x):\n    return x + 7  # ACTUAL_CALLEE\n"
    context = excerpt(revision(tmp_path, source(middle=middle, leaf=leaf)))

    assert "ACTUAL_CALLEE" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


@pytest.mark.parametrize("statement", [
    "value: leaf(x)",
    "value: leaf(x) = 1",
    "value: leaf(x) = unknown(x)",
], ids=["no-value", "literal-value", "unknown-callee"])
def test_call_found_only_in_an_annotation_is_not_a_dependency(tmp_path, statement):
    middle = f"def middle(x):\n    {statement}\n    return value\n"
    context = excerpt(revision(tmp_path, source(middle=middle)))

    assert "def middle(x):" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


@pytest.mark.parametrize("statement,returned", [
    ("value: int = leaf(x)", "1"),
    ("value: int = leaf(x)", "value if x else 0"),
    ("value: int = leaf(x)", "value and 1"),
    ("x.value: int = leaf(x)", "x.value"),
    ("x[0]: int = leaf(x)", "x[0]"),
], ids=["ignored-value", "conditional-return", "short-circuit-return", "attribute-target", "subscript-target"])
def test_only_a_simple_assignment_used_unconditionally_in_the_return_can_add_the_leaf(
        tmp_path, statement, returned):
    middle = f"def middle(x):\n    {statement}\n    return {returned}\n"
    context = excerpt(revision(tmp_path, source(middle=middle)))

    assert "def middle(x):" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


@pytest.mark.parametrize("middle", [
    "def middle(x):\n    if x is None:\n        value: int = leaf(x)\n        return value\n    return 0\n",
    "def middle(x):\n    if x is None:\n        return 0\n    value: int = leaf(x)\n    return value + 1\n",
    "def middle(x):\n    if x is not None:\n        return 0\n    return leaf(x)\n",
], ids=["assignment-in-guard", "assignment-after-guard", "unsupported-guard"])
def test_annotated_assignments_do_not_widen_guarded_returns(tmp_path, middle):
    context = excerpt(revision(tmp_path, source(middle=middle)))

    assert "def middle(x):" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


@pytest.mark.parametrize("middle,leaf,prefix", [
    ("def middle(x, leaf=lambda y: y):\n    value: int = leaf(x)\n    return value + 1\n", LEAF, ""),
    (MIDDLE, LEAF + "leaf = lambda x: x\n", ""),
    (MIDDLE, LEAF + "def leaf(x):\n    return 99\n", ""),
    ("def middle(x):\n    return 99\n" + MIDDLE, LEAF, ""),
    (MIDDLE, "@decorate\n" + LEAF, "def decorate(fn): return fn\n"),
    (MIDDLE, "async def leaf(x):\n    return x * RATE\nRATE = 17\n", ""),
], ids=["shadowed-leaf", "rebound-leaf", "duplicate-leaf", "duplicate-middle", "decorated-leaf", "async-leaf"])
def test_ambiguous_or_shadowed_functions_do_not_add_the_typed_leaf(tmp_path, middle, leaf, prefix):
    context = excerpt(revision(tmp_path, source(middle=middle, leaf=leaf, prefix=prefix)))

    assert "def middle(" in context.text
    assert "return x * RATE" not in context.text and "RATE = 17" not in context.text


def test_a_shadowed_middle_does_not_start_the_typed_chain(tmp_path):
    target = "def target(x, middle=lambda y: y):\n    return middle(x)\n"
    context = excerpt(revision(tmp_path, source(target=target, middle=MIDDLE)))

    assert "def target(" in context.text
    assert "def middle(x):" not in context.text and "def leaf(x):" not in context.text


def test_annotated_assignment_in_the_target_does_not_expand_a_second_hop(tmp_path):
    target = "def target(x):\n    value: int = middle(x)\n    return value + 1\n"
    context = excerpt(revision(tmp_path, source(target=target, middle=MIDDLE)))

    assert "def target(x):" in context.text and "def middle(x):" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


def test_typed_chain_stops_at_the_third_definition(tmp_path):
    leaf = "def leaf(x):\n    return deeper(x)\ndef deeper(x):\n    return 'DEEP_MARKER'\n"
    content = source(middle=MIDDLE, leaf=leaf)
    rows, _, _, _, _ = _conversation_source_variants(content, "target", 16_000)
    general = "\n".join(rows.values())
    context = excerpt(revision(tmp_path, content))

    assert "def middle(x):" in general and "def leaf(x):" not in general
    assert "def leaf(x):" in context.text
    assert "def deeper(x):" not in context.text and "DEEP_MARKER" not in context.text
