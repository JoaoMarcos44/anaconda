"""A request for both a calculation and its uses can show how the caller got the name."""
import pytest

from anaconda_harness import conversation, envelope, usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


TARGET = "bakery/scale.py"
CALLER = "bakery/order.py"
CALC = "FACTOR = 2\ndef flour_weight(cups):\n    return cups * FACTOR\n"
USE = "def prepare(n):\n    return flour_weight(n)\n"
QUERY = "How does flour_weight in bakery/scale.py work and who calls it?"


def project(tmp_path, source, *, calculation=CALC):
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "bakery-repo"
    commit = fixture_repository(repo, {TARGET: calculation, CALLER: source, "bakery/__init__.py": ""}, "Loaves")
    return conversation.Revision(repo, repo, commit, ".", tmp_path / "data", ScopePolicy())


@pytest.mark.parametrize("declaration", [
    "from .scale import flour_weight",
    "from bakery.scale import flour_weight",
    "from .scale import (\n    flour_weight,\n)",
])
def test_calculation_caller_and_direct_binding_are_visible_together(tmp_path, declaration):
    source = declaration + "\n\n" + USE
    rev = project(tmp_path, source)
    scope = GitScope(rev.root, ".", tmp_path / "data")
    for size in (3000, 32000):
        view = Conversation().preview(QUERY, ChatSettings(budget=size), scope)
        assert view.prompt_bytes <= size
        assert dict(view.lines_by_path) == {
            TARGET: (1, 2, 3),
            CALLER: tuple(i for i, s in enumerate(source.splitlines(), 1) if s),
        }


@pytest.mark.parametrize("source", [
    "from .different import flour_weight\n\n" + USE,
    "from .scale import flour_weight\n\ndef prepare(flour_weight):\n    return flour_weight(3)\n",
    "from .scale import flour_weight, another_binding\n\n" + USE,
    "from .scale import flour_weight; another_binding = 1\n\n" + USE,
])
def test_no_extra_row_for_an_unproven_or_shared_import(tmp_path, source):
    rev = project(tmp_path, source)
    scope = GitScope(rev.root, ".", tmp_path / "data")
    result = Conversation().preview(QUERY, ChatSettings(budget=3000), scope)
    assert 1 not in dict(result.lines_by_path).get(CALLER, ())


def test_direct_binding_is_last_to_enter_and_first_to_leave(tmp_path):
    factor = "FACTOR = sum([" + ", ".join(str(n) for n in range(100)) + "])"
    rev = project(tmp_path, "from .scale import flour_weight\n\n" + USE,
                  calculation=CALC.replace("FACTOR = 2", factor))
    index = conversation._index(rev)

    def choose(limit):
        selected, _ = usage_context.select(index, rev, limit, "flour_weight", TARGET, explain="function")
        assert selected.size_bytes <= limit
        blocks = envelope.blocks(selected.text, selected.paths)
        assert dict(selected.lines_by_path) == {p: tuple(b.rows) for p, b in blocks.items()}
        return selected

    complete = choose(3000)
    assert dict(complete.lines_by_path) == {TARGET: (1, 2, 3), CALLER: (1, 3, 4)}
    assert choose(complete.size_bytes).text == complete.text
    tight = choose(complete.size_bytes - 1)
    assert dict(tight.lines_by_path) == {TARGET: (1, 2, 3), CALLER: (3, 4)}
    assert tight.text == complete.fallback_context.text
    assert _within_confirmed(tight, complete)


def test_pure_uses_stay_compact_and_aliased_imports_remain_required(tmp_path):
    direct = project(tmp_path / "a", "from .scale import flour_weight\n\n" + USE)
    alias = project(tmp_path / "b", "from .scale import flour_weight as grams\n\n" + USE.replace("flour_weight", "grams"))
    for rev, rows in ((direct, (3, 4)), (alias, (1, 3, 4))):
        selected, _ = usage_context.select(conversation._index(rev), rev, 3000, "flour_weight", TARGET)
        assert dict(selected.lines_by_path) == {TARGET: (2, 3), CALLER: rows}


def test_no_direct_import_can_be_sent_without_its_call(tmp_path):
    repo = tmp_path / "bread"
    files = {TARGET: CALC, "bakery/__init__.py": ""}
    callers = [f"bakery/order_{index}.py" for index in range(5)]
    files.update({p: "from .scale import flour_weight\n\n" + USE.replace("prepare", "measure_" + str(i))
                  for i, p in enumerate(callers)})
    revision = fixture_repository(repo, files, "Batch")
    rev = conversation.Revision(repo, repo, revision, ".", tmp_path / "data", ScopePolicy())
    index = conversation._index(rev)
    widths = set()
    for limit in range(300, 1501, 45):
        selected, _ = usage_context.select(index, rev, limit, "flour_weight", TARGET, explain="function")
        assert selected.size_bytes <= limit
        rows = dict(selected.lines_by_path)
        for path in callers:
            if path in rows:
                assert set(rows[path]) in ({3, 4}, {1, 3, 4})
        widths.add(sum(1 in rows.get(p, ()) for p in callers))
    assert {0, len(callers)} <= widths
