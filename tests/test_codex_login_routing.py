"""Exercise login routing without starting a provider process or accessing an account."""
import io
import sys
from unittest.mock import Mock

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import claude_code, cli, codex, console_ui, terminal
from anaconda_harness.commands import COMMANDS
from anaconda_harness.review import ProviderError


@pytest.fixture
def clients(monkeypatch):
    login = Mock(return_value=None)
    codex_status = Mock(return_value=True)
    claude_status = Mock(return_value={"logged_in": False})
    ask = Mock(side_effect=AssertionError("login was sent to the model"))
    monkeypatch.setattr(codex, "login_chatgpt", login, raising=False)
    monkeypatch.setattr(codex, "logged_in", codex_status)
    monkeypatch.setattr(claude_code, "authentication_status", claude_status)
    monkeypatch.setattr(terminal.Session, "ask", ask)
    monkeypatch.setattr(cli.Conversation, "ask", ask)
    return login, codex_status, claude_status, ask


@pytest.mark.parametrize("command", ["/login entrar", "/login sign-in", "/login codex entrar", "codex login"])
@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_console_explicit_login_always_targets_codex(command, provider, clients, capsys):
    login, codex_status, claude_status, ask = clients
    state = terminal.Session(provider=provider)

    state.execute(command)

    login.assert_called_once_with()
    codex_status.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()
    out = capsys.readouterr().out.casefold()
    assert "codex" in out and "/models" in out
    if provider == "claude-code":
        assert "/provider codex" in out


@pytest.mark.parametrize("args", [
    ["codex", "login"],
    ["login", "sign-in"],
    ["login", "codex", "entrar"],
    ["/login", "entrar"],
    ["/login", "codex", "entrar"],
    ["--provider", "claude-code", "codex", "login"],
    ["--provider", "claude-code", "/login", "entrar"],
])
def test_one_shot_explicit_login_routes_to_codex(args, clients, capsys):
    login, codex_status, claude_status, ask = clients

    assert cli.main(args) == 0

    login.assert_called_once_with()
    codex_status.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()
    out = capsys.readouterr().out.casefold()
    assert "codex" in out and "anaconda --console models" in out


def test_device_login_routes_locally_from_shell_and_console(clients):
    login, codex_status, claude_status, ask = clients

    for verb in ("device", "dispositivo"):
        assert cli.main(["--provider", "claude-code", "login", verb]) == 0
        login.assert_called_once_with(device=True)
        login.reset_mock()
    terminal.Session(provider="claude-code").execute("/login codex dispositivo")
    login.assert_called_once_with(device=True)
    codex_status.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()


@pytest.mark.parametrize(("provider", "command", "expected"), [
    ("codex", "/login", "codex"),
    ("claude-code", "/login", "claude-code"),
    ("claude-code", "/login codex", "codex"),
    ("codex", "/login claude-code", "claude-code"),
    ("claude-code", "codex login status", "codex"),
])
def test_diagnostics_do_not_start_login_and_offer_next_step(provider, command, expected, clients, capsys):
    login, codex_status, claude_status, ask = clients

    terminal.Session(provider=provider).execute(command)

    login.assert_not_called()
    ask.assert_not_called()
    output = capsys.readouterr().out.casefold()
    if expected == "codex":
        codex_status.assert_called_once_with()
        claude_status.assert_not_called()
        assert "/login sign-in" in output or "anaconda codex login" in output
        assert "/models" in output
    else:
        claude_status.assert_called_once_with()
        codex_status.assert_not_called()
        assert "claude auth login" in output


def test_failed_codex_diagnostic_offers_explicit_login(clients, capsys):
    login, codex_status, claude_status, ask = clients
    codex_status.return_value = False

    with pytest.raises(ValueError, match=r"/login sign-in") as error:
        terminal.Session(provider="codex").execute("/login")
    assert "/login device" in str(error.value)

    assert cli.main(["codex", "login", "status"]) == 1
    message = capsys.readouterr().err
    assert "anaconda codex login" in message and "anaconda login device" in message

    login.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()


@pytest.mark.parametrize("command", [
    "/login sair",
    "/login codex sair",
    "/login claude-code entrar",
    "/login codex --with-api-key",
    "codex login --with-api-key",
    "codex login --issuer-base-url example.invalid",
    "codex login status extra",
    "codex logout",
])
def test_invalid_console_login_is_rejected_without_asking_model(command, clients):
    login, codex_status, claude_status, ask = clients

    with pytest.raises(ValueError):
        terminal.Session(provider="claude-code").execute(command)

    login.assert_not_called()
    codex_status.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()


@pytest.mark.parametrize("args", [
    ["codex", "login", "invalid"],
    ["login", "codex", "sair"],
    ["codex", "login", "--with-api-key"],
    ["codex", "login", "--issuer-base-url", "example.invalid"],
    ["codex", "login", "--", "--with-api-key"],
    ["codex", "logout"],
])
def test_invalid_one_shot_login_is_rejected_without_asking_model(args, clients):
    login, codex_status, claude_status, ask = clients

    try:
        result = cli.main(args)
    except SystemExit as exc:
        result = exc.code
    assert result != 0
    login.assert_not_called()
    codex_status.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()


def test_codex_prose_remains_a_question(clients):
    login, codex_status, claude_status, ask = clients
    ask.side_effect = None

    terminal.Session().execute("Codex explique este erro")

    ask.assert_called_once_with("Codex explique este erro")
    login.assert_not_called()
    codex_status.assert_not_called()
    claude_status.assert_not_called()


def test_interactive_session_keeps_invalid_login_local_and_can_then_login(clients, monkeypatch, capsys):
    login, codex_status, claude_status, ask = clients
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("codex login --with-api-key\n/login entrar\n/sair\n"))

    assert terminal.session(provider="claude-code") == 0

    login.assert_called_once_with()
    codex_status.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()
    output = capsys.readouterr().out.casefold()
    assert "anaconda:" in output and "codex" in output


def test_failed_login_does_not_report_success(clients, capsys):
    login, _, _, ask = clients
    login.side_effect = ProviderError("authentication_rejected", "Falha sintética.")

    assert cli.main(["codex", "login"]) == 1

    output = capsys.readouterr()
    assert "Falha sintética" in output.err
    assert "confirmed" not in output.out.casefold()
    ask.assert_not_called()


def test_cancelled_browser_login_returns_to_the_console(clients, monkeypatch, capsys):
    login, status, _, ask = clients
    login.side_effect = KeyboardInterrupt
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("/login entrar\n/login\n/sair\n"))
    assert terminal.session(provider="codex") == 0
    assert "Login cancelled." in capsys.readouterr().out
    status.assert_called_once_with()
    ask.assert_not_called()


@pytest.mark.parametrize("visual", [False, True])
def test_welcome_offers_chatgpt_login_without_authenticating(visual, clients, monkeypatch, capsys):
    login, status, claude_status, ask = clients
    if visual:
        with create_pipe_input() as pipe:
            console = console_ui._ConsoleUI(
                {name: desc for name, (_, desc) in COMMANDS.items()}, input=pipe, output=DummyOutput()
            )
            fragments = []
            monkeypatch.setattr(console, "_print", lambda text: fragments.extend(text))
            monkeypatch.setattr(console, "read", lambda *args, **kwargs: "/sair")
            monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
            assert terminal.session() == 0
        welcome = "".join(fragment[1] for fragment in fragments)
    else:
        monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
        monkeypatch.setattr(sys, "stdin", io.StringIO("/sair\n"))
        assert terminal.session() == 0
        welcome = capsys.readouterr().out

    login_line = next((line for line in welcome.splitlines() if "/login sign-in" in line), "")
    assert "chatgpt" in login_line.casefold() and "codex" in login_line.casefold()
    assert welcome.index("/login sign-in") < welcome.index("/help")
    login.assert_not_called()
    status.assert_not_called()
    claude_status.assert_not_called()
    ask.assert_not_called()


def test_login_help_and_completions_explain_explicit_action(capsys):
    terminal.Session().execute("/ajuda login")
    help_text = capsys.readouterr().out.casefold()
    assert "entrar" in help_text and "codex" in help_text and "claude-code" in help_text

    completer = console_ui._ConsoleCompleter({name: desc for name, (_, desc) in COMMANDS.items()})
    def completions(text):
        return [item.text for item in completer.get_completions(
            Document(text=text), CompleteEvent(completion_requested=True)
        )]

    assert {"entrar", "codex", "claude-code"} <= set(completions("/login "))
    assert "entrar" in completions("/login codex ")
    assert "dispositivo" in completions("/login codex ")
    assert "login" in completions("codex ")
    assert "status" in completions("codex login ")
