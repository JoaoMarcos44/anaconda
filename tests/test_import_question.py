"""The question can request the import statement as well as its proven definition."""

import pytest

from anaconda_harness import conversation, envelope
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


APP = "shop/app.py"
PRICES = "shop/pricing.py"
IMPORT = "from .pricing import total"
SOURCE = IMPORT + "\n\n\ndef checkout(amount):\n    return total(amount)\n"
PRICE = "def total(amount):\n    return amount * 2\n"


def _snapshot(tmp_path, source=SOURCE):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {APP: source, PRICES: PRICE}, "Storefront")
    return conversation.Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def _context(revision, question, budget=16000):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


def _assert_imports(item, expected=(1,)):
    assert item.paths == (APP, PRICES)
    blocks = envelope.blocks(item.text, item.paths)
    assert tuple(blocks) == item.paths
    assert "return amount * 2" in item.text
    assert not item.restorable
    assert all(n in blocks[APP].rows for n in expected)
    assert item.lines_by_path == tuple((name, tuple(block.rows)) for name, block in blocks.items())
    if item.lines:
        assert item.lines == tuple(blocks[APP].rows)
    compact = item.base_context
    assert compact.paths == item.paths
    assert compact.restorable == ((APP, expected),)
    assert _within_confirmed(compact, item)
    assert _within_confirmed(item, compact)
    assert item.size_bytes > compact.size_bytes
    assert item.fallback_context is compact
    assert all(n not in envelope.blocks(compact.text, compact.paths)[APP].rows for n in expected)
    assert item.selection_id != compact.selection_id


@pytest.mark.parametrize("question", [
    "Explain checkout() in shop/app.py and show the import statement.",
    "Explain checkout() in shop/app.py. Include the imports.",
    "Explain checkout() in shop/app.py and show me the import.",
    "Explain checkout() in shop/app.py and please keep the import.",
    "Explique checkout() em shop/app.py e mostre as linhas dos imports.",
    "Explique checkout() em shop/app.py e mostre a linha de importação.",
    "Explique checkout() em shop/app.py, inclua as importações.",
    "Explain shop/app.py and include the import line.",
    "Explique shop/app.py e mostre os imports.",
])
def test_explicit_import_request_keeps_the_dependency_and_a_smaller_fallback(tmp_path, question):
    item = _context(_snapshot(tmp_path), question)
    _assert_imports(item)
    assert IMPORT in item.text


@pytest.mark.parametrize("suffix", [
    ".", " and show its result.", " and show import errors.", " without imports.",
    " but don't show the imports.", " but do not include the import line.",
    " without showing imports.", " and include import statistics.",
    " e não mostre as importações.", " e mostre os valores.", " for show_imports.",
])
def test_other_questions_keep_the_ordinary_compact_selection(tmp_path, suffix):
    question = "Explain checkout() in shop/app.py" + suffix
    item = _context(_snapshot(tmp_path), question)
    assert item.paths == (APP, PRICES)
    assert item.restorable == ((APP, (1,)),)
    assert IMPORT not in item.text


def test_a_second_code_name_is_not_an_import_request(tmp_path):
    item = _context(_snapshot(tmp_path), "Explain checkout() in shop/app.py and show_imports().")
    assert item.paths == (APP,)
    assert "return amount * 2" not in item.text


def test_restore_only_the_confirmable_lines_of_a_multiline_import(tmp_path):
    source = ("from .pricing import (\n    total,\n)\n"
              + "# OMIT THIS\n" * 100 + "def checkout(amount):\n    return total(amount)\n")
    item = _context(_snapshot(tmp_path, source), "Explain checkout() in shop/app.py and show imports.")
    _assert_imports(item, (1, 2, 3))
    assert "OMIT THIS" not in item.text


@pytest.mark.parametrize("question", [
    "Explain checkout() in shop/app.py and show the imports.",
    "Explain shop/app.py. Show the import lines.",
])
def test_when_the_import_does_not_fit_the_proven_dependency_still_goes(tmp_path, question):
    revision = _snapshot(tmp_path)
    generous = _context(revision, question)
    _assert_imports(generous)
    for lower in (generous.size_bytes - 1, generous.base_context.size_bytes):
        limited = _context(revision, question, lower)
        assert limited.size_bytes <= lower
        assert limited.text == generous.base_context.text
        assert limited.restorable == ((APP, (1,)),)
    exact = _context(revision, question, generous.size_bytes)
    assert exact.text == generous.text


def test_declared_alias_is_never_dropped_or_printed_twice(tmp_path):
    source = SOURCE.replace(IMPORT, IMPORT + " as invoice").replace("return total", "return invoice")
    item = _context(_snapshot(tmp_path, source), "Explain checkout() in shop/app.py and show the imports.")
    assert item.paths == (APP, PRICES)
    assert not item.restorable
    assert item.text.count("import total as invoice") == 1
    assert "return amount * 2" in item.text


@pytest.mark.parametrize("request_text, visible", [
    ("Show the import statement.", True), ("Mostre a linha de importação.", True),
    ("Do not show the imports.", False), ("Não mostre a importação.", False),
])
def test_real_prompt_keeps_the_explicit_choice_and_no_unrelated_sources(tmp_path, request_text, visible):
    files = {APP: "from .pricing import total\n" + "# OMIT THIS\n" * 80
             + "async def checkout(amount):\n    return await total(amount)\n",
             PRICES: "async def total(amount):\n    return amount * 2\n",
             "shop/unrelated.py": "def total(n):\n    return 9090\n"}
    repo = tmp_path / "checkout"
    fixture_repository(repo, files, "Shipping")
    question = f"Explain checkout() in {APP}. {request_text}"
    state = conversation.GitScope(repo, ".", tmp_path / "profile")
    _, _, prompt, _ = conversation.Conversation()._prepare(question, conversation.ChatSettings(budget=3000), state)
    assert prompt.size() <= 3000
    assert prompt.sources.paths == (APP, PRICES)
    assert "9090" not in prompt.text and "OMIT THIS" not in prompt.text
    assert (IMPORT in prompt.sources.text) is visible
    assert "return amount * 2" in prompt.text


@pytest.mark.parametrize("prefix,wait", [("", ""), ("async ", "await ")])
@pytest.mark.parametrize("kind", ["nested", "default"])
@pytest.mark.parametrize("spacing", ["", "\n\n"], ids=["whole", "excerpt"])
def test_proven_entry_point_is_sent_once_and_all_reductions_stay_confirmed(tmp_path, prefix, wait, kind, spacing):
    # The automatic provenance of a local helper takes precedence over optional import evidence.
    order = f"{IMPORT}\n{spacing}{prefix}def checkout():\n    return {wait}total()\n"
    helper = f"{prefix}def rate():\n    return 41\n"
    if kind == "nested":
        total = f"{prefix}def total():\n    {prefix}def rate():\n        return 41\n    return {wait}rate()\n"
    else:
        total = helper + f"{prefix}def total(chosen=rate):\n    return {wait}chosen()\n"
    repo = tmp_path / "repo"
    other = "shop/unused.py"
    files = {APP: order, PRICES: total, other: "def rate():\n    return 99\n"}
    rev = fixture_repository(repo, files, "Entry point")
    state = conversation.Revision(repo, repo, rev, ".", tmp_path / "profile", ScopePolicy())
    question = "Explain checkout() in shop/app.py."
    automatic = _context(state, question)
    explicit = _context(state, question + " Show the import statement.")
    assert automatic.paths == explicit.paths == (APP, PRICES)
    assert automatic.text == explicit.text
    assert explicit.text.count(IMPORT) == 1
    assert "return 41" in explicit.text and "return 99" not in explicit.text
    assert not explicit.restorable
    compact = explicit.fallback_context
    assert compact is not None
    if spacing:
        assert compact.paths == explicit.paths and compact.restorable == ((APP, (1,)),)
        assert dict(explicit.lines_by_path)[APP] == (1, 4, 5)
        assert dict(compact.lines_by_path)[APP] == (4, 5)
    else:
        assert compact.lines_by_path == ((APP, None),) and not compact.restorable
        assert dict(explicit.lines_by_path)[APP] is None and compact.text.count(IMPORT) == 1
    assert _context(state, question + " Include the imports.", explicit.size_bytes - 1).text == compact.text
    while compact:
        assert _within_confirmed(compact, explicit)
        compact = compact.fallback_context
