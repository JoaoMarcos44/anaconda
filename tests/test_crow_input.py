"""Observe prompt animation through the real input buffer and VT100 screen."""

import asyncio
import io

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, motion


QUESTION = "Qual o preço?"


def _prompt_frames(monkeypatch, *, width=80, encoding="utf-8", motion_setting=None, clear="\x15"):
    for name in ("ANACONDA_REDUCED_MOTION", "ANACONDA_NO_ANIMATION", "CI"):
        monkeypatch.delenv(name, raising=False)
    if motion_setting:
        monkeypatch.setenv(motion_setting, "1")

    ready, cleared = asyncio.Event(), asyncio.Event()
    typed_frames, empty_frames = [], []
    clearing = False

    with create_pipe_input() as pipe, io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors="replace") as stream:
        output = Vt100_Output(stream, lambda: Size(rows=24, columns=width))
        ui = console_ui._ConsoleUI({}, input=pipe, output=output)
        app = ui._session.app

        async def drive():
            nonlocal clearing
            try:
                async with asyncio.timeout(5):
                    pipe.send_text(QUESTION)
                    await ready.wait()
                    if motion_setting:
                        await asyncio.sleep(4 * motion.INTERVAL)
                    clearing = True
                    pipe.send_text(clear)
                    await cleared.wait()
                    await asyncio.sleep(3 * motion.INTERVAL)
                    pipe.send_text(QUESTION + "\r")
            except Exception as exc:
                app.exit(exception=exc)

        def observe(app):
            screen = app.renderer.last_rendered_screen
            if app.is_done or screen is None:
                return
            text = app.current_buffer.text
            cursor = screen.get_cursor_position(app.layout.current_window)
            start = cursor.x - get_cwidth(text[:app.current_buffer.cursor_position])
            prefix = "".join(screen.data_buffer[cursor.y][x].char for x in range(start))
            if text == QUESTION and not clearing:
                typed_frames.append((prefix, cursor.x))
                if motion_setting or len({pose for pose, _ in typed_frames}) >= 3:
                    ready.set()
            elif not text and clearing:
                empty_frames.append((prefix, cursor.x))
                cleared.set()

        app.after_render += observe
        app.pre_run_callables.append(lambda: app.create_background_task(drive()))
        submitted = ui.read("loja", ".", "modelo")

    assert submitted == QUESTION
    assert typed_frames and empty_frames
    assert len({column for _, column in typed_frames}) == 1, "animation moved the cursor"
    assert typed_frames[0][1] - get_cwidth(QUESTION) == empty_frames[0][1]
    return {prefix for prefix, _ in typed_frames}, {prefix for prefix, _ in empty_frames}


@pytest.mark.parametrize(("clear", "width", "encoding", "rest", "poses"), [
    ("\x15", 80, "utf-8", "◢•▼•◣", ("╲•▼•╱", "─•▼•─", "╱•▼•╲")),
    ("\x03", 24, "utf-8", "◢▼◣", ("╲▼╱", "─▼─", "╱▼╲")),
    ("\x03", 80, "ascii", "('v')", ("\\'v'/", "-'v'-", "/'v'\\")),
])
def test_crow_flaps_while_typing_and_stops_after_erasing(monkeypatch, clear, width, encoding, rest, poses):
    typed, empty = _prompt_frames(monkeypatch, clear=clear, width=width, encoding=encoding)
    for pose in poses:
        assert any(pose in prefix for prefix in typed), typed
    assert all(rest in prefix for prefix in empty), "prompt kept animating after erasing"


@pytest.mark.parametrize("motion_setting", ["ANACONDA_REDUCED_MOTION", "ANACONDA_NO_ANIMATION", "CI"])
def test_crow_stays_still_when_motion_is_disabled(monkeypatch, motion_setting):
    typed, empty = _prompt_frames(monkeypatch, motion_setting=motion_setting)
    assert typed == empty and len(typed) == 1
    assert "◢•▼•◣" in next(iter(typed))
