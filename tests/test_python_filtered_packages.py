"""Filtering by the words in a question must not silently remove competing Python modules."""
import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.retrieval import search_index
from anaconda_harness.snapshot import inventory


PRICE = "store/price.py"
REPORT = "store/analytics/reports.py"
QUESTION = "Explain total() in store/price.py for `report`"


@pytest.mark.parametrize("size", [0, 140])
@pytest.mark.parametrize("statement, extra, matches", [
    ("from store import price", {"src/store/price.py": "def discount(): return 11\n"}, False),
    ("from .. import price", {"src/store/price.py": "def discount(): return 11\n"}, True),
    ("from .. import price", {"store/__init__.py": "from .discount import engine as price\n"}, False),
    ("from .. import price", {"store/__init__.py": "from . import price\n"}, True),
    ("from store import price", {"store/__init__.py": "VERSION = 2\n"}, True),
])
def test_a_filtered_caller_keeps_the_same_evidence_as_a_small_project(tmp_path, size, statement, extra, matches):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        PRICE: "def total(units): return units * 7\n",
        REPORT: f"{statement}\n\ndef report(units):\n    return price.total(units)\n",
        "store/discount.py": "engine = object()\n",
        **extra, **{f"notes/n{i}.py": f"VALUE = {i}\n" for i in range(size)},
    }, "Two packages")
    scope = GitScope(repo, ".", tmp_path / "profile")
    index = inventory(repo, ".")
    result = search_index(index, f"callers:total@{PRICE}")
    assert [(row["path"], row["start_line"]) for row in result["results"]] == ([(REPORT, 4)] if matches else [])
    chat = Conversation()
    named = chat.preview(QUESTION, ChatSettings(), scope)
    callers = chat.preview("Quem chama total() em store/price.py?", ChatSettings(), scope)
    assert list(dict(named.lines_by_path)) == ([PRICE, REPORT] if matches else [PRICE])
    assert list(dict(callers.lines_by_path)) == [PRICE, REPORT]
    assert callers.notes == (() if matches else (f"usos achados só pelo nome, sem prova do destino: {REPORT}:4",))
