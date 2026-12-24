"""Model selection stays local and uses only a catalog loaded in this session."""
import io
import sys
import threading
import types
from unittest.mock import Mock, patch

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import cli, codex, console_ui, terminal, terminal_dispatch


@pytest.fixture
def catalog(monkeypatch):
    module = types.ModuleType("anaconda_harness.codex_models")
    module.catalog = Mock(return_value={
        "provider": "codex", "source": "codex_cli", "login": "chatgpt", "access_verified": False,
        "models": [
            {"id": "gpt-alpha", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "low"},
            {"id": "gpt-beta", "reasoning_efforts": ["medium"], "default_reasoning_effort": "medium"},
        ],
    })
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module.catalog


def choices(completer, text):
    return [item.text for item in completer.get_completions(
        Document(text=text), CompleteEvent(completion_requested=True))]


@pytest.mark.parametrize("command", ["/modelos", "/models", "/modelo", "/model"])
@pytest.mark.parametrize("rich", [False, True])
def test_list_catalog_without_prompt(command, rich, catalog, monkeypatch, capsys, request):
    if rich:
        request.getfixturevalue("rich_tty")
    ask = Mock(side_effect=AssertionError("model prompt"))
    monkeypatch.setattr(terminal.Session, "ask", ask)
    state = terminal.Session(model="gpt-beta")
    state.chat.history.append(("question", "answer"))
    state.execute(command)
    output = capsys.readouterr().out.casefold()
    for text in ("1", "2", "gpt-alpha", "gpt-beta", "low", "high", "medium", "default",
                 "selected", "/model", "--model", "account", "cache", "/context-window"):
        assert text in output
    assert state.chat.history == [("question", "answer")]
    catalog.assert_called_once_with()
    ask.assert_not_called()


def test_numbered_and_manual_selection_preserve_transition(catalog):
    state = terminal.Session(model="old-model")
    state.execute("/modelos")
    state.chat.history.append(("question", "answer"))
    state.identity_warned = True
    state.execute("/model 2")
    assert state.model == "gpt-beta"
    assert not state.chat.history and not state.identity_warned
    state.chat.history.append(("question", "answer"))
    state.execute("/modelo gpt-beta")
    assert state.chat.history == [("question", "answer")]
    state.execute("/modelo custom-model")
    assert state.model == "custom-model" and not state.chat.history
    catalog.assert_called_once_with()


def test_catalog_shows_the_default_effort_inline_and_keeps_short_rows(catalog, capsys):
    catalog.return_value["models"][0].update(reasoning_efforts=["low", "medium", "high", "xhigh"],
                                             default_reasoning_effort="high")
    state = terminal.Session(model="gpt-alpha")
    state.execute("/modelos")
    output = capsys.readouterr().out
    assert "OpenAI" in output and "ChatGPT" in output
    assert "high (default)" in output
    assert "anaconda --console models" in output
    assert all(len(row) <= 80 for row in output.splitlines() if "gpt-" in row)


def test_no_catalog_entries_preserve_current_model_without_suggesting_a_number(catalog, capsys):
    catalog.return_value["models"] = []
    state = terminal.Session(model="custom-model")
    state.execute("/modelos")
    output = capsys.readouterr().out
    assert "No models" in output and "/model N" not in output
    assert state.model == "custom-model" and state.model_ids == ()


@pytest.mark.parametrize("number", ["0", "3", "99999999999999999999999999999999999999999999999999"])
def test_number_must_reference_latest_successful_session_list(number, catalog):
    state = terminal.Session(model="old-model")
    with pytest.raises(ValueError, match="/models"):
        state.execute("/modelo 1")
    state.execute("/modelos")
    with pytest.raises(ValueError, match="/models"):
        state.execute(f"/modelo {number}")
    assert state.model == "old-model"


def test_catalog_error_discards_previous_list(catalog):
    state = terminal.Session()
    state.execute("/modelos")
    catalog.side_effect = ValueError("falha sintética")
    with pytest.raises(ValueError, match="falha sintética"):
        state.execute("/modelos")
    with pytest.raises(ValueError, match="/models"):
        state.execute("/modelo 1")


def test_other_provider_does_not_query_codex(catalog, capsys):
    state = terminal.Session(provider="claude-code", model="custom-model")
    state.execute("/modelos")
    output = capsys.readouterr().out.casefold()
    assert "/provider codex" in output and "/model" in output
    catalog.assert_not_called()
    state.execute("/modelo another-model")
    assert state.model == "another-model"


def test_changing_provider_invalidates_numbered_list(catalog):
    state = terminal.Session()
    state.execute("/modelos")
    state.execute("/provedor claude-code")
    state.execute("/provedor codex")
    with pytest.raises(ValueError, match="/models"):
        state.execute("/modelo 1")


@pytest.mark.parametrize("error", [None, ValueError("login falhou"), KeyboardInterrupt()])
def test_login_attempt_invalidates_numbered_list_even_when_unsuccessful(error, catalog, monkeypatch):
    state = terminal.Session()
    state.execute("/modelos")
    monkeypatch.setattr(codex, "login_chatgpt", Mock(side_effect=error))
    if isinstance(error, ValueError):
        with pytest.raises(ValueError, match="login falhou"):
            state.execute("/login entrar")
    else:
        state.execute("/login entrar")
    with pytest.raises(ValueError, match="/models"):
        state.execute("/modelo 1")


def test_resuming_invalidates_numbered_list(catalog, monkeypatch):
    state = terminal.Session()
    state.execute("/modelos")
    saved = {"scope": ".", "model": "gpt-alpha", "budget_tokens": 32000, "audit_id": None,
             "provider": "codex", "blue": False, "skill": None, "use_sources": False, "stale": False}
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *args: saved)
    state.execute("/retomar")
    with pytest.raises(ValueError, match="/models"):
        state.execute("/modelo 1")


@pytest.mark.parametrize("error", [None, ValueError("status indisponível")])
def test_failed_login_status_also_discards_the_cached_selection(catalog, monkeypatch, error):
    state = terminal.Session()
    state.execute("/modelos")
    monkeypatch.setattr(codex, "logged_in", Mock(return_value=False, side_effect=error))
    with pytest.raises(ValueError):
        state.execute("/login codex")
    with pytest.raises(ValueError, match="/models"):
        state.execute("/modelo 1")


def test_completion_uses_only_loaded_ids_without_io(catalog):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    assert choices(completer, "/modelo gpt-") == []
    completer.model_ids = ("gpt-alpha", "gpt-beta")
    with patch("builtins.open", side_effect=AssertionError("disk access")), \
         patch("os.listdir", side_effect=AssertionError("disk access")), \
         patch("os.scandir", side_effect=AssertionError("disk access")):
        assert choices(completer, "/modelo gpt-a") == ["gpt-alpha"]
        assert choices(completer, "/model gpt-b") == ["gpt-beta"]
        assert choices(completer, "/modelo 1") == []
    catalog.assert_not_called()


def test_tab_completes_loaded_model_in_real_prompt(catalog):
    with create_pipe_input() as pipe:
        console = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=DummyOutput())
        pipe.send_text("/model gpt-a\t")
        enter = threading.Timer(0.3, lambda: pipe.send_text("\r"))
        enter.start()
        try:
            assert console.read("repo", ".", "old-model", model_ids=("gpt-alpha",)) == "/model gpt-alpha"
        finally:
            enter.join()
    catalog.assert_not_called()


def test_session_forwards_loaded_ids_to_prompt(catalog, monkeypatch):
    class Console:
        def __init__(self):
            self.ids = []
        def clear_history(self):
            pass
        def welcome(self, *args, **kwargs):
            pass
        def mark_error(self, *args):
            pass
        def read(self, *args, **kwargs):
            self.ids.append(kwargs.get("model_ids", ()))
            return ["/modelos", "/sair"][len(self.ids) - 1]
    console = Console()
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    assert terminal.session() == 0
    assert console.ids == [(), ("gpt-alpha", "gpt-beta")]
    catalog.assert_called_once_with()


@pytest.mark.parametrize("command", ["modelos", "models", "modelo", "model"])
def test_one_shot_listing_does_not_access_git_or_submit(command, catalog, monkeypatch, capsys):
    monkeypatch.setattr(terminal, "repository_root", Mock(side_effect=AssertionError("Git")))
    monkeypatch.setattr(terminal.Session, "ask", Mock(side_effect=AssertionError("model prompt")))
    assert cli.main([command]) == 0
    assert "--model" in capsys.readouterr().out
    catalog.assert_called_once_with()


def test_startup_and_help_do_not_query_catalog(catalog, monkeypatch):
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(sys, "stdin", io.StringIO("/ajuda\n/sair\n"))
    assert terminal.session() == 0
    catalog.assert_not_called()
