"""Exercise the indexed paths, actual prompt buffer and Git blobs together."""
import io
import subprocess
import sys

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy


@pytest.fixture
def session(tmp_path):
    repo = tmp_path / "loja"
    fixture_repository(repo, {
        " vendas.py": "def total():\n    return 740\n",
        "vendas.py": "def total():\n    return 200\n",
        " src/frete.py": "taxa = 1\n",
        "src/frete.py": "taxa = 2\n",
        "src/itens/base.py": "valor = 12\n",
    }, "loja")
    return terminal.Session(repo=repo, data_dir=tmp_path / "perfil")


def _choices(session, line):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.paths = session.paths
    completer.scope_root = session.indexed_directory
    event = CompleteEvent(completion_requested=True)
    return [item.text for item in completer.get_completions(Document(line), event)]


def test_tab_selects_the_exact_git_name_even_when_an_unspaced_twin_exists(session, capsys):
    session.execute("/indexar")
    capsys.readouterr()
    with create_pipe_input() as pipe:
        output = Vt100_Output(io.StringIO(), lambda: Size(rows=25, columns=85))
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text('/ler " ven":2\t\r')
        line = ui.read(session.repo, session.scope, session.model, paths=session.paths)
        assert line == '/ler " vendas.py":2'
        session.execute(line)
        page = capsys.readouterr().out
        assert "return 740" in page and "return 200" not in page
    session.execute('/fatiar " vendas.py":2')
    assert session.scope == " vendas.py" and session.slice_line == 2
    assert "return 740" in capsys.readouterr().out
    session.execute('/escopo " src"')
    assert session.scope == " src"
    session.execute('/ler " src/frete.py"')
    assert "taxa = 1" in capsys.readouterr().out


def test_path_menu_protects_significant_spaces_without_requiring_an_open_quote(session, capsys):
    session.execute("/indexar")
    names = _choices(session, "/ler ")
    assert '" vendas.py"' in names and "vendas.py" in names
    assert '" src"' in _choices(session, "/escopo ")
    session.execute("/ler " + next(name for name in names if name.startswith('" vendas')))
    assert "return 740" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["/indexar", "/cobertura"])
def test_failed_refresh_drops_paths_that_are_no_longer_permitted(session, command):
    session.execute("/escopo src")
    session.execute(command)
    assert "src/frete.py" in _choices(session, "/ler src/")
    set_policy(session.data_dir, session.repo, [" src"], [], False)
    with pytest.raises(ValueError, match="política"):
        session.execute(command)
    assert _choices(session, "/ler ") == []
    assert _choices(session, "/escopo ") == []
    set_policy(session.data_dir, session.repo, ["src"], [], False)
    session.execute(command)
    assert "src/frete.py" in _choices(session, "/ler src/")


def test_tab_does_not_offer_ancestors_above_the_authorized_index(session):
    set_policy(session.data_dir, session.repo, ["src/itens"], [], False)
    session.execute("/escopo src/itens")
    session.execute("/indexar")
    options = _choices(session, "/escopo s")
    assert options == ["src/itens", "src/itens/base.py"]
    for choice in options:
        session.execute("/escopo " + choice)
        session.execute("/indexar")
        assert session.paths == ("src/itens/base.py",)


def test_shell_keeps_the_path_argument_passed_as_a_single_word(session):
    command = [sys.executable, "-B", "-m", "anaconda_harness", "ler", " vendas.py:2",
               "--repo", str(session.repo), "--ledger-dir", str(session.data_dir)]
    result = subprocess.run(command, check=True, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert "return 740" in result.stdout and "return 200" not in result.stdout


def test_compact_index_and_reading_keep_short_counts_on_one_line(session, rich_tty, capsys):
    rich_tty(width=40)
    session.execute("/escopo src/itens")
    session.execute("/indexar")
    index = capsys.readouterr().out
    assert any("elegíveis" in line.lower() and line.endswith(" 1") for line in index.splitlines())
    session.execute("/ler src/itens/base.py")
    page = capsys.readouterr().out
    assert "1 linha" in page and "1 linhas" not in page


def test_spaces_inside_quotes_are_significant_for_paths_but_not_for_settings(session):
    session.execute('/escopo " src"')
    session.execute('/provedor " claude-code "')
    session.execute('/orcamento " 4096 "')
    assert (session.scope, session.provider, session.budget) == (" src", "claude-code", 4096)
