"""An authorized Python path above the capture limit still competes with a small module."""
import pytest

from anaconda_harness import snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.reader import LookupCache
from anaconda_harness.retrieval import search_index


@pytest.mark.parametrize("statement, large, matched", [
    ("from store.price import total", "src/store/price.py", False),
    ("from ..price import total", "src/store/price.py", True),
    ("from store.price import total", "store.py", False),
    ("from ..price import total", "store/price/__init__.py", False),
])
def test_only_the_relative_package_can_exclude_a_competing_source_root(tmp_path, statement, large, matched):
    repo = tmp_path / "repo"
    report, pricing = "store/analytics/report.py", "store/price.py"
    fixture_repository(repo, {
        pricing: "def total(units): return units * 19\n",
        report: f"{statement}\n\ndef publish(units):\n    return total(units)\n",
        large: "VALUE = 1\n#" + "a" * snapshot.MAX_FILE_BYTES + "\n",
    }, "Large price module")
    index = snapshot.inventory(repo, ".")
    assert large in index.size_limits and large not in index.entries
    cache = LookupCache()
    narrow = snapshot.inventory(repo, ".", permits=lambda path: path != large)
    control = search_index(narrow, "calls:publish", cache=cache)
    assert [row["path"] for row in control["results"]] == [pricing]
    for query in ("calls:publish", "publish", f"callers:total@{pricing}"):
        found = search_index(index, query, cache=cache)
        targets = [edge["target_path"] for row in found["results"] for edge in row["relations"]]
        assert targets == ([pricing] if matched else [])
        assert all(row["path"] != large for row in found["results"])
    assert search_index(narrow, "calls:publish", cache=cache) == control
    view = Conversation().preview(f"Explain publish() in {report}", ChatSettings(), GitScope(repo, ".", tmp_path / "p"))
    assert list(dict(view.lines_by_path)) == ([report, pricing] if matched else [report])


def test_module_path_alone_never_supplies_an_unread_definition(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "store/report.py": "from . import price\n\ndef publish(units): return price.total(units)\n",
        "store/price.py": "VALUE = 1\n#" + "a" * snapshot.MAX_FILE_BYTES + "\n",
    }, "Large sibling")
    index = snapshot.inventory(repo, ".")
    for query in ("calls:publish", "publish"):
        report = search_index(index, query)
        assert report["coverage"]["relations"] == 0 and report["coverage"]["unresolved_calls"] == 1
