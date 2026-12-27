"""A second part of the question must not get lost behind a focused file excerpt."""
from unittest.mock import Mock

import pytest

from anaconda_harness import providers
from anaconda_harness.conversation import Cancelled, ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


PATH = "cart/pricing.py"
SOURCE = """RATE = 4

def packing_cost(quantity):
    return quantity * RATE

def total(items):
    return sum(items) + packing_cost(len(items))

def label(value):
    return str(value)
"""
NARROW = "Explain packing_cost in cart/pricing.py."
BROADER = "Explain packing_cost in cart/pricing.py and outline the module."
CALLS = "Explain packing_cost in cart/pricing.py and list its callers."


@pytest.fixture
def scope(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {PATH: SOURCE}, "Shipping")
    return GitScope(repo, ".", tmp_path / "data")


@pytest.mark.parametrize("question", [
    BROADER,
    "How does packing_cost in cart/pricing.py work and what is the purpose of this file?",
    "Explain packing_cost in cart/pricing.py, then describe the remaining functions.",
    "Explain packing_cost in cart/pricing.py and how the file is organized.",
    "Explique packing_cost em cart/pricing.py e descreva o módulo.",
    "Explique packing_cost em cart/pricing.py e como o arquivo está organizado.",
    "Explique a função packing_cost em cart/pricing.py e as demais rotinas.",
])
def test_file_question_keeps_other_definitions(scope, question):
    for size in (3000, 32000):
        view = Conversation().preview(question, ChatSettings(budget=size), scope)
        assert view.prompt_bytes <= size
        rows = dict(view.lines_by_path)[PATH]
        assert rows is None or {1, 3, 4, 6, 7, 9, 10} <= set(rows)


@pytest.mark.parametrize("question", [
    NARROW,
    "Explain packing_cost in the file cart/pricing.py.",
    "Como funciona packing_cost no arquivo cart/pricing.py?",
    "How does packing_cost in cart/pricing.py use the rate and quantity?",
])
def test_file_as_part_of_the_citation_keeps_the_short_answer(scope, question):
    view = Conversation().preview(question, ChatSettings(budget=32000), scope)
    assert view.lines_by_path == ((PATH, (1, 3, 4)),)


@pytest.mark.parametrize("question", [
    CALLS,
    "How does packing_cost in cart/pricing.py work and who calls it?",
    "How does packing_cost in cart/pricing.py work and where is it used?",
    "Explique packing_cost em cart/pricing.py e liste quem chama essa função.",
    "Como funciona packing_cost em cart/pricing.py e quem a chama?",
    "Como funciona packing_cost em cart/pricing.py e onde é usada?",
])
def test_caller_and_calculation_both_survive_the_selection(scope, question):
    for size in (3000, 32000):
        view = Conversation().preview(question, ChatSettings(budget=size), scope)
        assert view.prompt_bytes <= size
        assert view.lines_by_path == ((PATH, (1, 3, 4, 6, 7)),)


@pytest.mark.parametrize("second", [BROADER, CALLS])
def test_a_new_request_in_the_same_file_requires_fresh_confirmation(scope, monkeypatch, second):
    send = Mock(return_value=("OK", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    chat, settings = Conversation(), ChatSettings(budget=32000)
    chat.ask(NARROW, settings, scope, confirm=lambda _: True)
    original = chat.context
    preview = chat.preview(second, settings, scope)
    assert preview.lines_by_path != original.lines_by_path
    assert chat.context is original and chat.approved
    deny = Mock(return_value=False)
    with pytest.raises(Cancelled):
        chat.ask(second, settings, scope, confirm=deny)
    deny.assert_called_once()
    assert deny.call_args.args[0].lines_by_path == preview.lines_by_path
    assert not chat.approved
    send.assert_called_once()


@pytest.mark.parametrize("question", [
    "How does packing_cost in cart/pricing.py read files?",
    "How does packing_cost in cart/pricing.py read a configuration file?",
    "Como funciona packing_cost em cart/pricing.py ao processar arquivos?",
])
def test_mentions_of_input_files_are_not_a_request_to_describe_the_module(scope, question):
    assert Conversation().preview(question, ChatSettings(), scope).lines_by_path == ((PATH, (1, 3, 4)),)


@pytest.mark.parametrize("question", [
    CALLS,
    "How does packing_cost in cart/pricing.py work and who calls it?",
    "Explique packing_cost em cart/pricing.py e liste seus chamadores.",
    "Explique packing_cost em cart/pricing.py e quem a chama.",
    "Explique packing_cost em cart/pricing.py e liste quem invoca esta função.",
])
def test_usage_key_and_source_selection_agree_on_the_named_function(question):
    from anaconda_harness.question_usage import asked_usage, usage_key

    assert asked_usage(question) == ("packing_cost", True)
    assert usage_key(question) == ("packing_cost", True, False)


@pytest.mark.parametrize("question", [
    "Who calls it?",
    "Explain packing_cost and base_rate in cart/pricing.py and list its callers.",
    "Explain packing_cost in cart/pricing.py and what it calls.",
    "Quem a chama?",
    "Explique packing_cost em cart/pricing.py e o que ela chama.",
    "Explique packing_cost e base_rate em cart/pricing.py e liste seus chamadores.",
])
def test_never_infer_an_ambiguous_or_reversed_caller(question):
    from anaconda_harness.question_usage import asked_usage

    assert asked_usage(question) is None


@pytest.mark.parametrize("tail", [
    ", not its callers.", " without discussing its callers.", " and ignore its callers.",
    " sem listar seus chamadores.", " e não liste seus chamadores.",
])
def test_unrequested_callers_do_not_widen_the_file_selection(tmp_path, tail):
    from anaconda_harness.question_usage import asked_usage

    question = NARROW[:-1] + tail
    assert asked_usage(question) is None
    repo = tmp_path / "repo"
    fixture_repository(repo, {PATH: SOURCE, "cart/show.py": "from .pricing import packing_cost\npacking_cost(2)\n"}, "Calls")
    scope = GitScope(repo, ".", tmp_path / "data")
    view = Conversation().preview(question, ChatSettings(budget=3000), scope)
    assert view.lines_by_path == ((PATH, (1, 3, 4)),)


def test_caller_and_its_import_are_one_selection_with_local_setup(tmp_path):
    repo = tmp_path / "repo"
    caller = "from .pricing import packing_cost as shipping\n\ndef display(n):\n    return shipping(n)\n"
    fixture_repository(repo, {PATH: SOURCE, "cart/view.py": caller, "elsewhere/ui.py": "packing_cost(4)\n"}, "Calls")
    scope = GitScope(repo, "cart", tmp_path / "data")
    for size in (3000, 32000):
        view = Conversation().preview(CALLS, ChatSettings(budget=size), scope)
        assert view.prompt_bytes <= size
        assert dict(view.lines_by_path) == {PATH: (1, 3, 4, 6, 7), "cart/view.py": (1, 3, 4)}


@pytest.mark.parametrize("question", [
    "Explain packing_cost in cart/pricing.py and list its callers and outline the module.",
    "Explain packing_cost in cart/pricing.py, outline the module and list its callers.",
])
def test_module_and_caller_question_never_hides_the_module(scope, question):
    preview = Conversation().preview(question, ChatSettings(budget=3000), scope)
    rows = dict(preview.lines_by_path)[PATH]
    assert rows is None or {1, 3, 4, 6, 7, 9, 10} <= set(rows)


@pytest.mark.parametrize("part", ["function", "file"])
def test_explanation_spends_only_remaining_bytes_and_keeps_all_reported_calls(tmp_path, part):
    from anaconda_harness import conversation, envelope, usage_context
    from anaconda_harness.chat_prompt import _within_confirmed
    from anaconda_harness.policy import ScopePolicy

    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {PATH: SOURCE}, "Narrow window")
    revision = conversation.Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())
    index = conversation._index(revision)
    expanded = False
    for budget in (180, 200, 245, 246, 270, 300, 400, 520, 650, 900):
        before, _ = usage_context.select(index, revision, budget, "packing_cost", PATH)
        after, _ = usage_context.select(index, revision, budget, "packing_cost", PATH, explain=part)
        assert after.size_bytes == len(after.text.encode()) <= budget
        assert _within_confirmed(before, after)
        if after.lines_by_path != before.lines_by_path:
            expanded = True
            assert after.fallback_context.lines_by_path == before.lines_by_path
            assert set(dict(after.lines_by_path)[PATH]) >= {1, 3, 4, 6, 7}
        blocks = envelope.blocks(after.text, after.paths)
        for path, rows in after.lines_by_path:
            assert tuple(blocks[path].rows) == rows
    assert expanded
