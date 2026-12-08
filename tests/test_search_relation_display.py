"""Offline relation accounting and bounded terminal call provenance."""
from pathlib import Path

import pytest

from anaconda_harness import cli, conversation, retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected provider call")
    monkeypatch.setattr(cli, "review", unexpected)
    monkeypatch.setattr(conversation.Prompt, "submit", unexpected)


def project(tmp_path, count):
    source = "from .wallet import settle as finish\n\n"
    source += "".join(
        f"def route_needle_{number:02}():\n    finish()\n    unknown()\n"
        for number in range(count)
    )
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/charge.py": source,
        "src/wallet.py": "def settle():\n    return 1\nraise RuntimeError('source must stay static')\n",
        "private/needle.py": "raise RuntimeError('outside scope')\n",
    }, "bounded search")
    return repo


@pytest.mark.parametrize("count, max_results, per_result, returned, omitted", [
    (1, 20, 16, 1, 0),
    (4, 20, 16, 4, 0),
    (24, 20, 16, 0, 24),
    (24, 40, 16, 16, 8),
    (24, 40, 3, 3, 21),
    (4, 3, 16, 0, 4),
    (4, 5, 2, 2, 2),
])
def test_relation_accounting_includes_both_result_and_per_result_cuts(
    tmp_path, monkeypatch, count, max_results, per_result, returned, omitted,
):
    repo = project(tmp_path, count)
    monkeypatch.setattr(retrieval, "MAX_RESULTS", max_results)
    monkeypatch.setattr(retrieval, "MAX_RELATIONS_PER_RESULT", per_result)
    result = retrieval.search_index(snapshot.inventory(repo, "src"), "needle")
    coverage = result["coverage"]
    relations = [relation for hit in result["results"] for relation in hit["relations"]]
    assert coverage["relations"] == count
    assert coverage["unresolved_calls"] == count
    assert coverage["examined_calls"] == count * 2
    assert len(relations) == returned
    assert coverage["omitted_relations"] == omitted
    assert returned + coverage["omitted_relations"] == coverage["relations"]
    expected_order = [("src/charge.py", 3 + 3 * number) for number in range(count)]
    expected_order.append(("src/wallet.py", 1))
    assert [(hit["path"], hit["start_line"]) for hit in result["results"]] == expected_order[:max_results]
    assert all(len(hit["relations"]) <= per_result for hit in result["results"])
    assert all(relation["source_path"] == "src/charge.py" and relation["target_path"] == "src/wallet.py"
               for relation in relations)
    assert [relation["source_line"] for relation in relations] == [4 + 3 * number for number in range(returned)]


@pytest.mark.parametrize("count, shown, lines", [(1, 1, 5), (4, 2, 9), (24, 0, 22)])
def test_public_search_shows_bounded_call_origins_and_honest_totals(tmp_path, capsys, count, shown, lines):
    repo = project(tmp_path, count)
    session = Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    session.execute("/buscar needle")
    output = capsys.readouterr().out
    assert f"Rela\u00e7\u00f5es confirmadas: {count}" in output
    assert f"Exibidas: {shown}" in output
    assert f"Omitidas: {count - shown}" in output
    assert f"Chamadas sem resolu\u00e7\u00e3o: {count}" in output
    assert output.count("  chamada ") == shown
    for number in range(shown):
        assert f"  chamada src/charge.py:{4 + 3 * number} -> src/wallet.py:1" in output
    assert len(output.splitlines()) == lines
    assert "private/" not in output and "outside scope" not in output


def test_search_display_limits_each_destination_and_counts_hidden_origins(tmp_path, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/main.py": "from .wallet import settle, refund\n"
                       "def route_needle():\n"
                       "    settle()\n    refund()\n    settle()\n    refund()\n    settle()\n    refund()\n",
        "src/wallet.py": "def settle():\n    pass\ndef refund():\n    pass\n",
    }, "two destinations")
    Session(repo=repo, scope="src", data_dir=tmp_path / "profile").execute("/buscar needle")
    output = capsys.readouterr().out
    assert output.count("  chamada ") == 4
    assert "Rela\u00e7\u00f5es confirmadas: 6" in output
    assert "Exibidas: 4" in output and "Omitidas: 2" in output
    assert "Chamadas sem resolu\u00e7\u00e3o: 0" in output


def test_empty_search_still_reports_zero_call_coverage(tmp_path, capsys):
    repo = project(tmp_path, 1)
    Session(repo=repo, scope="src", data_dir=tmp_path / "profile").execute("/buscar missingterm")
    output = capsys.readouterr().out
    assert "Rela\u00e7\u00f5es confirmadas: 0" in output
    assert "Exibidas: 0" in output and "Omitidas: 0" in output
    assert "Chamadas sem resolu\u00e7\u00e3o: 0" in output
    assert output.count("  chamada ") == 0
