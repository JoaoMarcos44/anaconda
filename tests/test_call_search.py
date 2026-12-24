"""Optional static Python call views preserve the normal search ordering and bounds."""
import json
from unittest.mock import patch

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli, console_ui, conversation, retrieval, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Call searches must stay local")

    monkeypatch.setattr(repository_actions.codex, "review", reject)
    monkeypatch.setattr(conversation.Prompt, "submit", reject)


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/price.py": "def total(): return 17\ndef delay(): return 2\n",
        "src/store.py": (
            "from .price import total as add, delay\n"
            "def checkout():\n"
            "    return add() + delay()\n"
            "def checkout_extra(add): return add()\n"
            "def other(): return delay()\n"
            "def text_only(): return 'total() checkout()'\n"
            "def nested():\n"
            "    def inner(): return add()\n"
            "    return inner\n"
            "async def issue():\n"
            "    from . import price as p\n"
            "    return p.total()\n"
        ),
        "src/extra.py": "def Total(): return 9\ndef another(): return Total()\n",
        "outside.py": "from src.price import total\ndef another(): return total()\n",
    }, "Local calls")
    return snapshot.inventory(repo, "src")


def _hits(report):
    return [(row["path"], row["start_line"]) for row in report["results"]]


@pytest.mark.parametrize("query", ["callers:total", "callers: total()", " CALLERS:total "])
def test_incoming_shows_the_actual_sites_even_when_the_name_is_renamed(project, query):
    report = retrieval.search_index(project, query)
    assert report["direction"] == "callers"
    assert _hits(report) == [("src/store.py", 3), ("src/store.py", 8), ("src/store.py", 12)]
    assert [r["snippet"].strip() for r in report["results"]] == [
        "return add() + delay()", "def inner(): return add()", "return p.total()"]
    assert report["coverage"]["matched_functions"] == 1
    assert report["coverage"]["unrelated_calls"] == 3
    assert report["coverage"]["relations"] == 3 and report["coverage"]["unresolved_calls"] == 1
    for hit in report["results"]:
        assert hit["oid"] == project.entries["src/store.py"].oid
        assert hit["signals"] == {"lexical": 0, "structural": 1}
        assert hit["relations"] == [{"kind": "calls", "source_path": "src/store.py", "source_line": hit["start_line"],
                                     "target_path": "src/price.py", "target_line": 1}]


def test_outgoing_matches_python_names_and_never_uses_comments_or_strings(project):
    report = retrieval.search_index(project, "calls:checkout")
    assert report["direction"] == "calls"
    assert _hits(report) == [("src/price.py", 1), ("src/price.py", 2)]
    assert report["coverage"]["seeded_functions"] == report["coverage"]["matched_functions"] == 1
    assert report["coverage"]["relations"] == report["coverage"]["examined_calls"] == 2
    assert report["coverage"]["unresolved_calls"] == 0
    assert all(r["relations"][0]["source_line"] == 3 for r in report["results"])
    for name in ("text_only", "nested", "CHECKOUT", "close"):
        assert not retrieval.search_index(project, f"calls:{name}")["results"]


def test_prefix_finds_multiple_sites_for_the_same_destination(project):
    report = retrieval.search_index(project, "callers:del*")
    assert _hits(report) == [("src/store.py", 3), ("src/store.py", 5)]
    assert report["coverage"]["relations"] == 2


def test_one_site_links_to_distinct_targets_and_counts_repeated_calls_once(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"numbers.py": (
        "def value_one(): return 1\n"
        "def value_two(): return 2\n"
        "def checkout(): return value_two() + value_one() + value_two()\n"
    )}, "Shared call line")
    report = retrieval.search_index(snapshot.inventory(repo, "."), "callers:value_*")
    assert _hits(report) == [("numbers.py", 3)]
    assert [edge["target_line"] for edge in report["results"][0]["relations"]] == [1, 2]
    assert report["coverage"]["matched_functions"] == report["coverage"]["relations"] == 2
    assert report["coverage"]["examined_calls"] == 3


@pytest.mark.parametrize("query", ["callers:total", "calls:checkout"])
def test_only_visible_and_unambiguous_bindings_are_eligible(tmp_path, query):
    repo = tmp_path / "repo"
    module = "def total(): return 1\ndef checkout(): return total()\n"
    fixture_repository(repo, {
        "good.py": module, "broken.py": module + "if:\n", "denied.py": module,
        "private.py": module + "private_token = 'synthetic-sensitive-value'\n",
        "changed.py": module + "total = checkout\n", "duplicate.py": module * 2,
        "elsewhere.py": "def total(): return 2\ndef checkout(): return total()\n",
    }, "Local bindings")
    index = snapshot.inventory(repo, ".", permits=lambda path: path != "denied.py")
    report = retrieval.search_index(index, query)
    line = 2 if query.startswith("callers:") else 1
    assert _hits(report) == [("elsewhere.py", line), ("good.py", line)]
    assert report["coverage"]["python_syntax_errors"] == report["coverage"]["withheld_files"] == 1
    assert "private.py" not in json.dumps(report) and "denied.py" not in json.dumps(report)
    for hit in report["results"]:
        relation, = hit["relations"]
        assert relation["source_path"] == hit["path"] == relation["target_path"]


def test_missing_name_never_seeds_every_function(project):
    report = retrieval.search_index(project, "callers:missing")
    assert not report["results"]
    assert report["coverage"]["matched_functions"] == 0
    assert report["coverage"]["examined_calls"] == 0


def test_first_line_column_with_bom_and_normalized_identifier(tmp_path):
    repo = tmp_path / "repo"
    line = '\ufeffdef run(): "' + "🌱" * 300 + '"; return K() + "' + "á" * 300 + '"'
    fixture_repository(repo, {"api.py": line + "\ndef K(): return 1\n"}, "Unicode names")
    index = snapshot.inventory(repo, ".")
    report = retrieval.search_index(index, "callers:K")
    assert report == retrieval.search_index(index, "callers:K")
    hit, = report["results"]
    assert hit["snippet_truncated"] and "K()" in hit["snippet"]
    offset = hit["snippet_start_column"] - 1
    assert hit["snippet"] == line[offset:offset + retrieval.MAX_SNIPPET_CHARS]


def test_outgoing_recovers_the_destination_without_changing_default_results(tmp_path):
    repo = tmp_path / "repo"
    source = "from .wallet import settle as finish\n\n"
    source += "".join(f"def route_needle_{i:02}():\n    finish()\n    unknown()\n" for i in range(24))
    fixture_repository(repo, {"src/charge.py": source, "src/wallet.py": "def settle(): return 1\n"}, "Cutoff")
    index = snapshot.inventory(repo, "src")
    ordinary = retrieval.search_index(index, "needle")
    assert "direction" not in ordinary
    assert _hits(ordinary) == [("src/charge.py", 3 + n * 3) for n in range(20)]
    assert ordinary["coverage"]["omitted_relations"] == 24
    outgoing = retrieval.search_index(index, "calls:route_needle_*")
    assert _hits(outgoing) == [("src/wallet.py", 1)]
    assert len(outgoing["results"][0]["relations"]) == 16
    assert outgoing["coverage"]["matched_functions"] == 24
    assert outgoing["coverage"]["omitted_relations"] == 8
    assert outgoing["coverage"]["unresolved_calls"] == 24
    incoming = retrieval.search_index(index, "callers:settle")
    assert _hits(incoming) == [("src/charge.py", 4 + n * 3) for n in range(20)]
    assert incoming["coverage"]["omitted_relations"] == incoming["coverage"]["omitted_results"] == 4


@pytest.mark.parametrize("query", ["calls:", "calls:*", "callers:   ", "calls:.:", "calls:a b", "callers:if",
                                    "callers:name**", "calls:total(1)", "callers:*.py", "calls:123"])
def test_invalid_selector_rejected_before_reading_blobs(project, query):
    with patch.object(snapshot, "read_inventory", side_effect=AssertionError("blob read")):
        with pytest.raises(ValueError, match="name"):
            retrieval.search_index(project, query)


def test_incoming_shows_renamed_call_after_long_utf8_prefix(tmp_path):
    repo = tmp_path / "repo"
    line = '    label = "' + "🌱ç" * 180 + '"; return compute()'
    fixture_repository(repo, {"api.py": "from price import total as compute\ndef close():\n" + line + "\n",
                              "price.py": "def total(): return 1\n"}, "Call column")
    report = retrieval.search_index(snapshot.inventory(repo, "."), "callers:total")
    hit, = report["results"]
    assert hit["snippet_truncated"] and "compute()" in hit["snippet"]
    assert line[hit["snippet_start_column"] - 1:] == hit["snippet"]


def test_reverse_query_obeys_relation_limit_and_accounts_for_unrelated_calls(project, monkeypatch):
    monkeypatch.setattr(retrieval, "MAX_RELATIONS", 1)
    result = retrieval.search_index(project, "callers:total")
    assert _hits(result) == [("src/store.py", 3)]
    assert result["coverage"]["relations"] == 1
    assert result["coverage"]["relations_limit_reached"] and result["coverage"]["unexamined_functions"] > 0


def test_command_help_json_and_console_stay_local(project, tmp_path, capsys):
    args = ["--repo", str(project.repo), "--scope", project.scope, "--ledger-dir", str(tmp_path / "profile")]
    assert cli.main([*args, "--authorized", "--search", "callers:total"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert _hits(report) == [("src/store.py", 3), ("src/store.py", 8), ("src/store.py", 12)]
    assert cli.main(["search", "calls:checkout", *args]) == 0
    out = capsys.readouterr().out
    assert "src/price.py:1" in out and "call src/store.py:3" in out
    session = terminal.Session(repo=project.repo, scope=project.scope, data_dir=tmp_path / "profile")
    session.execute("/search callers:total")
    out = capsys.readouterr().out
    assert "add()" in out and "Unresolved calls in the batch" in out
    assert "outside.py" not in out and "text_only" not in out
    assert console_ui._history_line("/search callers:total") is None
    session.execute("/help search")
    help_text = capsys.readouterr().out
    assert "callers:" in help_text and "calls:" in help_text
    assert not (tmp_path / "profile").exists()


def test_rich_summary_explains_batch_wide_coverage(project, tmp_path, capsys, rich_tty):
    session = terminal.Session(repo=project.repo, scope=project.scope, data_dir=tmp_path / "profile")
    session.execute("/search callers:total")
    out = capsys.readouterr().out
    assert "Matching functions" in out and "Unresolved calls in the batch" in out
    assert "src/store.py:3" in out and "src/price.py:1" in out
    assert "outside.py" not in out
