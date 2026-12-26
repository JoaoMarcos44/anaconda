"""Offline relation accounting and bounded terminal call provenance."""

from pathlib import Path
import runpy

import pytest

from anaconda_harness import providers
from anaconda_harness import cli, conversation, i18n, retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected provider call")
    monkeypatch.setattr(providers.codex, "review", unexpected)
    monkeypatch.setattr(conversation.Prompt, "submit", unexpected)


@pytest.mark.parametrize("language", ["pt", "en"])
def test_display_benchmark_counts_visible_calls_in_the_console_language(tmp_path, monkeypatch, language):
    probe = Path(__file__).resolve().parents[1] / "benchmarks/r4_search_display.py"
    monkeypatch.chdir(tmp_path)
    with i18n.using(language):
        measured = runpy.run_path(str(probe))["run"]()
    assert measured["provider_calls"] == 0
    rows = measured["cases"]
    assert [row["shown_origins"] for row in rows] == [1, 2, 0]
    assert all(row["unresolved_visible"] for row in rows)
    assert [row["reported_omitted_relations"] for row in rows] == [0, 0, 24]
    assert not any(row["outside_scope_visible"] for row in rows)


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


@pytest.mark.parametrize("count, shown, lines", [(1, 1, 5), (4, 2, 9), (24, 0, 24)])  # the last one says where the rest is
def test_public_search_shows_bounded_call_origins_and_honest_totals(tmp_path, capsys, count, shown, lines):
    repo = project(tmp_path, count)
    session = Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    session.execute("/buscar needle")
    output = capsys.readouterr().out
    assert f"Confirmed relations: {count}" in output
    assert f"Shown: {shown}" in output
    assert f"Omitted: {count - shown}" in output
    assert f"Unresolved calls: {count}" in output
    assert output.count("  call ") == shown
    for number in range(shown):
        assert f"  call src/charge.py:{4 + 3 * number} -> src/wallet.py:1" in output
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
    assert output.count("  call ") == 4
    assert "Confirmed relations: 6" in output
    assert "Shown: 4" in output and "Omitted: 2" in output
    assert "Unresolved calls: 0" in output


def test_empty_search_still_reports_zero_call_coverage(tmp_path, capsys):
    repo = project(tmp_path, 1)
    Session(repo=repo, scope="src", data_dir=tmp_path / "profile").execute("/buscar missingterm")
    output = capsys.readouterr().out
    assert "Confirmed relations: 0" in output
    assert "Shown: 0" in output and "Omitted: 0" in output
    assert "Unresolved calls: 0" in output
    assert output.count("  call ") == 0


@pytest.mark.parametrize("query", ["saldo", "SALDO", "saldo()"])
def test_search_keeps_whole_name_ahead_of_fragments_at_cutoff(tmp_path, capsys, query):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/saldo.py": "".join(f"saldo_mensal_{n} = {n}\n" for n in range(24)),
        "src/z final.py": "# resumo\nsaldo = 1\n",
    }, "whole names")
    found = retrieval.search_index(snapshot.inventory(repo, "src"), query)
    assert found["coverage"]["candidate_results"] == 25
    assert found["coverage"]["omitted_results"] == 5
    first, *others = found["results"]
    assert (first["path"], first["start_line"]) == ("src/z final.py", 2)
    assert first["exact_match"] and not any(row["exact_match"] for row in others)
    assert [row["start_line"] for row in others] == list(range(1, 20))
    Session(repo=repo, scope="src", data_dir=tmp_path / "profile").execute(f"/buscar {query}")
    text = capsys.readouterr().out
    assert text.index("src/z final.py:2") < text.index("src/saldo.py:1")


@pytest.mark.parametrize("query", ["total", "totalAnual", "total_anual"])
def test_whole_name_respects_identifier_boundaries(tmp_path, query):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/a.py": "_total = 1\ntotal_ = 2\ntotalAnual = 3\ntotal_anual = 4\ntotal = 5\n",
    }, "names")
    rows = retrieval.search_index(snapshot.inventory(repo, "src"), query)["results"]
    assert [r["start_line"] for r in rows if r["exact_match"]] == [
        {"total": 5, "totalAnual": 3, "total_anual": 4}[query]
    ]


def test_search_snippet_shows_whole_match_and_original_column(tmp_path, capsys, rich_tty):
    repo = tmp_path / "repo"
    line = "# preco_anual " + "texto " * 60 + "preco " + "fim " * 80
    fixture_repository(repo, {"src/nota.py": line + "\n"}, "long line")
    found = retrieval.search_index(snapshot.inventory(repo, "src"), "preco")
    row, = found["results"]
    assert row["snippet_truncated"] and " preco " in row["snippet"]
    offset = row["snippet_start_column"] - 1
    assert offset > 0 and row["snippet"] == line[offset:offset + retrieval.MAX_SNIPPET_CHARS]
    session = Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    session.execute("/buscar preco")
    text = capsys.readouterr().out
    assert "preco" in text and "/read PATH:LINE" in text
    assert f"col. {offset + 1}" in text


def test_search_cli_long_line_has_read_hint_and_retains_fragment(tmp_path, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"nota.py": "# " + "comentario " * 50 + "preco_mensal\n"}, "long line")
    assert cli.main(["buscar", "mensal", "--repo", str(repo), "--ledger-dir", str(tmp_path / "profile")]) == 0
    text = capsys.readouterr().out
    assert "preco_mensal" in text and "anaconda read PATH:LINE" in text


@pytest.mark.parametrize("separator", ["_", ""])
def test_long_compound_keeps_the_matching_component(tmp_path, separator):
    repo = tmp_path / "repo"
    line = "# " + "x" * 350 + separator + "Mensal"
    fixture_repository(repo, {"nota.py": line + "\n"}, "long compound")
    hit, = retrieval.search_index(snapshot.inventory(repo, "."), "mensal")["results"]
    assert not hit["exact_match"]
    assert hit["snippet"].endswith("Mensal")


def test_multiword_query_and_path_only_keep_their_ranking_and_offsets(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "a.py": "saldo_anual = 1\n",
        "b.py": "saldo = 2\n",
        "saldo.py": "# " + "x" * 300 + "\n",
    }, "controls")
    result = retrieval.search_index(snapshot.inventory(repo, "."), "saldo anual")
    rows = result["results"]
    assert [r["path"] for r in rows] == ["a.py", "b.py", "saldo.py"]
    assert not any(r["exact_match"] for r in rows)
    assert all(r["snippet_start_column"] == 1 for r in rows)
