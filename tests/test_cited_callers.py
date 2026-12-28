"""A plain function, a call and inline code can describe exactly the same combined question."""
import pytest

from anaconda_harness import question_usage
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


PATH = "items/totals.py"
USE = "items/bill.py"
CODE = "ITEMS = 4\n\ndef units(n):\n    return n * ITEMS\n\ndef unused(n):\n    return n + 7\n"
USER = "from .totals import units\n\ndef expected(n):\n    return units(n)\n"


def scope(tmp_path, source=CODE):
    repo = tmp_path / "repo"
    fixture_repository(repo, {PATH: source, USE: USER, "items/__init__.py": ""}, "Cart")
    return GitScope(repo, ".", tmp_path / "profile")


@pytest.mark.parametrize("subject", ["units", "units()", "`units`", "`units()`"])
@pytest.mark.parametrize("query", [
    "How does {} in items/totals.py work and who calls it?",
    "Explain {} in items/totals.py and list its callers.",
    "What does {} in items/totals.py do and who uses it?",
    "Como funciona {} em items/totals.py e quem a chama?",
    "Explique {} em items/totals.py e mostre seus chamadores.",
    "O que faz {} em items/totals.py e quem a usa?",
])
def test_explanation_and_caller_question_share_the_same_subject(tmp_path, subject, query):
    text = query.format(subject)
    expected = ("units", subject != "units")
    assert question_usage.asked_usage(text) == expected
    assert question_usage.usage_key(text) == (*expected, False)
    git = scope(tmp_path)
    for size in (3000, 32000):
        view = Conversation().preview(text, ChatSettings(budget=size), git)
        assert view.prompt_bytes <= size
        assert dict(view.lines_by_path) == {PATH: (1, 3, 4), USE: (1, 3, 4)}


@pytest.mark.parametrize("query", [
    "Explain units and unused in items/totals.py and show its callers.",
    "Explique units e unused em items/totals.py e liste seus chamadores.",
    "Explain units in items/totals.py without listing its callers.",
    "Explique units em items/totals.py e n\u00e3o liste seus chamadores.",
    "Explain units in items/totals.py and what it calls.",
    "Explique units em items/totals.py e o que ela chama.",
    "Explain units in items/totals.py.",
    "Explain this in items/totals.py and list its callers.",
    "Who calls it?",
    "Explain units and list its callers.",
    "Explain units in items/totals.py and list its callers. Then change the price.",
])
def test_a_loose_word_needs_a_single_citation_and_an_explicit_request(query):
    assert question_usage.asked_usage(query) is None


@pytest.mark.parametrize("source", [
    "def other(n):\n    return n + 7\n",
    "def compute(units):\n    return units(1)\n",
    "units = 10\n",
    "class A:\n    def units(self): return 1\nclass B:\n    def units(self): return 2\n",
])
def test_no_other_file_for_an_undeclared_or_ambiguous_subject(tmp_path, source):
    git = scope(tmp_path, source)
    preview = Conversation().preview("Explain units in items/totals.py and list its callers.", ChatSettings(), git)
    assert USE not in dict(preview.lines_by_path)
