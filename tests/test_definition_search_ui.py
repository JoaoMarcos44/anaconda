"""Definition search stays local and identifies functions across user interfaces."""
import json

import pytest

from anaconda_harness import cli, conversation, retrieval, scope_lookup, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Definition searches must stay local")

    monkeypatch.setattr(cli, "review", reject)
    monkeypatch.setattr(conversation.Prompt, "submit", reject)


@pytest.fixture
def project(tmp_path, request):
    repo = tmp_path / "repo"
    files = {
        "src/preco.py": "def total(): return 17\n",
        "src/loja.py": "from .preco import total as soma\n\ndef fechar():\n    return soma()\n",
        "src/alternativo.py": "def total(): return 99\n\ndef fechar():\n    return total()\n",
        "outside.py": "def total(): return 123\n",
    }
    if getattr(request, "param", None) == "syntax_error":
        files["src/erro.py"] = "def quebrado(:\n    pass\n"
    fixture_repository(repo, files, "Local definition search")
    return repo


def limit_files_to(monkeypatch, size):
    """Files above `size` are neither captured nor searched as large files."""
    monkeypatch.setattr(snapshot, "MAX_FILE_BYTES", size)
    monkeypatch.setattr(scope_lookup, "MAX_EXCERPT_FILE_BYTES", size)


@pytest.fixture
def search_args(project, tmp_path):
    return ["--repo", str(project), "--scope", "src", "--ledger-dir", str(tmp_path / "profile")]


def test_search_help_describes_definitions_and_file_selector(project, tmp_path, capsys):
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/help search")
    out = capsys.readouterr().out
    assert "defs:" in out and "@" in out
    assert not (tmp_path / "profile").exists()


def test_search_skips_rendering_when_cli_returns_no_report(tmp_path, monkeypatch, capsys):
    session = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    monkeypatch.setattr(session, "run_cli", lambda args: None)
    session.execute("/search defs:total")
    assert not capsys.readouterr().out


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_definitions_are_listed_without_call_statistics(project, tmp_path, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/search defs:total")
    out = capsys.readouterr().out
    assert "Definitions" in out
    assert "src/preco.py:1" in out and "src/alternativo.py:1" in out
    assert "outside.py" not in out and "src/loja.py" not in out
    assert "Unresolved calls" not in out and "Confirmed relations" not in out
    assert not (tmp_path / "profile").exists()


def test_callers_file_selector_filters_homonym_in_session_shell_and_compact(project, tmp_path, search_args, capsys):
    query = "callers:total@src/preco.py"
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute(f"/buscar {query}")
    out = capsys.readouterr().out
    assert "src/loja.py:4" in out and "src/preco.py:1" in out
    assert "src/alternativo.py" not in out

    assert cli.main(["buscar", query, *search_args]) == 0
    out = capsys.readouterr().out
    assert "src/loja.py:4" in out and "src/preco.py:1" in out
    assert "src/alternativo.py" not in out

    assert cli.main([*search_args, "--authorized", "--search", query, "--format", "compact"]) == 0
    compact = json.loads(capsys.readouterr().out)
    paths = compact["paths"]
    assert [(paths[row["at"][0]], row["at"][1]) for row in compact["results"]] == [("src/loja.py", 4)]
    assert [(paths[path], line) for path, line in compact["results"][0]["calls"]] == [("src/preco.py", 1)]
    assert "src/alternativo.py" not in paths
    assert not (tmp_path / "profile").exists()


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_ast_limit_explains_partial_search_with_contextual_scope_hint(
    project, tmp_path, search_args, capsys, monkeypatch, request, rich
):
    if rich:
        request.getfixturevalue("rich_tty")
    monkeypatch.setattr(retrieval, "MAX_AST_NODES", 1)
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/search defs:total")
    out = capsys.readouterr().out
    assert "Partial search" in out and "/scope PATH" in out
    assert "--scope PATH" not in out

    assert cli.main(["buscar", "defs:total", *search_args]) == 0
    out = capsys.readouterr().out
    assert "Partial search" in out and "--scope PATH" in out
    assert "/scope PATH" not in out
    assert not (tmp_path / "profile").exists()


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_homonym_hint_is_only_shown_for_an_unqualified_name(project, tmp_path, search_args, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    for query in ("callers:total", "callers:tot*", "callers:total@src/preco.py"):
        session.execute(f"/buscar {query}")
        session_out = " ".join(capsys.readouterr().out.split())
        assert "src/loja.py:4" in session_out
        assert cli.main(["buscar", query, *search_args]) == 0
        shell_out = " ".join(capsys.readouterr().out.split())
        assert "src/loja.py:4" in shell_out
        if query == "callers:total":
            assert "src/alternativo.py:4" in session_out and "src/alternativo.py:4" in shell_out
            assert "/search defs:total" in session_out and "@PATH.py" in session_out
            assert "anaconda search defs:total" in shell_out and "@PATH.py" in shell_out
        else:
            assert "@PATH.py" not in session_out and "@PATH.py" not in shell_out
            assert "/search defs:total" not in session_out
            assert "anaconda search defs:total" not in shell_out
    assert not (tmp_path / "profile").exists()


def test_rich_definition_search_does_not_echo_out_of_scope_path(project, tmp_path, capsys, rich_tty):
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/buscar defs:total@outside.py")
    out = capsys.readouterr().out
    assert "outside.py" not in out
    assert "src/preco.py" not in out and "src/alternativo.py" not in out
    assert "Definitions" in out
    assert not (tmp_path / "profile").exists()


@pytest.mark.parametrize("project", ["syntax_error"], indirect=True)
@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_syntax_error_warns_that_search_is_partial(project, tmp_path, search_args, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/search defs:total")
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and "syntax error" in out
    assert "src/preco.py:1" in out
    assert cli.main(["buscar", "defs:total", *search_args]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and "syntax error" in out
    assert "src/preco.py:1" in out
    assert not (tmp_path / "profile").exists()


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_relation_limit_warns_that_search_is_partial(project, tmp_path, search_args, capsys, monkeypatch, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    monkeypatch.setattr(retrieval, "MAX_RELATIONS", 1)
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/buscar callers:total")
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and "relation limit" in out
    assert "/scope PATH" in out
    assert cli.main(["buscar", "callers:total", *search_args]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and "relation limit" in out
    assert "--scope PATH" in out
    assert not (tmp_path / "profile").exists()


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
@pytest.mark.parametrize("omitted", [1, 2])
def test_file_size_limit_reports_count_without_scope_hint(
    project, tmp_path, search_args, capsys, monkeypatch, request, rich, omitted
):
    if rich:
        request.getfixturevalue("rich_tty")
    sizes = [(project / "src" / name).stat().st_size for name in ("preco.py", "alternativo.py", "loja.py")]
    assert sizes[0] < sizes[1] < sizes[2]
    limit_files_to(monkeypatch, sizes[2 - omitted])
    description = f"per-file size limit exceeded in {omitted} " + ("file" if omitted == 1 else "files")
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/search defs:total")
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and description in out
    assert "/scope PATH" not in out and "--scope PATH" not in out

    assert cli.main(["buscar", "defs:total", *search_args]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and description in out
    assert "/scope PATH" not in out and "--scope PATH" not in out
    assert not (tmp_path / "profile").exists()


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_file_size_and_ast_limits_report_both_causes(project, tmp_path, search_args, capsys, monkeypatch, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    limit_files_to(monkeypatch, (project / "src" / "preco.py").stat().st_size)
    monkeypatch.setattr(retrieval, "MAX_AST_NODES", 1)
    session = terminal.Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    session.execute("/search defs:total")
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and "per-file size limit exceeded in 2 files" in out
    assert "Python analysis limit" in out and "/scope PATH" in out

    assert cli.main(["buscar", "defs:total", *search_args]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and "per-file size limit exceeded in 2 files" in out
    assert "Python analysis limit" in out and "--scope PATH" in out
    assert not (tmp_path / "profile").exists()
