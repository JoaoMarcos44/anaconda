"""Picker keyboard guidance stays visible when a terminal does not answer CPR."""
import io

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, i18n, terminal
from tests.test_console_choices import catalog, session  # noqa: F401 - synthetic fixtures


def open_picker(session, kind):
    session.inline_choices = True
    session.skill = "code-review"
    if kind == "skill":
        session.execute("/skill")
    else:
        session.execute("/effort")
        if kind == "effort":
            session.execute("2")
    return session.picker


def capture_picker(session, picker, *, width=40, height=16, action="capture", language="en"):
    """Capture real screens; a deadline ends the prompt if a redraw or key is lost."""
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=height, columns=width), enable_cpr=False)
    frames, timers = [], []
    with i18n.using(language), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)

        def stop(app):
            if not app.is_done:
                app.exit(result="timeout")

        def observe(app):
            if app.is_done:
                return
            try:
                screen = app.renderer.last_rendered_screen
                if screen is None:
                    frames.append(None)
                    app.exit(result="no screen")
                    return
                window = app.layout.current_window
                info = window.render_info
                cursor = screen.get_cursor_position(window)
                rows = tuple("".join(screen.data_buffer[y][x].char for x in range(width))
                             for y in range(screen.height))
                frames.append((rows, screen.height, cursor.y, bool(info and info.window_height),
                               app.renderer.height_is_known))
                if len(frames) == 1 and action != "capture":
                    timers.append(app.loop.call_later(3, stop, app))
                    if action == "known":
                        app.renderer.report_absolute_cursor_row(1)
                        app.invalidate()
                    elif action == "later":
                        app.current_buffer.document = Document(str(len(picker.values)))
                        app.invalidate()
                    else:
                        source.send_text("\x7f" if action == "back" else "hi\x7f\r")
                elif action in {"capture", "known", "later"}:
                    app.exit(result="captured")
            except BaseException as exc:
                if not app.is_done:
                    app.exit(exception=exc)

        ui._session.app.after_render += observe
        try:
            result = ui.read("work", ".", session.model, effort=session.effort, skill=session.skill,
                             model_ids=session.model_ids, model_efforts=session.model_efforts, picker=picker)
        finally:
            for timer in timers:
                timer.cancel()
            ui._session.app.after_render -= observe
    return result, frames


def assert_real_screen(frame, *, width, height, title):
    assert frame is not None, "prompt_toolkit did not render a screen"
    rows, screen_height, cursor_y, editor_visible, _ = frame
    text = "\n".join(rows)
    assert text.strip() and any(choice.casefold() in text.casefold() for choice in title)
    assert 0 < screen_height <= height and 0 <= cursor_y < screen_height
    assert editor_visible and all(len(row) >= width for row in rows)
    return text


@pytest.mark.parametrize("kind,title", [
    ("skill", ("Review skills", "Skills")),
    ("effort-model", ("Choose a model", "Model")),
    ("effort", ("Choose effort", "Effort")),
])
def test_picker_keys_are_visible_without_cpr(session, catalog, kind, title):
    picker = open_picker(session, kind)
    result, frames = capture_picker(session, picker)
    assert result == "captured" and len(frames) == 1
    text = assert_real_screen(frames[0], width=40, height=16, title=title)
    assert not frames[0][4]
    assert "Esc" in text and "Enter" in text


@pytest.mark.parametrize("kind,title", [
    ("skill", ("Review skills", "Skills")),
    ("effort-model", ("Choose a model", "Model")),
    ("effort", ("Choose effort", "Effort")),
])
def test_known_height_moves_keys_to_toolbar_without_duplication(session, catalog, kind, title):
    picker = open_picker(session, kind)
    result, frames = capture_picker(session, picker, action="known")
    assert result == "captured" and len(frames) == 2
    before = assert_real_screen(frames[0], width=40, height=16, title=title)
    after = assert_real_screen(frames[1], width=40, height=16, title=title)
    assert not frames[0][4] and frames[1][4]
    assert before.split().count("Esc") == after.split().count("Esc") == 1
    assert "Enter" in before and "Enter" in after


@pytest.mark.parametrize("action,expected", [("back", "back"), ("edit", "h")])
def test_effort_backspace_returns_only_when_input_is_empty(session, catalog, action, expected):
    picker = open_picker(session, "effort")
    result, frames = capture_picker(session, picker, action=action)
    assert frames
    text = assert_real_screen(frames[0], width=40, height=16, title=("Choose effort", "Effort"))
    assert "Backspace" in text or "⌫" in text
    assert result == expected


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width,height", [(23, 9), (34, 11), (63, 16), (64, 16), (65, 16), (72, 19)])
def test_effort_keys_fit_translated_controls_before_and_after_cpr(session, catalog, language, width, height):
    with i18n.using(language):
        picker = open_picker(session, "effort")
        result, frames = capture_picker(session, picker, action="known", width=width, height=height,
                                        language=language)
    assert result == "captured" and len(frames) == 2
    for rows, size, cursor, editor, _ in frames:
        assert editor and 0 <= cursor < size <= height
        bars = [row.split() for row in rows if "Esc" in row.split()]
        assert len(bars) == 1, rows
        bar, = bars
        assert bar.count("Backspace") == bar.count("Esc") == bar.count("N+Enter") == 1, rows
        assert "gpt-6.3-astra" in "\n".join(rows)


@pytest.mark.parametrize("height", [15, 16])
def test_skill_later_page_keeps_focus_context_and_input_visible(session, catalog, height):
    picker = open_picker(session, "skill")
    result, frames = capture_picker(session, picker, height=height, action="later")
    assert result == "captured" and len(frames) == 2
    text = assert_real_screen(frames[-1], width=40, height=height, title=("Review skills", "Skills"))
    assert not frames[-1][4]
    assert any("13." in row and picker.values[-1] in row for row in frames[-1][0])
    assert session.model in text and session.effort in text
    assert "Esc" in text and "Enter" in text
