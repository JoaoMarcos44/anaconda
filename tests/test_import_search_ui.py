"""Offline import navigation and clear feedback about search limits."""
import json

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli, console_ui, conversation, retrieval, terminal
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def sample(tmp_path, monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Import search must be local")

    monkeypatch.setattr(repository_actions.codex, "review", reject)
    monkeypatch.setattr(conversation.Prompt, "submit", reject)
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/local.py": "# import math\nimport math as m\nfrom math import pi\n",
                              "src/other.py": "from .tools import math\n", "src/query.sql": "select 1;\n",
                              "else.py": "import math\n"}, "Offline import navigation")
    return repo, tmp_path / "profile"


@pytest.mark.parametrize("rich", [False, True])
def test_imports_do_not_show_call_counts_or_disclose_hidden_paths(sample, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    repo, profile = sample
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/buscar imports:math")
    out = capsys.readouterr().out
    assert "Imports" in out and "src/local.py:2" in out and "src/local.py:3" in out
    assert "src/local.py:1" not in out and "src/other.py" not in out and "else.py" not in out
    assert "Matching functions" not in out and "Confirmed relations" not in out
    assert "Partial search" in out
    session.execute("/buscar imports:math@src/absent.py")
    out = capsys.readouterr().out
    assert "src/absent.py" not in out and "No matching import" in out
    assert not profile.exists()


def test_typed_import_selector_and_compact_locations(sample, capsys):
    repo, profile = sample
    args = ["--repo", str(repo), "--ledger-dir", str(profile), "--authorized", "--scope", "src",
            "--linguagem=Python", "--search=imports:math@src/local.py", "--format=compact"]
    assert cli.main(args) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["direction"] == "imports"
    assert info["paths"] == ["src/local.py"]
    assert info["results"] == [{"at": [0, line], "exact_match": True} for line in [2, 3]]
    assert info["coverage"]["matched_imports"] == 2
    assert info["coverage"]["import_files_unavailable"] == 0
    assert info["coverage"]["language_filter"] == ["Python"]
    assert not profile.exists()


def test_counter_reports_python_ast_limit_without_guessing(sample, capsys, monkeypatch):
    repo, profile = sample
    monkeypatch.setattr(retrieval, "MAX_AST_NODES", 1)
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/buscar --linguagem=Python imports:math")
    out = capsys.readouterr().out
    assert "Partial search" in out and "Python analysis limit" in out and "No matching import" in out


def test_module_scope_and_file_selector_are_different_at_signs():
    ui = console_ui._ConsoleCompleter({"/buscar": "Buscar"})
    ui.paths = ["src/a.ts", "src/b.rs", "src/Box.java", "src/theme.css", "src/lib.py", "src/a.vbs", "src/page.vue"]

    def complete(query):
        return [item.text for item in ui.get_completions(Document("/buscar " + query), CompleteEvent())]

    assert not complete("imports:@scope/pkg")
    assert complete("imports:@scope/pkg@src/a") == ["src/a.ts"]
    assert complete("imports:std::*@") == ["src/a.ts", "src/b.rs", "src/Box.java", "src/lib.py", "src/page.vue"]
    assert not complete("imports:https://invalid@")
