"""A method that calls a calculation can be identified by its enclosing class."""
import pytest

from anaconda_harness import caller_evidence, conversation, envelope, usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


TARGET = "shop/price.py"
CALLER = "shop/label.py"
SOURCE = "PRICE = 6\n\ndef total(n):\n    return n * PRICE\n"
QUERY = "How does total in shop/price.py work and who calls it?"


def project(root, calls, source=SOURCE):
    repo = root / "shop"
    commit = fixture_repository(repo, {TARGET: source, CALLER: calls, "shop/__init__.py": ""}, "Labels")
    return conversation.Revision(repo, repo, commit, ".", root / "profile", ScopePolicy())


@pytest.mark.parametrize("cls", ["class Shipping:", "class Shipping():", "class Shipping(Base):"])
@pytest.mark.parametrize("name", ["total", "total as charge"])
@pytest.mark.parametrize("question", [QUERY, "Como funciona total em shop/price.py e quem a chama?"])
def test_confirmed_call_identifies_its_class_and_omits_unrelated_members(tmp_path, cls, name, question):
    calls = (f"from .price import {name}\n\n{cls}\n    def unrelated(self):\n        return 900\n\n"
             f"    @staticmethod\n    def label(n):\n        return {name.split()[-1]}(n)\n")
    rev = project(tmp_path, calls)
    for limit in (3000, 32000):
        view = Conversation().preview(question, ChatSettings(budget=limit), GitScope(rev.root, ".", tmp_path / "profile"))
        assert view.prompt_bytes <= limit
        assert dict(view.lines_by_path) == {TARGET: (1, 3, 4), CALLER: (1, 3, 7, 8, 9)}


def test_same_method_name_in_two_classes_keeps_only_the_correct_owner(tmp_path):
    calls = ("from .price import total as charge\nclass First:\n    def name(self, n):\n        return n\n"
             "class Second:\n    async def name(self, n):\n        return charge(n)\n")
    rev = project(tmp_path, calls)
    view, _ = usage_context.select(conversation._index(rev), rev, 3000, "total", TARGET, explain="function")
    assert dict(view.lines_by_path)[CALLER] == (1, 5, 6, 7)
    assert "First" not in view.text and "Second" in view.text


def test_owner_is_an_optional_final_step_and_never_a_substitute_for_a_caller(tmp_path):
    calls = ("from .price import total\nclass Invoice:\n    def first(self,n):\n        return total(n)\n"
             "    def second(self,n):\n        return total(n+1)\n")
    # A large prerequisite keeps the one-third allocation for the definition
    # stable at the one-byte boundary. Exercise the shorter variant below.
    source = SOURCE.replace("PRICE = 6", "PRICE = sum([" + ", ".join(str(n) for n in range(100)) + "])")
    rev = project(tmp_path, calls, source)
    index = conversation._index(rev)

    def choose(budget):
        src, _ = usage_context.select(index, rev, budget, "total", TARGET, explain="function")
        assert src.size_bytes <= budget
        assert dict(src.lines_by_path) == {k: tuple(b.rows) for k, b in envelope.blocks(src.text, src.paths).items()}
        return src

    complete = choose(3000)
    assert complete.text.count("class Invoice:") == 1
    assert dict(complete.lines_by_path) == {TARGET: (1, 3, 4), CALLER: (1, 2, 3, 4, 5, 6)}
    assert choose(complete.size_bytes).text == complete.text
    tight = choose(complete.size_bytes - 1)
    assert dict(tight.lines_by_path) == {TARGET: (1, 3, 4), CALLER: (1, 3, 4, 5, 6)}
    assert complete.fallback_context.text == tight.text
    assert _within_confirmed(tight, complete)
    assert 2 not in dict(tight.lines_by_path)[CALLER]


def test_no_existing_evidence_lost_when_small_budgets_change_source_order(tmp_path, monkeypatch):
    calls = ("from .price import total\nclass Invoice:\n    def first(self,n):\n        return total(n)\n"
             "    def second(self,n):\n        return total(n+1)\n")
    rev = project(tmp_path, calls)
    index = conversation._index(rev)

    def select(size):
        src, _ = usage_context.select(index, rev, size, "total", TARGET, explain="function")
        assert src.size_bytes <= size
        return dict(src.lines_by_path)

    for size in (1, 150, 160, 200, 225, 280, 330, 370, 375, 387, 388, 460, 520):
        with monkeypatch.context() as previous:
            previous.setattr(caller_evidence, "_owner_header", lambda *args: None)
            old = select(size)
        new = select(size)
        assert old.keys() == new.keys()
        for path, numbers in old.items():
            extra = {2} if path == CALLER else set()
            assert set(numbers) <= set(new[path]) <= set(numbers) | extra


@pytest.mark.parametrize("header", ["class C(\n    Base,\n):", "class C(factory()):", "class C:  # note"])
def test_incomplete_dynamic_or_annotated_header_is_not_extra_evidence(tmp_path, header):
    calls = f"from .price import total\n{header}\n    def due(self,n):\n        return total(n)\n"
    rev = project(tmp_path, calls)
    selected, _ = usage_context.select(conversation._index(rev), rev, 3000, "total", TARGET, explain="function")
    assert 2 not in dict(selected.lines_by_path)[CALLER]
    assert "return total(n)" in selected.text


def test_simple_usage_search_stays_compact_without_the_extra_line(tmp_path):
    rev = project(tmp_path, "from .price import total\nclass Cart:\n    def count(self, n):\n        return total(n)\n")
    selected, _ = usage_context.select(conversation._index(rev), rev, 3000, "total", TARGET)
    assert dict(selected.lines_by_path) == {TARGET: (3, 4), CALLER: (3, 4)}
