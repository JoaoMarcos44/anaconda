"""Exercise the opening animation with a real prompt_toolkit terminal output."""

import io
import re
import sys

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, theme


_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_NARROW_COLUMNS = 20


def _play_after_resize(monkeypatch, *, interrupt_after=None):
    columns = [80]
    stream = io.StringIO()
    output = Vt100_Output(stream, lambda: Size(rows=24, columns=columns[0]), term="xterm")
    pauses = 0

    def advance(_interval):
        nonlocal pauses
        pauses += 1
        if pauses == 1:
            assert stream.getvalue(), "the opening must start before the resize"
            columns[0] = _NARROW_COLUMNS
        if pauses == interrupt_after:
            raise KeyboardInterrupt

    monkeypatch.setattr(console_ui.time, "sleep", advance)
    with create_pipe_input() as pipe:
        console = console_ui._ConsoleUI({}, input=pipe, output=output)
        console._play_intro(theme.Mode(rich=True, color=True, unicode=True, width=80))

    # Each carriage return and erase clears the preceding frame before repainting.
    prefix, *frames = stream.getvalue().split("\r\x1b[K")
    assert not _ESCAPE.sub("", prefix)  # PromptSession sets initial cursor visibility.
    assert len(frames) >= 3
    visible = [_ESCAPE.sub("", frame) for frame in frames]
    assert all("\n" not in frame and "\r" not in frame for frame in visible)
    return visible, pauses


def test_opening_frames_leave_the_last_column_free_after_resize(monkeypatch):
    frames, _ = _play_after_resize(monkeypatch)

    widths = [get_cwidth(frame) for frame in frames[1:]]
    assert all(width < _NARROW_COLUMNS for width in widths), widths


def test_interrupted_opening_clears_and_fits_the_final_line_after_resize(monkeypatch):
    frames, pauses = _play_after_resize(monkeypatch, interrupt_after=3)

    assert pauses == 3
    assert frames[-1], "the cleanup must leave a static line"
    assert get_cwidth(frames[-1]) < _NARROW_COLUMNS


def test_welcome_reflows_the_content_below_the_rule_when_the_window_shrinks(monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    stream = Terminal()
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setenv("TERM", "xterm-256color")
    for name in ("CI", "ANACONDA_REDUCED_MOTION", "ANACONDA_NO_ANIMATION"):
        monkeypatch.delenv(name, raising=False)

    size = Size(rows=30, columns=80)
    output = Vt100_Output(stream, lambda: size, term="xterm")

    def resize(_interval):
        nonlocal size
        size = Size(rows=16, columns=32)

    monkeypatch.setattr(console_ui.time, "sleep", resize)
    with create_pipe_input() as pipe:
        console = console_ui._ConsoleUI({}, input=pipe, output=output)
        console.welcome("projetos/loja", ".", "modelo")

    assert size.columns == 32
    final = _ESCAPE.sub("", stream.getvalue().rsplit("\r\x1b[K", 1)[-1])
    lines = final.splitlines()
    assert lines[0] == "─" * 31 and "loja" in final
    assert all(get_cwidth(line) <= size.columns for line in lines), lines
    assert len(lines) + 1 + 6 <= size.rows  # title above the rule, then room for the prompt
