"""Explicit Python comparisons should keep both local definitions and their prerequisites."""
import pytest

from anaconda_harness import conversation, envelope
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository


PATH = "shop/prices.py"
PAIR = "Compare retail() e wholesale() em `shop/prices.py`."
GENERAL = "Explique retail() e wholesale() em `shop/prices.py`."
FILLER = "".join(f"# unrelated documentation about shipping {i}\n" for i in range(180))
DEFINITIONS = (
    "VAT = 0.10\nRETAIL = 1.30\nWHOLESALE = 1.15\n"
    "def retail(n): return n * RETAIL + VAT\n"
    "def wholesale(n): return n * WHOLESALE + VAT\n"
)


def project(tmp_path, source):
    root = tmp_path / "repo"
    fixture_repository(root, {PATH: source}, "Two prices")
    return GitScope(root, ".", tmp_path / "profile")


def select(scope, query=PAIR, budget=32_000):
    target = conversation._question_target(query)
    return conversation._build_context(scope.revision(), budget, target, question=query)


@pytest.mark.parametrize("query", [
    PAIR,
    "Compare wholesale() e retail() em `shop/prices.py`.",
    "Compare `retail` and `wholesale` in `shop/prices.py`.",
    "Compare `retail()` and `wholesale()` in `shop/prices.py`.",
    "Compare retail() com `wholesale` em `shop/prices.py`.",
    "Compare `retail` with wholesale() in shop/prices.py.",
])
def test_explicit_pair_is_one_complete_local_selection(tmp_path, query):
    scope = project(tmp_path, DEFINITIONS + FILLER)
    result = select(scope, query)
    assert result.lines_by_path == ((PATH, (1, 2, 3, 4, 5)),)
    assert result.text.count("VAT = 0.10") == 1
    assert "unrelated documentation" not in result.text
    assert result.size_bytes < len(FILLER.encode("utf-8"))
    preview = Conversation().preview(query, ChatSettings(budget=32_000), scope)
    assert preview.lines_by_path == result.lines_by_path
    assert not scope.profile.exists()


@pytest.mark.parametrize("code", [
    DEFINITIONS + "def retail(n): return n * 2\n",
    DEFINITIONS + "retail = wholesale\n",
    DEFINITIONS.replace("def retail(n)", "def another(n)"),
    DEFINITIONS.replace("VAT = 0.10", "from tax import VAT"),
    DEFINITIONS.replace("VAT = 0.10\n", ""),
])
def test_unproven_pair_preserves_the_entire_cited_file(tmp_path, code):
    result = select(project(tmp_path, code + FILLER))
    assert "unrelated documentation" in result.text


def test_a_small_file_keeps_its_shorter_representation(tmp_path):
    source = "def retail():return 2\ndef wholesale():return 1\n"
    scope = project(tmp_path, source)
    result = select(scope)
    assert result.size_bytes <= select(scope, GENERAL).size_bytes
    assert "def retail" in result.text and "def wholesale" in result.text


@pytest.mark.parametrize("query", [
    GENERAL,
    "Compare retail() e wholesale() em `shop/prices.py` e explique shipping().",
    "Compare retail() e wholesale() em `shop/prices.py` e descreva o arquivo inteiro.",
    "Compare retail() e wholesale() e shipping() em `shop/prices.py`.",
])
def test_other_requests_keep_the_full_module_when_it_fits(tmp_path, query):
    scope = project(tmp_path, DEFINITIONS + "def shipping(): return 20\n" + FILLER)
    context = select(scope, query)
    assert "def shipping()" in context.text and "unrelated documentation" in context.text


def test_comparison_of_two_constants_uses_the_existing_fallback(tmp_path):
    scope = project(tmp_path, DEFINITIONS + FILLER)
    context = select(scope, "Compare `RETAIL` and `WHOLESALE` in `shop/prices.py`.")
    assert "RETAIL = 1.30" in context.text and "WHOLESALE = 1.15" in context.text


def test_compared_local_functions_can_share_a_helper_and_module_setup(tmp_path):
    source = (
        "TAX = 3\n"
        "def extra(n): return n + TAX\n"
        "def retail(n): return extra(n)\n"
        "def wholesale(n): return extra(n) - 2\n"
    )
    scope = project(tmp_path, source + FILLER)
    context = select(scope)
    assert context.lines == (1, 2, 3, 4)
    assert list(envelope.blocks(context.text, context.paths)[PATH].rows.values()) == source.splitlines()
    assert select(scope, budget=context.size_bytes).text == context.text


def test_switching_between_compare_and_explain_never_reuses_a_different_selection(tmp_path, monkeypatch):
    scope = project(tmp_path, DEFINITIONS + FILLER)
    chat, settings = Conversation(), ChatSettings(budget=32_000)
    approvals, prompts = [], []

    def submit(prompt, *args, **kwargs):
        prompts.append(prompt.text)
        return "OK", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    for query in (PAIR, GENERAL, PAIR):
        chat.ask(query, settings, scope, confirm=lambda ctx: approvals.append(ctx) or True)
    assert len(approvals) == 3
    assert ["unrelated documentation" in text for text in prompts] == [False, True, False]
    assert approvals[0].text == approvals[-1].text
