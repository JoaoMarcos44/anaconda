"""Shortcuts can share a narrow frame without wasting space on padding."""
from io import StringIO

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints, console_ui, i18n, terminal
from tests.test_console_choices import _prompt_timeout


def text(fragments):
    return "".join(value for _, value in fragments)


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("unicode", [False, True])
@pytest.mark.parametrize("rows", [6, 7, 8, 9, 10, 11, 20])
def test_help_shows_every_shortcut_that_fits_in_priority_order(language, unicode, rows):
    with i18n.using(language):
        actions = [
            ("Tab", "Complete or cycle matches", "Complete"),
            ("\u2191\u2193" if unicode else "Up/Down", "History"),
            ("Ctrl+C", "Clear the line or cancel", "Clear line"),
            ("Ctrl+L", "Clear screen, keep chat", "Clear screen"),
            ("Ctrl+D", "Exit on an empty line"),
        ]
        for width in range(1, 52):
            available = width - len(console_hints.frame_inset(width))
            expected = []
            for key, *labels in actions:
                for label in labels:
                    instruction = f"{key} {i18n.tr(label)}"
                    if get_cwidth(instruction) <= available:
                        expected.append(instruction)
                        break
            lines = text(console_hints.quick_help_lines(width, rows, unicode=unicode)).splitlines()
            assert all(get_cwidth(line) <= width for line in lines)
            actual = [" ".join(line.split()) for line in lines[1:] if line.strip()]
            assert actual == expected[:rows - 6], (rows, width, lines)


@pytest.mark.parametrize("language", ["en", "pt"])
def test_f1_in_eighteen_columns_preserves_the_draft_during_resize(language):
    size = Size(rows=12, columns=18)
    with i18n.using(language), create_pipe_input() as pipe, _prompt_timeout(pipe):
        output = Vt100_Output(StringIO(), lambda: size)
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        frames = []

        def observe(_):
            nonlocal size
            if i18n.usage("/help keys") not in text(ui._message()):
                return
            for size in (Size(12, 18), Size(7, 18), Size(20, 80), Size(12, 18)):
                lines = text(ui._message()).splitlines()
                buffer = ui._session.default_buffer
                frames.append((size, lines, buffer.text, buffer.cursor_position))

        ui._session.app.key_processor.after_key_press += observe
        pipe.send_text("/helX\x1b[D\x1bOP\rp\x1b[C\x7f\r")
        assert ui.read("repo", ".", "model") == "/help"
        assert len(frames) == 4
        assert frames[0] == frames[-1]
        for size, lines, draft, cursor in frames:
            assert (draft, cursor) == ("/helX", 4)
            assert i18n.usage("/help keys") in lines[0]
            assert all(get_cwidth(line) <= size.columns - 4 for line in lines)
            assert "Tab" in lines[1] and i18n.tr("Complete") in lines[1]
            assert (i18n.tr("History") in "\n".join(lines)) == (size.rows >= 8)
