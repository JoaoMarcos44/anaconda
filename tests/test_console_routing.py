"""Exercise the console's real parser, completion engine and prompt layout together."""
from __future__ import annotations

import io

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, terminal
from anaconda_harness.commands import parse_command
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def console():
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=28, columns=90))
    with create_pipe_input() as pipe:
        yield console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)


def _choices(console, text):
    event = CompleteEvent(completion_requested=True)
    completions = console._completer.get_completions(Document(text), event)
    return [text[:len(text) + item.start_position] + item.text for item in completions]


def _status(console, text):
    console._session.default_buffer.reset(document=Document(text))
    return "".join(fragment for _, fragment in console._toolbar())


def test_completing_or_recalling_a_command_before_adding_an_id_keeps_it_local(console):
    completed, = _choices(console, "acha")
    console._session.history.append_string("achados")
    recalled, = console._session.history.get_strings()
    for prefix in (completed, recalled):
        command = prefix + " audit_123"
        assert parse_command(command) == ("/findings", "audit_123")
        assert "/achados" in _status(console, command)
    assert parse_command("achados importantes no projeto?") is None
    assert "Pergunta para codex" in _status(console, "achados importantes no projeto?")


def test_tab_and_the_next_keystroke_in_the_same_input_batch(console):
    console._session.input.send_text("acha\t audit_123\r")
    line = console.read("loja", ".", "modelo")
    assert line == "/achados audit_123"
    assert parse_command(line) == ("/findings", "audit_123")


@pytest.mark.parametrize(("prefix", "name", "target"), [
    ("/hel", "/help", "/ajuda"), ("/sea", "/search", "/buscar"),
    ("/qui", "/quit", "/sair"), ("/exi", "/exit", "/sair"),
])
def test_documented_shortcuts_can_be_completed_and_executed(console, prefix, name, target):
    assert name in _choices(console, prefix)
    assert name in _status(console, prefix)
    assert parse_command(name) == (target, "english" if name == "/help" else "")


def test_toolbar_classifies_the_entire_input_without_echoing_it(console):
    question = "anaconda update" + " " * 140 + "como funciona?"
    local = " " * 140 + "anaconda update"
    assert parse_command(question) is None
    assert "Pergunta para codex" in _status(console, question)
    assert "como funciona?" not in _status(console, question)
    assert parse_command(local) == ("/update", "")
    assert "/update" in _status(console, local)
    with pytest.raises(ValueError, match="codex login"):
        parse_command("codex logout")
    assert "Pergunta para" not in _status(console, "codex logout")
    assert "codex login" in _status(console, "codex logout")


def test_path_hints_for_both_languages_explain_how_to_enable_completions(console):
    for line in ("/ler ", "/read ", "/scope ", "/slice "):
        expected = "/indexar" if line == "/ler " else "/index"
        assert expected in _status(console, line).split()


def test_toolbar_previews_the_local_action_before_enter(console, monkeypatch):
    from anaconda_harness import repository_discovery, snapshot

    def no_io(*args, **kwargs):
        pytest.fail("typing must not start discovery")

    monkeypatch.setattr(repository_discovery, "discover_repositories", no_io)
    monkeypatch.setattr(snapshot, "inventory", no_io)
    for line, expected in (
        ("Find files related to cart", "Search files locally"),
        ("List local repositories", "Find repositories"),
        ("Preview a fix for cart.py", "Local preview"),
        ("Fix src/cart.py", "Prepare patch"),
        ("Update src/cart.py", "Prepare patch"),
    ):
        hint = _status(console, line)
        assert expected in hint and "Enter" in hint and "cart.py" not in hint
    assert "Prepare patch" not in _status(console, "/ask Fix src/cart.py")


@pytest.mark.parametrize("width", [20, 24, 36, 48, 80])
def test_development_toolbar_keeps_the_action_on_narrow_screens(console, monkeypatch, width):
    from prompt_toolkit.utils import get_cwidth

    monkeypatch.setattr(console, "_width", lambda: width)
    console._context_indicator = "Local 11% | ~950 tokens"
    for text, action in (("Fix cart.py", "patch"), ("Find files related to cart", "files"),
                         ("List repositories", "repo"), ("Preview a fix in cart.py", "preview")):
        hint = _status(console, text)
        assert action in hint.casefold() and "Enter" in hint and get_cwidth(hint) <= width


def test_toolbar_uses_the_same_language_as_the_matching_completions(console):
    for prefix in ("/MOD", "/compa", "/for"):
        hint = _status(console, prefix)
        assert "Tab complete" in hint
        assert [word for word in hint.split() if word.startswith("/")] == _choices(console, prefix)[:4]
    assert "/modelo" in _status(console, "/modelo")
    unknown = _status(console, "/xyzzy")
    assert "Unknown command" in unknown and "/help" in unknown


def test_scope_menu_only_suggests_selectable_paths_within_the_chosen_repo(tmp_path, console):
    repo = tmp_path / "loja"
    fixture_repository(repo, {"src/pkg/base/a.py": "preco = 12\n", "src/other.py": "iva = 3\n"}, "loja")
    session = terminal.Session(data_dir=tmp_path / "perfil")
    session.execute(f'/repo "{repo / "src" / "pkg"}"')
    session.execute("/indexar")
    console._session.input.send_text("/escopo src/pkg/base/a\t\r")
    selected = console.read(session.repo, session.scope, session.model, paths=session.paths,
                            scope_root=session.indexed_directory)
    assert selected == "/escopo src/pkg/base/a.py"
    choices = _choices(console, "/escopo s")
    assert choices == ["/escopo src/pkg", "/escopo src/pkg/base", "/escopo src/pkg/base/a.py"]
    for choice in choices:
        session.execute(choice)
        assert session.scope == choice.split()[1]
