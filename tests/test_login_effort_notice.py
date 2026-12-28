"""Initial login should report a persistent effort warning exactly once."""
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, codex_models, console_preferences, console_ui, i18n, model_ui, terminal, theme


MODEL = "gpt-6.3-astra"


@pytest.fixture
def startup(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(terminal, "repository_root", lambda _: None)
    monkeypatch.setattr(terminal, "repository_state", lambda _: "none")
    offer = Mock(return_value=True)
    monkeypatch.setattr(terminal.moved_profile, "offer", offer)

    login = Mock()
    status = Mock(return_value=True)
    blocked = Mock(side_effect=AssertionError("unexpected real client or provider call"))
    monkeypatch.setattr(codex, "login_chatgpt", login)
    monkeypatch.setattr(codex, "logged_in", status)
    for name in ("verified_binary", "executable", "complete"):
        monkeypatch.setattr(codex, name, blocked)
    monkeypatch.setattr(codex_models, "catalog", blocked)
    monkeypatch.setattr(terminal.Session, "ask", blocked)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)

    initial = Mock(wraps=terminal._initial_command)
    monkeypatch.setattr(terminal, "_initial_command", initial)

    def run(command, *, mode, source, effort):
        monkeypatch.setattr(theme, "_is_tty", lambda _: mode == "inline")
        monkeypatch.setenv("TERM", "xterm" if mode == "inline" else "dumb")
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setenv("COLUMNS", "120")
        saved_effort = effort if source == "saved" else ("high" if effort == "persistent" else "persistent")
        console_preferences.save_model(profile, "codex", MODEL, saved_effort)
        options = []
        if source == "explicit":
            options = ["--model", MODEL, "--effort", effort]
        elif source == "explicit-effort":
            options = ["--effort", effort]

        console = Mock(inline_choices=True) if mode == "inline" else None
        if console is not None:
            console.read.return_value = "/exit"
        line_input = Mock(return_value="/exit")
        monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
        monkeypatch.setattr(terminal.prompt_privacy, "read_line", line_input)

        with i18n.using("en"):
            result = cli.main(["--console", "--ledger-dir", str(profile), *options, *command])
        assert result == 0
        initial.assert_called_once()
        state = initial.call_args.args[0]
        assert (state.provider, state.model, state.effort) == ("codex", MODEL, effort)
        assert console_preferences.load(profile, "codex") == {"model": MODEL, "effort": saved_effort}
        offer.assert_called_once_with(profile)
        if console is None:
            line_input.assert_called_once()
        else:
            line_input.assert_not_called()
            console.read.assert_called_once()
        blocked.assert_not_called()
        return login, status

    return run


def assert_warning_count(output, count):
    text = " ".join(output.split())
    notice = " ".join(model_ui.PERSISTENT_NOTE.split())
    assert "24 hours" in notice and "tokens" in notice
    assert text.count(notice) == count, text
    assert text.count("24 hours") == count, text


@pytest.mark.parametrize("mode", ["inline", "line"])
@pytest.mark.parametrize("source", ["saved", "explicit", "explicit-effort"])
@pytest.mark.parametrize("verb", ["sign-in", "device"])
def test_initial_successful_login_shows_one_persistent_warning(startup, capsys, mode, source, verb):
    login, status = startup(("login", verb), mode=mode, source=source, effort="persistent")
    assert_warning_count(capsys.readouterr().out, 1)
    if verb == "device":
        login.assert_called_once_with(device=True)
    else:
        login.assert_called_once_with()
    status.assert_not_called()


@pytest.mark.parametrize("command,device", [
    (("codex", "login"), False),
    (("/login", "codex", "entrar"), False),
    (("/login", "codex", "dispositivo"), True),
    (("login", "DEVICE"), True),
])
def test_initial_login_aliases_report_the_retained_effort_once(startup, capsys, command, device):
    login, status = startup(command, mode="inline", source="saved", effort="persistent")
    output = capsys.readouterr().out
    assert_warning_count(output, 1)
    assert output.count("Requested effort") == 1
    login.assert_called_once_with(**({"device": True} if device else {}))
    status.assert_not_called()


@pytest.mark.parametrize("mode", ["inline", "line"])
@pytest.mark.parametrize("source", ["saved", "explicit"])
@pytest.mark.parametrize("command", [("login",), ("codex", "login", "status")])
def test_initial_login_status_keeps_one_persistent_warning(startup, capsys, mode, source, command):
    login, status = startup(command, mode=mode, source=source, effort="persistent")
    assert_warning_count(capsys.readouterr().out, 1)
    login.assert_not_called()
    status.assert_called_once_with()


@pytest.mark.parametrize("mode", ["inline", "line"])
@pytest.mark.parametrize("source", ["saved", "explicit"])
@pytest.mark.parametrize("command", [("login", "sign-in"), ("login", "device"), ("login",)])
def test_initial_login_with_high_effort_has_no_persistent_warning(startup, capsys, mode, source, command):
    login, status = startup(command, mode=mode, source=source, effort="high")
    output = capsys.readouterr().out
    assert_warning_count(output, 0)
    assert "high" in output
    if len(command) == 1:
        login.assert_not_called()
        status.assert_called_once_with()
    else:
        status.assert_not_called()
        if command[-1] == "device":
            login.assert_called_once_with(device=True)
        else:
            login.assert_called_once_with()
