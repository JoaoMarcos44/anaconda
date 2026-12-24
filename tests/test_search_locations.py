"""The compact search export is a view of the same authorized, bounded static search."""
import json
from unittest.mock import patch

import pytest

from anaconda_harness import providers
from anaconda_harness import repository_actions
from anaconda_harness import cli, conversation
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture(autouse=True)
def offline():
    with (patch.object(providers.codex, "review", side_effect=AssertionError("provider")),
          patch.object(conversation.Prompt, "submit", side_effect=AssertionError("model"))):
        yield


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    source = ("from .amounts import charge_a, charge_b\n"
              "def checkout(): return charge_a() + charge_b()\n"
              "def order(): return charge_b()\n")
    version = fixture_repository(repo, {
        "src/equipe/loja.py": source,
        "src/equipe/amounts.py": "def charge_a(): return 'private example text'\ndef charge_b(): return 29\n",
        "src/equipe/archive.py": "private_token = 'synthetic-sensitive-value'\n# checkout\n",
        "src/equipe/notes\u200b.py": "# checkout\n",
        "outside.py": "def checkout(): return 'out of scope'\n",
    }, "Search location fixture [skip ci]")
    (repo / "src/equipe/loja.py").write_text("uncommitted()\n", encoding="utf-8")
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(tmp_path / "profile")]
    return args, version


def result(args, capsys, *, compact):
    captured = []
    mode = "compact" if compact else "json"
    argv = [*args, "--format", mode]
    assert cli.main(argv) == 0
    text, error = capsys.readouterr()
    assert not error
    data = json.loads(text)
    if compact:
        assert text.count("\n") == 1
        assert not any(key in text for key in ("private example text", "outside.py", "uncommitted", "def checkout"))
        assert cli.main(argv, on_json=captured.append) == 0
        assert capsys.readouterr() == ("", "") and captured == [data]
    return data, text


@pytest.mark.parametrize("query", ["checkout", "checkout()", "calls:checkout", "callers:charge_*", "absent"])
def test_recover_every_result_and_every_visible_link_in_order(project, capsys, query):
    args, commit = project
    full, standard = result([*args, "--search", query], capsys, compact=False)
    saved, compact = result([*args, "--search", query], capsys, compact=True)
    assert full["commit"] == saved["commit"] == commit and full["scope"] == saved["scope"] == "src"
    assert saved["view"] == "anaconda-search-locations-v1" and saved["direction"] == full.get("direction", "text")
    assert saved["coverage"] == full["coverage"] and saved["limits"] == full["limits"]
    assert saved["coverage"]["privacy_path"] == saved["coverage"]["withheld_files"] == 1
    assert "archive.py" not in compact and "notes" not in compact
    assert len(compact.encode()) < len(standard.encode())
    paths = saved["paths"]
    assert len(paths) == len(set(paths))
    assert len(paths) == (0 if query == "absent" else 2)
    incoming = saved["direction"] == "callers"

    def decode(point):
        index, line = point
        return paths[index], line

    for hit, row in zip(full["results"], saved["results"], strict=True):
        assert decode(row["at"]) == (hit["path"], hit["start_line"])
        for key in ("exact_match", "called_by_match"):
            assert row.get(key, False) == hit.get(key, False)
        endpoint = "target" if incoming else "source"
        assert [decode(p) for p in row.get("calls" if incoming else "callers", [])] == [
            (edge[endpoint + "_path"], edge[endpoint + "_line"]) for edge in hit["relations"]
        ]
        assert not set(row) - {"at", "exact_match", "called_by_match", "calls" if incoming else "callers"}


def test_preserve_truncation_without_repeating_a_long_path(tmp_path, capsys):
    repo = tmp_path / "repo"
    path = "orders/long_path_for_garden_deliveries_京都.py"
    body = "".join(f"def ship_{n}(): return calculate()\n" for n in range(25))
    fixture_repository(repo, {path: "def calculate(): return 1\n" + body}, "Shared destination [skip ci]")
    args = ["--repo", str(repo), "--scope", ".", "--authorized", "--ledger-dir", str(tmp_path / "profile")]
    report, text = result([*args, "--search", "calls:ship_*"], capsys, compact=True)
    assert report["paths"] == [path] and text.count(json.dumps(path)) == 1
    assert report["results"] == [{"at": [0, 1], "callers": [[0, n] for n in range(2, 18)]}]
    assert report["coverage"]["relations"] == 25 and report["coverage"]["omitted_relations"] == 9


@pytest.mark.parametrize("args", [["--doctor"], ["--rules"], ["--repo", ".", "--scope", ".", "--authorized"]])
def test_reject_compact_without_search_before_any_action(capsys, args):
    with patch.object(repository_actions, "run", side_effect=AssertionError("unexpected repository action")):
        assert cli.main([*args, "--format", "compact"]) == 1
    output, error = capsys.readouterr()
    assert not output and "--search" in error and "compact" in error


def test_locations_preserve_the_same_authorization_requirement(project, capsys):
    args, _ = project
    args.remove("--authorized")
    with patch.object(repository_actions, "search_index", side_effect=AssertionError("unexpected search")):
        assert cli.main([*args, "--search", "checkout", "--format", "compact"]) == 1
    output, error = capsys.readouterr()
    assert not output and "--authorized" in error
