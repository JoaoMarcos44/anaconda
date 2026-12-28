"""A saved effort remains visible when a refreshed catalog no longer lists it."""
from contextlib import nullcontext
import re
import socket
import subprocess
from unittest.mock import Mock

import pytest

from anaconda_harness import (
    cli, codex, codex_models, console_hints, console_preferences, console_ui, i18n, motion, terminal, theme,
)


MODEL = "gpt-6.3-astra"
OTHER = "gpt-6.2-astra"
SKILL = "code-review"
HISTORY = [("Earlier question", "Earlier answer")]


@pytest.fixture
def run_console(tmp_path, monkeypatch, capsys):
    """Start the actual CLI with a local profile and a controlled input stream."""
    profile = tmp_path / "profile"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(cli, "_attended", lambda: False)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(terminal.moved_profile, "offer", lambda _: True)
    monkeypatch.setattr(motion, "Waiting", lambda *args, **kwargs: nullcontext())

    blocked = Mock(side_effect=AssertionError("unexpected provider, process, network, or repository access"))
    for name in ("logged_in", "login_chatgpt", "verified_binary", "executable", "complete"):
        monkeypatch.setattr(codex, name, blocked)
    monkeypatch.setattr(codex_models, "capture", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(terminal, "repository_root", blocked)
    monkeypatch.setattr(terminal, "repository_state", blocked)

    session_class = terminal.Session
    monkeypatch.setattr(session_class, "ask", blocked)
    sessions = []

    def make_session(**kwargs):
        state = session_class(**kwargs)
        sessions.append(state)
        return state

    monkeypatch.setattr(terminal, "Session", make_session)

    def run(*, effort, language, inline, width, height, commands, available=False):
        console_preferences.save_model(profile, "codex", MODEL, effort)
        console_preferences.save_skill(profile, "codex", SKILL)
        levels = ["low", "medium", effort] if available else ["low", "medium"]
        catalog = Mock(return_value={"models": [
            {"id": MODEL, "reasoning_efforts": levels, "default_reasoning_effort": "low"},
            {"id": OTHER, "reasoning_efforts": ["low", "medium"], "default_reasoning_effort": "low"},
        ]})
        monkeypatch.setattr(codex_models, "catalog", catalog)
        monkeypatch.setenv("COLUMNS", str(width))
        monkeypatch.setenv("LINES", str(height))
        answers = iter(commands)
        snapshots = []

        def read(*args, **kwargs):
            state = sessions[-1]
            if not snapshots:
                state.chat.history = HISTORY.copy()
                state.chat.binding = (state.chat_settings(), None)
            picker = state.picker
            screen = capsys.readouterr().out
            if inline and picker is not None:
                assert kwargs["picker"] is picker
                mode = theme.Mode(rich=True, color=False, unicode=False, width=width - 4)
                screen = "".join(text for _, text in console_hints.picker_lines(
                    picker, "", mode, width - 4, height, framed=True))
            snapshots.append({
                "picker": picker,
                "screen": screen,
                "settings": (state.model, state.effort, state.skill),
                "saved": console_preferences.load(profile, "codex"),
                "history": state.chat.history.copy(),
                "binding": state.chat.binding,
            })
            return next(answers)

        monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
        if inline:
            ui = Mock(inline_choices=True)
            ui.read.side_effect = read
            monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
        else:
            monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
            monkeypatch.setattr(terminal.prompt_privacy, "read_line", read)

        with i18n.using(language):
            assert cli.main(["--console", "--ledger-dir", str(profile)]) == 0
        assert len(snapshots) == len(commands)
        catalog.assert_called()
        blocked.assert_not_called()
        return snapshots

    return run


def has_active_row(screen, level):
    row = re.compile(rf"^\s*\*\s*\d+\.\s*{re.escape(level)}\b", re.IGNORECASE)
    return any(row.search(line) for line in screen.splitlines())


def has_option_row(screen, level):
    row = re.compile(rf"^\s*[*\u25b8>]?\s*\d+\.\s*{re.escape(level)}\b", re.IGNORECASE)
    return any(row.search(line) for line in screen.splitlines())


def assert_missing_warning(snapshot, effort, warning, *, inline, width, height):
    picker, screen = snapshot["picker"], snapshot["screen"]
    assert picker.kind == "effort" and picker.model == MODEL
    assert effort not in picker.values and "auto" in picker.values and "low" in picker.values
    assert not has_option_row(screen, effort), screen
    assert has_option_row(screen, "auto"), screen
    assert not has_active_row(screen, "auto"), screen
    normalized = " ".join(screen.casefold().split())
    assert re.search(rf"\b{re.escape(effort)}\b", normalized), screen
    assert re.search(rf"\b{warning}\b", normalized), screen
    assert re.search(rf"(?:{re.escape(effort)}.{{0,60}}{warning}|{warning}.{{0,60}}{re.escape(effort)})",
                     normalized), screen
    if inline:
        *lines, prompt_inset = screen.split("\n")
        assert prompt_inset == console_hints.frame_inset(width - 4)
        assert len(lines) <= height - 5, screen
        assert all(theme.cells(line) <= width - 4 for line in lines), screen


@pytest.mark.parametrize("inline,width,height,language,effort,warning", [
    pytest.param(True, 24, 10, "en", "high", "unlisted", id="24x10-en-high"),
    pytest.param(True, 24, 10, "pt", "persistent", "ausente", id="24x10-pt-persistent"),
    pytest.param(True, 40, 14, "en", "persistent", "unlisted", id="40x14-en-persistent"),
    pytest.param(True, 40, 14, "pt", "high", "ausente", id="40x14-pt-high"),
    pytest.param(True, 96, 24, "en", "high", "unlisted", id="96x24-en-high"),
    pytest.param(True, 96, 24, "pt", "persistent", "ausente", id="96x24-pt-persistent"),
    pytest.param(False, 96, 24, "en", "persistent", "unlisted", id="line-en-persistent"),
    pytest.param(False, 96, 24, "pt", "high", "ausente", id="line-pt-high"),
])
def test_unlisted_saved_effort_survives_cancel_until_replaced(
        run_console, inline, width, height, language, effort, warning):
    commands = ["/effort", "1", "", "/effort", "1", "low", "/effort", "1", "", "/exit"]
    snapshots = run_console(effort=effort, language=language, inline=inline, width=width, height=height,
                            commands=commands)
    original = {"model": MODEL, "effort": effort, "skill": SKILL}
    replacement = {**original, "effort": "low"}
    binding = snapshots[0]["binding"]
    for snapshot in snapshots[:6]:
        assert snapshot["settings"] == (MODEL, effort, SKILL)
        assert snapshot["saved"] == original
        assert snapshot["history"] == HISTORY and snapshot["binding"] == binding
    assert snapshots[3]["picker"] is None
    for index in (2, 5):
        assert_missing_warning(snapshots[index], effort, warning, inline=inline, width=width, height=height)
    for snapshot in snapshots[6:]:
        assert snapshot["settings"] == (MODEL, "low", SKILL)
        assert snapshot["saved"] == replacement
        assert snapshot["history"] == HISTORY and snapshot["binding"] == binding
    confirmed = snapshots[8]
    assert confirmed["picker"].kind == "effort" and "low" in confirmed["picker"].values
    assert has_active_row(confirmed["screen"], "low"), confirmed["screen"]
    assert warning not in confirmed["screen"].casefold(), confirmed["screen"]


@pytest.mark.parametrize("inline,language,effort,warning", [
    (True, "en", "high", "unlisted"),
    (False, "pt", "persistent", "ausente"),
])
def test_listed_effort_is_marked_without_a_missing_warning(run_console, inline, language, effort, warning):
    snapshots = run_console(effort=effort, language=language, inline=inline, width=96, height=24,
                            commands=["/effort", "1", "", "/exit"], available=True)
    selected = snapshots[2]
    assert selected["picker"].kind == "effort" and effort in selected["picker"].values
    assert has_active_row(selected["screen"], effort), selected["screen"]
    assert warning not in selected["screen"].casefold(), selected["screen"]
    for snapshot in snapshots:
        assert snapshot["settings"] == (MODEL, effort, SKILL)
        assert snapshot["saved"] == {"model": MODEL, "effort": effort, "skill": SKILL}
        assert snapshot["history"] == HISTORY and snapshot["binding"] == snapshots[0]["binding"]


@pytest.mark.parametrize("inline,language,effort,warning", [
    (False, "en", "high", "unlisted"),
    (True, "pt", "persistent", "ausente"),
])
def test_other_models_menu_does_not_inherit_the_missing_warning(run_console, inline, language, effort, warning):
    snapshots = run_console(effort=effort, language=language, inline=inline, width=96, height=24,
                            commands=["/effort", "2", "", "/exit"])
    other = snapshots[2]
    assert other["picker"].kind == "effort" and other["picker"].model == OTHER
    assert warning not in other["screen"].casefold(), other["screen"]
    assert not has_active_row(other["screen"], effort), other["screen"]
    for snapshot in snapshots:
        assert snapshot["settings"] == (MODEL, effort, SKILL)
        assert snapshot["saved"] == {"model": MODEL, "effort": effort, "skill": SKILL}
        assert snapshot["history"] == HISTORY and snapshot["binding"] == snapshots[0]["binding"]
    assert snapshots[3]["picker"] is None


@pytest.mark.parametrize("language,word", [("en", "Unlisted"), ("pt", "Ausente")])
@pytest.mark.parametrize("levels", [[], ["low", "medium", "high"]])
def test_pending_effort_missing_from_direct_model_picker_is_not_confirmed(
        tmp_path, monkeypatch, language, word, levels):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile", model=MODEL, effort="persistent")
    state.inline_choices = True
    state.failed_codex_login("codex", MODEL, "persistent")
    monkeypatch.setattr(motion, "Waiting", lambda *args: nullcontext())
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": [
        {"id": MODEL, "reasoning_efforts": levels},
    ]})
    blocked = Mock(side_effect=AssertionError("displaying choices cannot start a request or save preferences"))
    monkeypatch.setattr(state, "ask", blocked)
    monkeypatch.setattr(console_preferences, "save_model", blocked)

    with i18n.using(language):
        state.execute(f"/effort {MODEL}")
        assert state.picker.values == ("auto", *levels)
        assert state.picker.current == "persistent"
        for columns, rows in [(80, 24), (23, 10), (40, 14), (80, 24)]:
            mode = theme.Mode(rich=True, color=True, unicode=True, width=columns)
            for typed in ("", "1", "auto", "invalid"):
                parts = console_hints.picker_lines(state.picker, typed, mode, columns - 4, rows, framed=True)
                screen = "".join(text for _, text in parts)
                warnings = [text for style, text in parts if style == "class:warn"]
                assert len(warnings) == 1, screen
                assert word.casefold() in warnings[0].casefold() and "persistent" in warnings[0], screen
                assert screen.count("persistent") == screen.count(MODEL) == 1, screen
                assert screen.count("\n") <= rows - 5
                assert all(theme.cells(line) <= columns - 4 for line in screen.splitlines()), screen
        state.execute("")
    assert state.picker is None and state.effort is None and state.pending_codex_effort == "persistent"
    assert not state.data_dir.exists()
    blocked.assert_not_called()
