"""Whole Python caller names compete with lexical fragments and shared destinations."""
import pytest

from anaconda_harness import retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


def project(tmp_path, distractors, *, shadow=False, notes=""):
    repo = tmp_path / "repo"
    param = "fee" if shadow else ""
    files = {
        "orders/notes.py": "".join(f"# {text}\n" for text in notes.splitlines()),
        "orders/earlier.py": "from .values import total as cost\n" + distractors,
        "orders/last.py": f"from .api import price as fee\ndef close_order({param}):\n    return fee()\n",
        "orders/api.py": "from .values import total as price\n",
        "orders/values.py": "def total(): return 9\n",
    }
    commit = fixture_repository(repo, files, "Bounded ranked search [skip ci]")
    return repo, commit


def search(repo, commit, query):
    found = retrieval.search_index(snapshot.inventory(repo, "."), query)
    assert found["commit"] == commit
    results, counts = found["results"], found["coverage"]
    shown = sum(len(v["relations"]) for v in results)
    assert shown + counts["omitted_relations"] == counts["relations"]
    assert len(results) + counts["omitted_results"] == counts["candidate_results"]
    assert len(results) <= retrieval.MAX_RESULTS
    assert all(len(v["relations"]) <= retrieval.MAX_RELATIONS_PER_RESULT for v in results)
    return found


@pytest.mark.parametrize("query", ["close_order", "CLOSE_ORDER", "close_order()"])
def test_direct_destinations_follow_the_whole_caller_before_partial_matches(tmp_path, capsys, query):
    notes = "close_order()\n" + "".join(f"- close_order_draft_{i}\n" for i in range(24))
    repo, commit = project(tmp_path, "", notes=notes)
    found = search(repo, commit, query)
    exact, again, target, *rest = found["results"]
    assert exact["exact_match"] and again["exact_match"]
    assert not target["exact_match"] and not any(v["exact_match"] for v in rest)
    assert target["path"] == "orders/values.py" and target["called_by_match"]
    assert all("called_by_match" not in v for v in (exact, again, *rest))
    assert target["relations"][0]["source_path"] == "orders/last.py"
    assert found["coverage"]["omitted_relations"] == 0
    Session(repo=repo, scope=".", data_dir=tmp_path / "profile").execute(f"/search {query}")
    text = capsys.readouterr().out
    assert text.index("orders/notes.py:1 ") < text.index("orders/values.py:1 ") < text.index("orders/notes.py:2 ")


def test_expose_the_requested_origin_before_other_callers_of_the_same_target(tmp_path, capsys):
    callers = "".join(f"def close_order_{i}(): return cost()\n" for i in range(28))
    repo, commit = project(tmp_path, callers)
    report = search(repo, commit, "close_order")
    target, = [v for v in report["results"] if v["path"] == "orders/values.py"]
    origin, *neighbors = target["relations"]
    assert origin["source_path"] == "orders/last.py" and origin["source_line"] == 3
    assert [r["source_line"] for r in neighbors] == list(range(2, 17))
    assert report["coverage"]["relations"] == 29 and report["coverage"]["omitted_relations"] == 13
    Session(repo=repo, scope=".", data_dir=tmp_path / "profile").execute("/search close_order")
    rendered = capsys.readouterr().out
    assert "orders/last.py:3 -> orders/values.py:1" in rendered
    assert rendered.count("  chamada ") == 2 and "Omitidas: 27" in rendered


def test_examine_an_explicit_name_before_spending_the_relation_limit(tmp_path, monkeypatch):
    repo, commit = project(tmp_path, "def close_order_preview(): return cost()\n")
    monkeypatch.setattr(retrieval, "MAX_RELATIONS", 1)
    found = search(repo, commit, "close_order")
    origin, = [r for v in found["results"] for r in v["relations"]]
    assert origin["source_path"] == "orders/last.py"
    assert found["coverage"]["relations_limit_reached"] and found["coverage"]["unexamined_functions"] == 1


def test_shadowing_cannot_promote_a_relation_from_a_partial_match(tmp_path):
    noise = "".join(f"def close_order_{n}(): return cost()\n" for n in range(28))
    repo, commit = project(tmp_path, noise, shadow=True)
    found = search(repo, commit, "close_order")
    assert found["results"][0]["path"] == "orders/last.py"
    assert all(not v["relations"] for v in found["results"])
    assert found["coverage"]["relations"] == found["coverage"]["omitted_relations"] == 28
    assert found["coverage"]["unresolved_calls"] == 1


def test_whole_word_hits_still_occupy_the_page_before_any_destinations(tmp_path):
    repo, commit = project(tmp_path, "", notes="close_order\n" * 24)
    found = search(repo, commit, "close_order")
    assert len(found["results"]) == 20 and all(v["exact_match"] for v in found["results"])
    assert found["coverage"]["omitted_relations"] == 1
