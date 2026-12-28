"""The welcome makes model and reasoning selection discoverable exactly once."""
import io
import sys

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import claude_code, codex, codex_models, console_ui, i18n, terminal, theme


MODEL = "gpt-6.3-astra"
LONG_MODEL = "gpt-6.3-codex-extra-long-2026-advanced-variant"
ORIGINAL_ACTIONS = ("/login sign-in", "/analyze", "/skill", "/help")


class TerminalText(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("The welcome must not query or contact a provider")

    monkeypatch.setattr(terminal.Conversation, "ask", forbidden)
    monkeypatch.setattr(codex_models, "catalog", forbidden)
    monkeypatch.setattr(codex, "complete", forbidden)
    monkeypatch.setattr(codex, "capture", forbidden)
    monkeypatch.setattr(codex, "logged_in", forbidden)
    monkeypatch.setattr(codex, "login_chatgpt", forbidden)
    monkeypatch.setattr(claude_code, "complete", forbidden)
    monkeypatch.setattr(claude_code, "authentication_status", forbidden)
    monkeypatch.setattr(claude_code, "_capture", forbidden)


def assert_single_effort_with_purpose(lines, language):
    shortcut = i18n.usage("/effort")
    matches = [line for line in lines if shortcut in line]
    assert len(matches) == 1 and "\n" not in matches[0]
    assert matches[0].count(shortcut) == 1
    label = matches[0].casefold()
    assert "model" in label
    assert ("reason" if language == "en" else "racioc") in label
    return matches[0]


def welcome(monkeypatch, *, width, model=MODEL, provider="codex", effort=None):
    output = DummyOutput()
    output.get_size = lambda: Size(rows=24, columns=width)
    monkeypatch.setattr(console_ui.motion, "intro_allowed", lambda _: False)
    monkeypatch.setattr(console_ui.motion, "reduced_motion", lambda: False)
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        drawn = []
        monkeypatch.setattr(ui, "_print", lambda parts, **kwargs: drawn.extend(parts))
        ui.welcome("shop", ".", model, provider=provider, effort=effort)
    lines = "".join(text for _, text in drawn).splitlines()
    assert all(theme.cells(line) <= width for line in lines)
    assert len(lines) + 6 <= 24
    return lines


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_plain_interactive_welcome_offers_effort_only_for_codex(monkeypatch, tmp_path, language, provider):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    stdin, stdout = TerminalText("/exit\n"), TerminalText()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    assert stdin.isatty() and stdout.isatty()
    opened = []

    def open_console(commands):
        console = console_ui.interactive_console(commands)
        opened.append(console)
        return console

    monkeypatch.setattr(terminal, "interactive_console", open_console)
    profile = tmp_path / "profile"
    model = MODEL if provider == "codex" else "claude-sonnet-4-6"
    with i18n.using(language):
        assert terminal.session(data_dir=profile, provider=provider, model=model) == 0
        lines = stdout.getvalue().splitlines()
        if provider == "codex":
            assert_single_effort_with_purpose(lines, language)
        else:
            assert i18n.usage("/effort") not in "\n".join(lines)
    assert opened == [None]
    assert not profile.exists()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("model", [MODEL, LONG_MODEL], ids=["standard-id", "long-id"])
def test_compact_codex_welcome_explains_effort_once(monkeypatch, language, model):
    with i18n.using(language):
        lines = welcome(monkeypatch, width=40, model=model)
        assert_single_effort_with_purpose(lines, language)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [35, 36, 37])
def test_compact_effort_does_not_hide_other_action_descriptions(monkeypatch, language, width):
    with i18n.using(language):
        lines = welcome(monkeypatch, width=width)
        for command in (*ORIGINAL_ACTIONS, "/effort"):
            label = i18n.usage(command)
            action, = (line.strip() for line in lines if line.strip().startswith(label))
            assert action.removeprefix(label).strip(), (width, language, lines)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [80, 100])
def test_wide_welcome_keeps_model_shortcut_and_four_existing_actions(monkeypatch, language, width):
    with i18n.using(language):
        lines = welcome(monkeypatch, width=width)
        model_line = assert_single_effort_with_purpose(lines, language)
        assert MODEL in model_line
        heading = i18n.tr("Get started")
        start = next(index for index, line in enumerate(lines) if heading in line)
        actions = [line.strip() for line in lines[start + 1:] if line.strip().startswith("/")]
        assert len(actions) == len(ORIGINAL_ACTIONS)
        assert all(line.startswith(i18n.usage(command)) for line, command in zip(actions, ORIGINAL_ACTIONS))


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("model", [MODEL, LONG_MODEL], ids=["standard-id", "long-id"])
def test_explicit_effort_is_not_duplicated_at_40_columns(monkeypatch, language, model):
    with i18n.using(language):
        lines = welcome(monkeypatch, width=40, model=model, effort="high")
        assert "\n".join(lines).count(i18n.usage("/effort")) == 1


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [40, 80])
def test_claude_welcome_never_offers_codex_effort(monkeypatch, language, width):
    with i18n.using(language):
        lines = welcome(monkeypatch, width=width, model="claude-sonnet-4-6", provider="claude-code")
        assert i18n.usage("/effort") not in "\n".join(lines)
