"""The skill picker warns before discarding compacted chat context."""
import threading
from unittest.mock import Mock

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import console_hints, console_preferences, console_ui, i18n, terminal, theme
from anaconda_harness.conversation import Prompt
from anaconda_harness.review import SKILLS


@pytest.fixture
def isolated_session(tmp_path, monkeypatch):
    saved = Mock()
    monkeypatch.setattr(console_preferences, "save_skill", saved)
    monkeypatch.setattr(console_preferences, "save_model", Mock(side_effect=AssertionError("unexpected model save")))
    monkeypatch.setattr(console_preferences, "load", Mock(side_effect=AssertionError("unexpected profile read")))
    submitted = Mock(side_effect=AssertionError("unexpected provider call"))
    monkeypatch.setattr(Prompt, "submit", submitted)
    monkeypatch.setattr(console_ui.motion, "reduced_motion", lambda: True)
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile", model="gpt-small", skill="code-review")
    state.inline_choices = True
    state.ask = Mock(side_effect=AssertionError("unexpected question"))
    state.chat.binding = (state.chat_settings(), None)
    state.chat.approved = True
    state.chat.last_usage = {"input_tokens": 7}
    yield state, saved
    state.ask.assert_not_called()
    submitted.assert_not_called()
    assert not state.data_dir.exists()


def _context(state, kind):
    if kind != "empty":
        state.chat.history.append(("Question", "Answer. " * 120))
    if kind == "excerpts":
        state.execute("/compact keep 0")
        assert not state.chat.history and state.chat.excerpts


def _snapshot(state):
    chat = state.chat
    return (state.skill, state.model, state.effort, tuple(chat.history), chat.excerpts,
            chat.binding, chat.approved, chat.last_usage)


@pytest.mark.parametrize("kind", ["empty", "history", "excerpts"])
@pytest.mark.parametrize("width", [40, 80])
@pytest.mark.parametrize("language, warning, empty_guide", [
    ("en", "Changing focus starts a new chat.", "Set a focus for chat and reviews."),
    ("pt", "Trocar o foco abre um novo chat.", "Foco para conversas e revisões."),
])
def test_inline_skill_warning_tracks_all_chat_context(isolated_session, kind, width, language, warning, empty_guide):
    state, saved = isolated_session
    _context(state, kind)
    before = _snapshot(state)
    with i18n.using(language):
        state.execute("/skill")
        mode = theme.Mode(rich=True, color=False, unicode=False, width=width)
        parts = console_hints.picker_lines(state.picker, "", mode, width, 24)
        lines = "".join(text for _, text in parts).splitlines()
    assert all(theme.cells(line) <= width for line in lines)
    assert (empty_guide if kind == "empty" else warning) in " ".join(" ".join(lines).split())
    assert _snapshot(state) == before
    saved.assert_not_called()


@pytest.mark.parametrize("kind", ["history", "excerpts"])
@pytest.mark.parametrize("cancel", ["\x1b", "\x03"], ids=["escape", "ctrl-c"])
def test_navigation_then_cancel_preserves_focus_and_context(isolated_session, kind, cancel):
    state, saved = isolated_session
    _context(state, kind)
    before = _snapshot(state)
    state.execute("/skill")
    output = DummyOutput()
    output.get_size = lambda: Size(rows=24, columns=80)
    observed = []
    timed_out = threading.Event()
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._session.app.ttimeoutlen = 0.05

        def cancel_after_navigation(app):
            text = ui._session.default_buffer.text
            if not app.is_done and text and not observed:
                observed.append((text, _snapshot(state)))
                source.send_text(cancel)

        def unblock():
            timed_out.set()
            source.send_text("\x03")

        ui._session.app.after_render += cancel_after_navigation
        watchdog = threading.Timer(5, unblock)
        watchdog.start()
        try:
            source.send_text("\x1b[B")
            line = ui.read(str(state.repo), state.scope, state.model, picker=state.picker, skill=state.skill)
        finally:
            watchdog.cancel()
            watchdog.join()
            ui._session.app.after_render -= cancel_after_navigation
    assert not timed_out.is_set()
    assert observed == [(str(tuple(SKILLS).index("code-review") + 2), before)]
    assert line == "" and _snapshot(state) == before
    state.execute(line)
    assert state.picker is None and _snapshot(state) == before
    saved.assert_not_called()


@pytest.mark.parametrize("focus", ["code-review", "regression-review"], ids=["same", "different"])
def test_confirmed_focus_preserves_or_restarts_compacted_chat(isolated_session, focus, capsys):
    state, saved = isolated_session
    _context(state, "excerpts")
    before = _snapshot(state)
    with i18n.using("en"):
        state.execute("/skill")
        assert _snapshot(state) == before
        saved.assert_not_called()
        capsys.readouterr()
        state.execute(str(tuple(SKILLS).index(focus) + 1))
        output = capsys.readouterr().out
    assert state.picker is None and state.skill == focus
    saved.assert_called_once_with(state.data_dir, state.provider, focus)
    if focus == "code-review":
        assert _snapshot(state) == before
        assert "A new chat started" not in output
    else:
        assert not state.chat.history and not state.chat.excerpts
        assert state.chat.binding is None and not state.chat.approved and state.chat.last_usage is None
        assert "A new chat started" in output
