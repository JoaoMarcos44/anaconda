"""A one-time header sees the incoming import. A later iteration can see a body write."""

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.retrieval import search_index
from anaconda_harness.snapshot import inventory


def _check_header(tmp_path, body, expected):
    source = ("async def checkout(manager, rows, replace):\n    import price as unit\n    "
              + body.replace("\n", "\n    ") + "\n    return unit.total()\n")
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "price.py": "def total(): return 3\n", "alternate.py": "def total(): return 7\n", "cart.py": source,
    }, "Check Python header order [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        calls = [edge for row in search_index(index, query)["results"] for edge in row["relations"]]
        assert [(c["source_line"], c["target_path"]) for c in calls] == expected
    view = Conversation().preview("Explain total() in price.py for `checkout`", ChatSettings(),
                                  GitScope(repo, ".", tmp_path / "profile"))
    selected = dict(view.lines_by_path)
    if expected:
        assert {1, 2, 3} <= set(selected["cart.py"])
    else:
        assert "cart.py" not in selected


@pytest.mark.parametrize("body", [
    "if unit.total(): del unit.total",
    "match unit.total():\n    case 3: unit.total = replace",
    "for value in (unit.total(),): unit.total = replace",
    "async for value in rows(unit.total()): unit.total = replace",
    "with manager(unit.total()): unit.total = replace",
    "async with manager(unit.total()): unit.total = replace",
    "if unit.total(): import alternate as unit",
    "for value in zip((unit.total(),), (x for x in rows)): unit.total = replace",
    "for value in (x for x in (unit.total(),)): unit.total = replace",
    "for value in zip((x for x in rows), (unit.total(),)): unit.total = replace",
    "if (x for x in rows) and unit.total(): unit.total = replace",
])
def test_header_keeps_the_original_definition_only_before_the_write(tmp_path, body):
    _check_header(tmp_path, body, [(3, "price.py")])


@pytest.mark.parametrize("body", [
    "while unit.total(): unit.total = replace",
    "if manager(1 for unit.total in rows) and unit.total(): unit.total = replace",
    "for value in ([unit.total() for x in rows] for y in rows): unit.total = replace",
    "for value in (unit.total() for row in rows): unit.total = replace",
    "for row in rows:\n    if unit.total(): unit.total = replace",
    "with manager() as unit.total, manager(unit.total()): unit.total = replace",
    "unit.total = replace\nif unit.total(): unit.total = replace",
])
def test_repeated_or_earlier_writes_are_still_ambiguous(tmp_path, body):
    _check_header(tmp_path, body, [])
