"""Model selection stays local and uses only a catalog loaded in this session."""
import io
import sys
import threading
from unittest.mock import Mock, patch

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import cli, codex, codex_models, console_ui, terminal, terminal_dispatch


@pytest.fixture
def catalog(monkeypatch):
    listing = Mock(return_value={
        "provider": "codex", "source": "codex_cli", "login": "chatgpt", "access_verified": False,
        "models": [
            {"id": "gpt-alpha", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "low"},
            {"id": "gpt-beta", "reasoning_efforts": ["medium"], "default_reasoning_effort": "medium"},
        ],
    })
    monkeypatch.setattr(codex_models, "catalog", listing)
    return listing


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
                 "selected", "/model", "press enter", "account", "cache", "/context-window"):
        assert text in output
    assert "anaconda --console models" not in output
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


def test_portuguese_catalog_keeps_the_literal_model_id_after_selection(catalog, capsys):
    from anaconda_harness import i18n

    catalog.return_value["models"][0]["id"] = "Answer"
    state = terminal.Session(model="gpt-beta")
    with i18n.using("pt"):
        state.execute("/models")
        state.execute("1")
        state.execute("/modelos")
    output = capsys.readouterr().out
    assert state.model == "Answer"
    assert output.count("Modelo selecionado: Answer") == 2
    assert "* 1. Answer" in output and "* selecionado" in output


def test_catalog_shows_the_default_effort_inline_and_keeps_short_rows(catalog, capsys):
    catalog.return_value["models"][0].update(reasoning_efforts=["low", "medium", "high", "xhigh"],
                                             default_reasoning_effort="high")
    state = terminal.Session(model="gpt-alpha")
    state.execute("/modelos")
    output = capsys.readouterr().out
    assert "OpenAI" in output and "ChatGPT" in output
    assert "high (default)" in output
    assert "Enter alone to cancel" in output
    assert all(len(row) <= 80 for row in output.splitlines() if "gpt-" in row)


def test_no_catalog_entries_preserve_current_model_without_suggesting_a_number(catalog, capsys):
    catalog.return_value["models"] = []
    state = terminal.Session(model="custom-model")
    state.execute("/modelos")
    output = capsys.readouterr().out
    assert "No models" in output and "/model N" not in output and "press Enter" not in output
    assert state.model == "custom-model" and state.model_ids == ()
    assert "/login" in output and "/model ID" in output


@pytest.mark.parametrize("rich", [False, True])
def test_selected_marker_moves_without_using_color_and_disappears_for_an_unlisted_id(catalog, capsys, rich, request):
    if rich:
        request.getfixturevalue("rich_tty")(width=90)
    state = terminal.Session(model="gpt-beta")
    for command, expected in (("/models", "* 2. gpt-beta"), ("1", "* 1. gpt-alpha")):
        state.execute(command)
        if command == "1":
            state.execute("/models")
        text = capsys.readouterr().out
        assert expected in text and "* selected" in text
        assert text.count("* 1.") + text.count("* 2.") == 1
    state.execute("/model custom-model")
    state.execute("/models")
    text = capsys.readouterr().out
    assert "* 1." not in text and "* 2." not in text
    assert "not in this catalog" in text and state.model == "custom-model"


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
    console = Mock()
    console.read.side_effect = ["/modelos", "1", "/sair"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    assert terminal.session() == 0
    prompts = console.read.call_args_list
    ids = ("gpt-alpha", "gpt-beta")
    assert [call.kwargs["model_ids"] for call in prompts] == [(), ids, ids]
    assert [call.kwargs["choosing_model"] for call in prompts] == [False, True, False]
    assert prompts[-1].args[2] == "gpt-alpha"
    catalog.assert_called_once_with()


@pytest.fixture
def console_session(monkeypatch, tmp_path):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path, model="old-model")
    ask = Mock()
    monkeypatch.setattr(state, "ask", ask)
    monkeypatch.setattr(terminal, "Session", lambda **kwargs: state)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))

    def run(*lines):
        console = Mock()
        console.read.side_effect = [*lines, "/exit"]
        monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
        assert terminal.session() == 0

    return state, ask, run


@pytest.mark.parametrize("command", ["models", "/models"])
def test_console_selects_first_listed_model_locally(command, console_session, catalog, capsys):
    state, ask, run = console_session
    state.chat.history.append(("question", "answer"))
    state.identity_warned = True
    run(command, "1")
    assert "1. gpt-alpha" in capsys.readouterr().out
    assert state.model == "gpt-alpha"
    assert not state.chat.history and not state.identity_warned
    catalog.assert_called_once_with()
    ask.assert_not_called()


def test_next_question_uses_the_selected_model(catalog, monkeypatch, tmp_path):
    complete = Mock(return_value=("answer", None))
    monkeypatch.setattr(codex, "complete", complete)
    state = terminal.Session(model="old-model", data_dir=tmp_path)
    state.execute("models")
    state.execute("1")
    complete.assert_not_called()
    state.execute("How do I start?")
    complete.assert_called_once()
    assert complete.call_args.args[1] == "gpt-alpha"
    catalog.assert_called_once_with()


def test_console_retries_invalid_model_number(console_session, catalog, capsys):
    state, ask, run = console_session
    run("/models", "3", "2")
    assert "outside this session's list" in capsys.readouterr().out
    assert state.model == "gpt-beta"
    catalog.assert_called_once_with()
    ask.assert_not_called()


def test_console_selects_two_digit_model_number(console_session, catalog, capsys):
    state, ask, run = console_session
    catalog.return_value["models"].extend(
        {"id": f"gpt-{number}", "reasoning_efforts": [], "default_reasoning_effort": None}
        for number in range(3, 11)
    )
    run("/models", "10")
    assert "10. gpt-10" in capsys.readouterr().out
    assert state.model == "gpt-10"
    catalog.assert_called_once_with()
    ask.assert_not_called()


def test_console_treats_numbers_as_chat_before_and_after_selection(console_session, catalog):
    state, ask, run = console_session
    run("1", "/models", "1", "2")
    assert state.model == "gpt-alpha"
    assert [call.args for call in ask.call_args_list] == [("1",), ("2",)]
    catalog.assert_called_once_with()


@pytest.mark.parametrize("interruption", ["hello", "/help", ""])
def test_console_other_input_ends_model_selection(interruption, console_session, catalog):
    state, ask, run = console_session
    run("/models", interruption, "1")
    assert state.model == "old-model"
    expected = [("hello",), ("1",)] if interruption == "hello" else [("1",)]
    assert [call.args for call in ask.call_args_list] == expected
    catalog.assert_called_once_with()


@pytest.mark.parametrize(("args", "tty"), [(["--console", "models"], False), (["models"], True)])
def test_console_starting_with_catalog_accepts_number_and_confirms_model(
        args, tty, catalog, monkeypatch, capsys, tmp_path):
    profile = tmp_path / "profile"
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: tty)
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(terminal, "repository_root", lambda _: None)
    monkeypatch.setattr(terminal, "repository_state", lambda _: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("  02  \n/exit\n"))
    monkeypatch.setattr(terminal.Session, "ask", Mock(side_effect=AssertionError("model prompt")))
    assert cli.main([*args, "--ledger-dir", str(profile)]) == 0
    output = capsys.readouterr().out
    assert "press Enter" in output
    assert "Selected model: gpt-beta" in output
    catalog.assert_called_once_with()
    if tty:
        from anaconda_harness import console_preferences

        assert console_preferences.load(profile, "codex") == {"model": "gpt-beta", "effort": None}
    else:
        assert not profile.exists()


@pytest.mark.parametrize("command", ["modelos", "models", "modelo", "model"])
def test_one_shot_listing_does_not_access_git_or_submit(command, catalog, monkeypatch, capsys):
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    monkeypatch.setattr(terminal, "repository_root", Mock(side_effect=AssertionError("Git")))
    monkeypatch.setattr(terminal.Session, "ask", Mock(side_effect=AssertionError("model prompt")))
    assert cli.main([command]) == 0
    output = capsys.readouterr().out
    assert "--model ID" in output and "anaconda --console models" in output and "press Enter" not in output
    catalog.assert_called_once_with()


def test_explicit_text_listing_exits_even_in_a_terminal(catalog, monkeypatch, capsys):
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(terminal, "interactive_console", Mock(side_effect=AssertionError("unexpected prompt")))
    assert cli.main(["models", "--format", "text"]) == 0
    assert "press Enter" not in capsys.readouterr().out
    catalog.assert_called_once_with()


def test_startup_and_help_do_not_query_catalog(catalog, monkeypatch):
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(sys, "stdin", io.StringIO("/ajuda\n/sair\n"))
    assert terminal.session() == 0
    catalog.assert_not_called()
