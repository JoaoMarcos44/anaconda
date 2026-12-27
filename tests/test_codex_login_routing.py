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
    assert "/effort" in out and "reasoning" in out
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
    assert "anaconda effort" in out and "--effort" not in out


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


@pytest.mark.parametrize("command", ["/login sign-in", "/login device"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_successful_login_keeps_current_effort_and_clears_catalog(command, effort, clients, monkeypatch, tmp_path, capsys):
    from anaconda_harness import console_preferences, i18n

    state = terminal.Session(provider="codex", model="gpt-6.3-astra", effort=effort,
                             skill="code-review", blue=True, data_dir=tmp_path)
    state.inline_choices = True
    state.model_ids = (state.model,)
    state.model_efforts[state.model] = (effort,)
    load = Mock(side_effect=AssertionError("login should keep the current selection without reading preferences"))
    monkeypatch.setattr(console_preferences, "load", load)
    with i18n.using("en"):
        state.execute(command)
    assert (state.provider, state.model, state.effort, state.skill, state.blue) == (
        "codex", "gpt-6.3-astra", effort, "code-review", True,
    )
    assert not state.model_ids and not state.model_efforts
    if effort == "persistent":
        output = capsys.readouterr().out
        assert "persistent" in output and "24 hours" in output
    load.assert_not_called()


@pytest.mark.parametrize("failure", [ProviderError("authentication_rejected", "Synthetic failure."), KeyboardInterrupt()])
def test_failed_explicit_login_still_clears_effort_and_catalog(failure, clients):
    login, _, _, _ = clients
    login.side_effect = failure
    state = terminal.Session(provider="codex", model="gpt-6.3-astra", effort="persistent")
    state.model_ids = (state.model,)
    state.model_efforts[state.model] = ("persistent",)

    with pytest.raises(type(failure)):
        state.execute("/login sign-in", interactive=False)
    assert state.model == "gpt-6.3-astra" and state.effort is None
    assert not state.model_ids and not state.model_efforts


@pytest.mark.parametrize("provider,command", [("codex", "/login"), ("claude-code", "/login codex")])
def test_status_does_not_read_saved_preferences(provider, command, clients, monkeypatch):
    from anaconda_harness import console_preferences

    load = Mock(side_effect=AssertionError("status must not read preferences"))
    monkeypatch.setattr(console_preferences, "load", load)
    state = terminal.Session(provider=provider)
    state.inline_choices = True
    state.execute(command)
    load.assert_not_called()


def test_successful_login_keeps_explicit_auto_without_reading_preferences(clients, monkeypatch):
    from anaconda_harness import console_preferences

    load = Mock(side_effect=AssertionError("login must not override explicit auto"))
    monkeypatch.setattr(console_preferences, "load", load)
    state = terminal.Session(provider="codex", model="gpt-6.3-astra", effort=None)
    state.inline_choices = True
    state.execute("/login sign-in")
    assert state.effort is None
    load.assert_not_called()


def test_login_does_not_restore_effort_for_a_different_model(clients):
    login, _, _, _ = clients
    state = terminal.Session(provider="codex", model="gpt-6.3-astra", effort="persistent")
    login.side_effect = lambda: setattr(state, "model", "gpt-6.2-astra")
    state.execute("/login sign-in")
    assert state.model == "gpt-6.2-astra" and state.effort is None


def test_login_from_another_provider_does_not_read_preferences(clients, monkeypatch):
    from anaconda_harness import console_preferences

    load = Mock(side_effect=AssertionError("login for another provider must not read preferences"))
    monkeypatch.setattr(console_preferences, "load", load)
    state = terminal.Session(provider="claude-code", model="claude-sonnet-4-6", skill="code-review")
    state.inline_choices = True
    state.execute("/login sign-in")
    assert (state.provider, state.model, state.skill) == ("claude-code", "claude-sonnet-4-6", "code-review")
    load.assert_not_called()


@pytest.mark.parametrize("failure", ["status", "status-error", "login", "cancel"])
@pytest.mark.parametrize("success", ["status", "login"])
def test_tui_recovers_effort_after_failed_authentication(failure, success, clients, monkeypatch, capsys):
    from anaconda_harness import console_preferences, i18n

    login, status, _, _ = clients
    state = terminal.Session(provider="codex", model="gpt-6.3-astra", effort="persistent")
    state.inline_choices = True
    state.model_ids = (state.model,)
    state.model_efforts[state.model] = ("persistent",)
    load = Mock(side_effect=AssertionError("login must not read preferences"))
    save = Mock(side_effect=AssertionError("login must not save preferences"))
    monkeypatch.setattr(console_preferences, "load", load)
    monkeypatch.setattr(console_preferences, "save_model", save)

    if failure == "status":
        status.return_value = False
        with pytest.raises(ValueError):
            state.execute("/login", interactive=False)
    elif failure == "status-error":
        status.side_effect = ProviderError("authentication_rejected", "Synthetic failure.")
        with pytest.raises(ProviderError):
            state.execute("/login", interactive=False)
    else:
        login.side_effect = (KeyboardInterrupt() if failure == "cancel"
                             else ProviderError("authentication_rejected", "Synthetic failure."))
        with pytest.raises(KeyboardInterrupt if failure == "cancel" else ProviderError):
            state.execute("/login sign-in", interactive=False)
    assert state.effort is None and not state.model_ids and not state.model_efforts

    status.side_effect = None
    status.return_value = True
    login.side_effect = None
    with i18n.using("en"):
        state.execute("/login" if success == "status" else "/login device")
    assert state.effort == "persistent"
    assert "24 hours" in capsys.readouterr().out
    load.assert_not_called()
    save.assert_not_called()


def test_repeated_failed_logins_keep_the_pending_effort(clients):
    login, status, _, _ = clients
    state = terminal.Session(model="gpt-6.3-astra", effort="high")
    state.inline_choices = True
    status.return_value = False
    with pytest.raises(ValueError):
        state.execute("/login", interactive=False)
    login.side_effect = ProviderError("authentication_rejected", "Synthetic failure.")
    with pytest.raises(ProviderError):
        state.execute("/login sign-in", interactive=False)
    assert state.effort is None
    login.side_effect = None
    state.execute("/login sign-in")
    assert state.effort == "high"


def test_cancelled_interactive_login_recovers_without_a_new_selection(clients):
    login, _, _, _ = clients
    state = terminal.Session(model="gpt-6.3-astra", effort="high")
    state.inline_choices = True
    login.side_effect = KeyboardInterrupt
    state.execute("/login sign-in")
    assert state.effort is None
    login.side_effect = None
    state.execute("/login sign-in")
    assert state.effort == "high"


def test_cancelled_choice_keeps_pending_effort(clients):
    from anaconda_harness.choice_ui import Picker

    _, status, _, _ = clients
    state = terminal.Session(model="gpt-6.3-astra", effort="high")
    state.inline_choices = True
    status.return_value = False
    with pytest.raises(ValueError):
        state.execute("/login", interactive=False)
    state.picker = Picker("effort", "Choose effort", "", ("auto", "high"), ("", ""), None, state.model)
    state.execute("")
    state.execute("/login sign-in")
    assert state.effort == "high"


@pytest.mark.parametrize("one_shot,inline", [(True, True), (False, False)])
def test_non_tui_login_does_not_recover_an_earlier_effort(one_shot, inline, clients):
    _, status, _, _ = clients
    state = terminal.Session(model="gpt-6.3-astra", effort="high", one_shot=one_shot)
    state.inline_choices = inline
    status.return_value = False
    with pytest.raises(ValueError):
        state.execute("/login", interactive=False)
    state.execute("/login sign-in")
    assert state.effort is None


@pytest.mark.parametrize("choice,expected", [
    ("/effort auto", None), ("/effort low", "low"), ("/model gpt-6.3-astra", None),
])
def test_confirmed_selection_supersedes_failed_login_effort(choice, expected, clients, monkeypatch):
    from anaconda_harness import console_preferences

    _, status, _, _ = clients
    state = terminal.Session(model="gpt-6.3-astra", effort="high")
    state.inline_choices = True
    monkeypatch.setattr(console_preferences, "save_model", Mock())
    status.return_value = False
    with pytest.raises(ValueError):
        state.execute("/login", interactive=False)
    state.execute(choice)
    state.execute("/login sign-in")
    assert state.effort == expected


def test_provider_switch_discards_failed_login_effort(clients, monkeypatch):
    from anaconda_harness import console_preferences

    _, status, _, _ = clients
    state = terminal.Session(model="gpt-6.3-astra", effort="high")
    state.inline_choices = True
    remembered = {"model": "gpt-6.3-astra", "effort": None}
    monkeypatch.setattr(console_preferences, "load", Mock(side_effect=lambda _path, provider: remembered if provider == "codex" else {}))
    status.return_value = False
    with pytest.raises(ValueError):
        state.execute("/login", interactive=False)
    state.execute("/provider claude-code")
    state.execute("/provider codex")
    state.execute("/login sign-in")
    assert state.model == "gpt-6.3-astra" and state.effort is None


@pytest.mark.parametrize("models,expected", [
    (["gpt-6.3-astra"], "high"),
    (["gpt-6.2-astra", "gpt-6.3-astra"], None),
])
def test_resume_preserves_pending_effort_only_for_compatible_models(models, expected, clients, monkeypatch):
    from anaconda_harness import terminal_dispatch

    _, status, _, _ = clients
    state = terminal.Session(model="gpt-6.3-astra", effort="high")
    state.inline_choices = True
    status.return_value = False
    with pytest.raises(ValueError):
        state.execute("/login", interactive=False)
    records = [{"scope": ".", "model": model, "budget_tokens": 32000, "audit_id": None,
                "provider": "codex", "blue": False, "skill": None, "use_sources": False, "stale": False}
               for model in models]
    monkeypatch.setattr(terminal_dispatch, "resume", Mock(side_effect=records))
    for _ in models:
        state.execute("/resume")
    state.execute("/login sign-in")
    assert state.model == "gpt-6.3-astra" and state.effort == expected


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
