"""A tight source budget still allows two local Python functions and their prerequisites."""
import pytest

from anaconda_harness import conversation, envelope
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.conversation import ChatSettings, Conversation
from tests.test_python_compare_context import DEFINITIONS, FILLER, GENERAL, PATH, project, select


@pytest.mark.parametrize("query", [
    GENERAL,
    "Explique wholesale() e retail() em shop/prices.py",
    "Explain retail() and wholesale() in \x60shop/prices.py\x60.",
    "Explain wholesale() and retail() in shop/prices.py",
])
@pytest.mark.parametrize("declaration", ["def ", "async def "])
def test_two_functions_keep_their_distinct_and_shared_setup(tmp_path, query, declaration):
    source = DEFINITIONS.replace("def ", declaration)
    scope = project(tmp_path, source + FILLER)
    chosen = select(scope, query, 700)
    assert chosen.lines_by_path == ((PATH, (1, 2, 3, 4, 5)),)
    assert chosen.text.count("VAT = 0.10") == 1
    assert list(envelope.blocks(chosen.text, chosen.paths)[PATH].rows.values()) == source.splitlines()
    assert chosen.size_bytes == len(chosen.text.encode("utf-8")) <= 700
    assert select(scope, query, chosen.size_bytes).text == chosen.text
    less = select(scope, query, chosen.size_bytes - 1)
    assert less.size_bytes < chosen.size_bytes and _within_confirmed(less, chosen)
    assert "def retail(" in less.text and "def wholesale(" in less.text
    whole = select(scope, query)
    assert "unrelated documentation" in whole.text and _within_confirmed(chosen, whole)
    assert select(scope, query, whole.size_bytes).text == whole.text
    preview = Conversation().preview(query, ChatSettings(budget=3000), scope)
    assert preview.lines_by_path == chosen.lines_by_path and preview.prompt_bytes <= 3000
    assert not scope.profile.exists()


@pytest.mark.parametrize("source", [
    "BASE = 2\ndef retail(n): return n + BASE\ndef wholesale(n): return retail(n) + 1\n",
    "BASE = 2\ndef step(n): return n + BASE\ndef retail(n): return step(n)\ndef wholesale(n): return step(n)+1\n",
    "BASE = '\u00e7\u00e3o'\r\ndef retail(n): return BASE + str(n)\r\ndef wholesale(n): return retail(n) + BASE\r\n",
])
def test_shared_local_helpers_are_not_lost_or_duplicated(tmp_path, source):
    scope = project(tmp_path, source + FILLER)
    context = select(scope, GENERAL, 600)
    assert context.text.count("BASE = ") == 1
    assert list(envelope.blocks(context.text, context.paths)[PATH].rows.values()) == source.splitlines()
    assert context.size_bytes <= 600
    assert select(scope, GENERAL, context.size_bytes).text == context.text


def test_equal_or_more_room_preserves_the_existing_whole_module_route(tmp_path, monkeypatch):
    scope = project(tmp_path, DEFINITIONS + FILLER)

    def unexpected(*args, **kwargs):
        pytest.fail("no pair-specific scan when the whole explanation already fits")

    monkeypatch.setattr(conversation, "compared_function_rows", unexpected)
    whole = select(scope, GENERAL)
    assert "unrelated documentation" in whole.text
    assert select(scope, GENERAL, whole.size_bytes).text == whole.text


def test_never_select_a_third_function_as_part_of_a_pair(tmp_path, monkeypatch):
    scope = project(tmp_path, DEFINITIONS + "def shipping(): return 88\n" + FILLER)

    def unexpected(*args, **kwargs):
        pytest.fail("three names must stay on the general route")

    monkeypatch.setattr(conversation, "compared_function_rows", unexpected)
    query = "Explain retail() and wholesale() and shipping() in shop/prices.py"
    context = select(scope, query, 700)
    assert "def shipping()" in context.text and "def retail(" in context.text and "def wholesale(" in context.text


def test_general_explanations_use_only_the_original_snapshot(tmp_path, monkeypatch):
    scope = project(tmp_path, DEFINITIONS + FILLER)
    captured = []
    read = conversation.snapshots.read_inventory

    def counted(index, paths, **options):
        captured.append(tuple(paths))
        return read(index, paths, **options)

    monkeypatch.setattr(conversation.snapshots, "read_inventory", counted)
    result = select(scope, GENERAL, 700)
    assert captured == [(PATH,)]
    assert result.lines == (1, 2, 3, 4, 5)


@pytest.mark.parametrize("source", [
    DEFINITIONS.replace("VAT = 0.10", "from shop.tax import VAT"),
    DEFINITIONS.replace("def retail", "@memo\ndef retail"),
    DEFINITIONS + "def retail(n): return 77\n",
    DEFINITIONS.replace("def wholesale", "def missing"),
    DEFINITIONS.replace("WHOLESALE = 1.15", ""),
])
def test_ambiguous_external_or_unproven_names_use_the_existing_fallback(tmp_path, monkeypatch, source):
    scope = project(tmp_path, source + FILLER)
    fallback = conversation._declared_context
    calls = []

    def checked(*args, **kwargs):
        calls.append(True)
        return fallback(*args, **kwargs)

    monkeypatch.setattr(conversation, "_declared_context", checked)
    result = select(scope, GENERAL, 700)
    assert calls and result.paths == (PATH,) and result.size_bytes <= 700
    assert "unrelated documentation" not in result.text
