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

    initial, ready, cleared, rendered = (asyncio.Event() for _ in range(4))
    initial_frames, typed_frames, empty_frames = [], [], []
    stage = "initial"

    with create_pipe_input() as pipe, io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors="replace") as stream:
        output = Vt100_Output(stream, lambda: Size(rows=24, columns=width))
        ui = console_ui._ConsoleUI({}, input=pipe, output=output)
        app = ui._session.app

        async def sample_after_ticks():
            await asyncio.sleep(4 * motion.INTERVAL)
            rendered.clear()
            app.invalidate()
            await rendered.wait()

        async def drive():
            nonlocal stage
            try:
                async with asyncio.timeout(10):
                    await initial.wait()
                    await sample_after_ticks()
                    stage = "typing"
                    pipe.send_text(QUESTION)
                    await ready.wait()
                    if motion_setting:
                        await sample_after_ticks()
                    stage = "clearing"
                    pipe.send_text(clear)
                    await cleared.wait()
                    await sample_after_ticks()
                    stage = "submitting"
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
            visible = "".join(screen.data_buffer[cursor.y][x].char for x in range(start, cursor.x))
            if not text and stage == "initial":
                initial_frames.append((prefix, cursor.x))
                initial.set()
            elif text and stage == "typing":
                typed_frames.append((text, prefix, cursor.x, visible))
                poses = {pose for value, pose, _, _ in typed_frames if value == QUESTION}
                if text == QUESTION and (motion_setting or len(poses) >= 3):
                    ready.set()
            elif not text and stage == "clearing":
                empty_frames.append((prefix, cursor.x))
                cleared.set()
            rendered.set()

        app.after_render += observe
        app.pre_run_callables.append(lambda: app.create_background_task(drive()))
        submitted = ui.read("loja", ".", "modelo")

    assert submitted == QUESTION
    assert initial_frames and typed_frames and empty_frames
    assert all(visible == text for text, _, _, visible in typed_frames)
    assert len({column - get_cwidth(text) for text, _, column, _ in typed_frames}) == 1, "animation moved the cursor"
    assert all(column < width for _, _, column, _ in typed_frames)
    assert typed_frames[0][2] - get_cwidth(typed_frames[0][0]) == empty_frames[0][1]
    assert {column for _, column in initial_frames} == {column for _, column in empty_frames}
    return (
        {prefix for prefix, _ in initial_frames},
        {prefix for _, prefix, _, _ in typed_frames},
        {prefix for prefix, _ in empty_frames},
    )


def _assert_snake(prefix, encoding):
    if encoding == "utf-8":
        assert sum("\u2580" <= char <= "\u259f" for char in prefix) >= 2, prefix
        assert not any(char in prefix for char in "◢◣▼╲╱"), prefix
    else:
        assert any(char in prefix for char in "oO"), prefix
        assert not any(bird in prefix for bird in ("('v')", "\\'v'/", "-'v'-", "/'v'\\", "(v)", "\\v/", "-v-", "/v\\")), prefix


@pytest.mark.parametrize(("clear", "width", "encoding", "rest"), [
    ("\x15", 80, "utf-8", "◢•▼•◣"),
    ("\x03", 24, "utf-8", "◢▼◣"),
    ("\x03", 80, "ascii", "('v')"),
])
def test_snake_moves_while_typing_and_crow_returns_after_erasing(monkeypatch, clear, width, encoding, rest):
    initial, typed, empty = _prompt_frames(monkeypatch, clear=clear, width=width, encoding=encoding)
    assert len(typed) >= 3, typed
    for prefix in typed:
        _assert_snake(prefix, encoding)
    assert initial == empty and len(empty) == 1
    assert rest in next(iter(empty)), "the crow did not return after erasing"


@pytest.mark.parametrize("motion_setting", ["ANACONDA_REDUCED_MOTION", "ANACONDA_NO_ANIMATION", "CI"])
@pytest.mark.parametrize(("encoding", "rest"), [("utf-8", "◢•▼•◣"), ("ascii", "('v')")])
def test_snake_stays_still_when_motion_is_disabled(monkeypatch, motion_setting, encoding, rest):
    initial, typed, empty = _prompt_frames(monkeypatch, motion_setting=motion_setting, encoding=encoding)
    assert len(typed) == 1
    _assert_snake(next(iter(typed)), encoding)
    assert initial == empty and len(empty) == 1
    assert rest in next(iter(empty))
