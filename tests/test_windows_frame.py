"""A ConPTY height change can scroll the frame independently of the cursor."""
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from prompt_toolkit.utils import Event

from anaconda_harness import windows_frame


def position(rows, y, *, width=22, x=0, left=0, top=0):
    return SimpleNamespace(
        srWindow=SimpleNamespace(Left=left, Top=top, Right=width, Bottom=rows - 1),
        dwCursorPosition=SimpleNamespace(X=x, Y=y),
    )


def app_with_frame(monkeypatch, *, rows=12, height=7, top=5, width=22):
    cursor = SimpleNamespace(y=height - 3)
    corners = {0: SimpleNamespace(char="\u250c"), width - 1: SimpleNamespace(char="\u2510")}
    bottom = {0: SimpleNamespace(char="\u2514"), width - 1: SimpleNamespace(char="\u2518")}
    screen = SimpleNamespace(get_cursor_position=lambda _: cursor, height=height,
                             data_buffer={0: corners, height - 2: bottom})
    output = Mock()
    output.get_win32_screen_buffer_info.return_value = position(rows, top + cursor.y, width=width)
    app = SimpleNamespace(output=output, is_done=False, layout=SimpleNamespace(current_window=object()),
                          renderer=SimpleNamespace(last_rendered_screen=screen))
    app.on_reset = Event(app)
    app.after_render = Event(app)
    app.before_render = Event(app)
    matches = Mock(return_value=True)
    monkeypatch.setattr(windows_frame, "_edge_reader", lambda _: matches)
    windows_frame.watch_frame(app)
    return app, matches


def actions(app):
    return [entry for entry in app.output.mock_calls if entry[0] != "get_win32_screen_buffer_info"]


@pytest.mark.parametrize("rows,height,top,now,y,up", [
    (12, 7, 5, 10, 5, 2),  # The terminal moved the frame up two rows.
    (12, 9, 1, 9, 1, 1),   # Two blank rows below the previous prompt.
    (12, 10, 1, 9, 1, 1),  # The title is still on screen, the top border has scrolled off.
    (8, 7, 1, 7, 1, 1),
])
def test_repair_moves_only_over_the_verified_frame(monkeypatch, rows, height, top, now, y, up):
    app, matches = app_with_frame(monkeypatch, rows=rows, height=height, top=top)
    if height == 9:
        app.renderer.last_rendered_screen.height = 11  # The toolbar still ends at row 9.
    app.after_render.fire()
    app.renderer.last_rendered_screen = None  # prompt_toolkit erased and reset its renderer
    app.output.get_win32_screen_buffer_info.return_value = position(now, y)
    app.before_render.fire()
    app.before_render.fire()  # One old frame cannot authorize a second correction.
    assert actions(app) == [call.cursor_up(up), call.erase_down(), call.flush()]
    start = y - up
    expected = []
    for line in range(start, y):
        if line == now - height:
            expected.extend((call(0, line, "\u250c"), call(21, line, "\u2510"), call(11, line, "\u2500")))
        else:
            expected.extend((call(0, line, "\u2502"), call(21, line, "\u2502")))
    assert matches.call_args_list == expected


@pytest.mark.parametrize("mismatch", range(5))
def test_any_missing_border_cell_prevents_erasing(monkeypatch, mismatch):
    app, matches = app_with_frame(monkeypatch)
    matches.side_effect = [True] * mismatch + [False]
    app.after_render.fire()
    app.renderer.last_rendered_screen = None
    app.output.get_win32_screen_buffer_info.return_value = position(10, 5)
    app.before_render.fire()
    assert matches.call_count == mismatch + 1
    assert not actions(app)


@pytest.mark.parametrize("where", [
    position(10, 3), position(10, 2), position(10, 6), position(14, 7),
    position(10, 5, width=21), position(10, 5, width=23), position(10, 5, x=1),
    position(10, 5, top=1), position(10, 5, left=1), position(3, 1), position(12, 6),
])
def test_uncertain_geometry_does_not_even_read_the_border(monkeypatch, where):
    app, matches = app_with_frame(monkeypatch)
    app.after_render.fire()
    app.renderer.last_rendered_screen = None
    app.output.get_win32_screen_buffer_info.return_value = where
    app.before_render.fire()
    matches.assert_not_called()
    assert not actions(app)


@pytest.mark.parametrize("event", ["done", "reset", "unframed", "redraw", "finished", "inaccessible"])
def test_frame_state_never_crosses_sessions_or_ordinary_redraws(monkeypatch, event):
    app, matches = app_with_frame(monkeypatch)
    if event == "done":
        app.is_done = True
    if event == "unframed":
        app.renderer.last_rendered_screen.data_buffer.clear()
    if event == "inaccessible":
        app.output.get_win32_screen_buffer_info.side_effect = OSError
    app.after_render.fire()
    if event == "reset":
        app.on_reset.fire()
    if event != "redraw":
        app.renderer.last_rendered_screen = None
    app.is_done = event == "finished"
    app.output.get_win32_screen_buffer_info.side_effect = None
    app.output.get_win32_screen_buffer_info.return_value = position(10, 5)
    app.before_render.fire()
    matches.assert_not_called()
    assert not actions(app)


@pytest.mark.parametrize("change", ["unreadable", "move", "resize"])
def test_a_race_or_write_only_console_keeps_the_normal_redraw(monkeypatch, change):
    app, matches = app_with_frame(monkeypatch)
    app.after_render.fire()
    app.renderer.last_rendered_screen = None
    if change == "unreadable":
        matches.side_effect = PermissionError
    second = position(10, 4) if change == "move" else position(9, 5)
    app.output.get_win32_screen_buffer_info.side_effect = [position(10, 5), second]
    app.before_render.fire()
    assert matches.called and not actions(app)


def test_outputs_without_native_coordinates_are_untouched():
    windows_frame.watch_frame(SimpleNamespace(output=object()))


@pytest.mark.parametrize("event", ["hidden", "cropped", "short", "footer", "scrolled", "unfocused"])
def test_only_a_complete_preceding_frame_can_be_reclaimed(monkeypatch, event):
    app, matches = app_with_frame(monkeypatch)
    screen = app.renderer.last_rendered_screen
    if event == "hidden":
        app.renderer.last_rendered_screen = None
    elif event == "cropped":
        screen.height = 13
    elif event == "short":
        screen.height = 3
    elif event == "footer":
        del screen.data_buffer[5][21]
    elif event == "scrolled":
        app.output.get_win32_screen_buffer_info.return_value = position(12, 9, top=1)
    else:
        screen.get_cursor_position = lambda _: SimpleNamespace(y=0)
    app.after_render.fire()
    app.renderer.last_rendered_screen = None
    app.output.get_win32_screen_buffer_info.return_value = position(10, 5)
    app.before_render.fire()
    matches.assert_not_called()
    assert not actions(app)
