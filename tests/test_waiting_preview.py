"""The temporary code preview shares the waiting indicator's terminal lifecycle."""
import io
import threading

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import motion, theme


class Screen:
    def __init__(self, columns=50, rows=24):
        self.columns, self.rows = columns, rows
        self.lines = [""]
        self.row = 0
        self.cursor_visible = True

    def get_size(self):
        return Size(rows=self.rows, columns=self.columns)

    def write(self, text):
        for char in text:
            if char == "\r":
                continue
            if char == "\n":
                assert theme.cells(self.lines[self.row]) < self.columns
                self.row += 1
                if self.row == len(self.lines):
                    self.lines.append("")
            else:
                self.lines[self.row] += char

    write_raw = write

    def erase_end_of_line(self):
        self.lines[self.row] = ""

    def cursor_up(self, amount):
        self.row = max(0, self.row - amount)

    def hide_cursor(self):
        self.cursor_visible = False

    def show_cursor(self):
        self.cursor_visible = True

    def flush(self):
        assert theme.cells(self.lines[self.row]) < self.columns

    def visible(self):
        return [line for line in self.lines if line]


def waiting(screen, *, color=False):
    return motion.Waiting("Working", output=screen, m=theme.Mode(rich=True, color=color), delay=60)


def draft(*parts):
    return [("class:muted", "Draft: test.py\n"), *parts]


def test_preview_is_visible_immediately_and_erased_on_exit():
    screen = Screen()
    with waiting(screen) as progress:
        progress.preview(draft(("class:diff.add", "+ one\n+ two\n")))
        visible = screen.visible()
        assert len(visible) == 4
        assert visible[0] == "Draft: test.py"
        assert visible[1:3] == ["+ one", "+ two"]
        assert "Working" in visible[-1]
    assert screen.visible() == [] and screen.cursor_visible
    assert progress._preview == []


def test_the_spinner_does_not_repaint_unchanged_code(monkeypatch):
    screen = Screen()
    writes = []
    write = screen.write
    monkeypatch.setattr(screen, "write", lambda text: (writes.append(text), write(text)))
    with waiting(screen) as progress:
        progress.preview(draft(("class:diff.add", "+ first\n")))
        progress.tick()
        progress.tick()
        assert "".join(writes).count("+ first") == 1
        assert "+ first" in screen.visible()
        progress.preview(draft(("class:diff.add", "+ second\n")))
        assert "+ second" in screen.visible() and "+ first" not in screen.visible()
    assert screen.visible() == []


def test_header_can_span_styled_fragments():
    screen = Screen()
    with waiting(screen) as progress:
        progress.preview([("class:muted", "Draft "), ("class:label", "file.py\n"),
                          ("class:diff.add", "+ code\n")])
        assert screen.visible()[:2] == ["Draft file.py", "+ code"]


@pytest.mark.parametrize("rows, columns", [(24, 80), (5, 12), (3, 6), (2, 20), (24, 1)])
def test_preview_uses_available_height_and_terminal_cell_width(rows, columns):
    screen = Screen(columns, rows)
    parts = draft(*[("class:diff.add", f"+ {index} 界界long\n") for index in range(12)])
    with waiting(screen) as progress:
        progress.preview(parts)
        visible = screen.visible()
        assert len(visible) <= min(rows, 9)
        assert all(theme.cells(line) < columns for line in visible)
        if rows >= 3 and columns > 1:
            assert visible[0].startswith("Draft" if columns > 6 else "Draf")
            assert any("11" in line or (columns < 5 and "+" in line) for line in visible)
            assert not any("+ 0 " in line for line in visible)
        else:
            assert not any(line.startswith("+") for line in visible)
    assert screen.visible() == []


def test_snapshot_replacement_empty_preview_pause_and_resize():
    screen = Screen()
    parts = draft(("class:diff.add", "+ old\n+ remains\n"))
    with waiting(screen) as progress:
        progress.preview(parts)
        parts[:] = draft(("class:diff.add", "+ changed outside\n"))
        progress.tick()
        assert any("old" in line for line in screen.visible())
        with progress.paused():
            assert screen.visible() == []
            progress.preview(draft(("class:diff.add", "+ new\n")))
            assert screen.visible() == []
        screen.columns, screen.rows = 10, 3
        progress.tick()
        assert len(screen.visible()) <= 3
        assert any("+ new" in line for line in screen.visible())
        assert not any("old" in line for line in screen.visible())
        progress.preview([])
        assert not any("+ new" in line for line in screen.visible())
    assert screen.visible() == []


def test_ctrl_c_erases_the_entire_preview_and_restores_cursor():
    screen = Screen()
    with pytest.raises(KeyboardInterrupt), waiting(screen) as progress:
        progress.preview(draft(("class:diff.add", "+ first\n+ second\n")))
        raise KeyboardInterrupt
    assert screen.visible() == [] and screen.cursor_visible


def test_plain_output_does_not_emit_preview():
    stream = io.StringIO()
    with motion.Waiting("Working", stream=stream) as progress:
        progress.preview(draft(("class:diff.add", "+ code\n")))
    assert stream.getvalue() == ""


def test_reduced_motion_updates_preview_without_waiting_for_animation(monkeypatch):
    monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1")
    screen = Screen()
    with waiting(screen) as progress:
        progress.preview(draft(("class:diff.add", "+ first\n")))
        assert any("+ first" in line for line in screen.visible())
        progress.preview(draft(("class:diff.del", "- second\n")))
        assert any("- second" in line for line in screen.visible())
        assert not any("+ first" in line for line in screen.visible())


def test_reduced_motion_redraws_a_still_preview_after_resize(monkeypatch):
    monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1")
    screen = Screen()
    progress = motion.Waiting("Working", output=screen, m=theme.Mode(rich=True), delay=0, interval=0.01)
    resized = threading.Event()
    original = progress.tick

    def observe():
        original()
        if screen.columns == 9:
            resized.set()

    monkeypatch.setattr(progress, "tick", observe)
    with progress:
        progress.preview(draft(("class:diff.add", "+ wider code\n")))
        screen.columns, screen.rows = 9, 4
        assert resized.wait(2)
        assert all(theme.cells(line) < 9 for line in screen.visible())
        assert any(line.startswith("+ ") for line in screen.visible())
    assert screen.visible() == []


def test_preview_preserves_diff_styles_and_uses_theme_palette(monkeypatch):
    buffer = io.StringIO()
    output = Vt100_Output(buffer, lambda: Size(rows=24, columns=80))
    progress = waiting(output, color=True)
    seen, original = [], progress._write

    def record(fragments):
        seen.extend(fragments)
        original(fragments)

    monkeypatch.setattr(progress, "_write", record)
    with progress:
        progress.preview(draft(("class:diff.add", "+ addition\n"), ("class:diff.del", "- removal\n")))
    assert ("class:muted", "Draft: test.py") in seen
    assert ("class:diff.add", "+ addition") in seen
    assert ("class:diff.del", "- removal") in seen
    assert "\x1b[" in buffer.getvalue()


def test_preview_output_failure_does_not_escape_or_block_cleanup(monkeypatch):
    screen = Screen()
    progress = waiting(screen)
    with progress:
        monkeypatch.setattr(screen, "write", lambda _: (_ for _ in ()).throw(OSError("disconnected")))
        progress.preview(draft(("class:diff.add", "+ code\n")))
    assert screen.cursor_visible


def test_concurrent_preview_updates_and_exit_complete():
    screen = Screen()
    progress = waiting(screen)
    with progress:
        workers = [threading.Thread(target=progress.preview, args=(draft(("class:diff.add", f"+ {n}\n")),))
                   for n in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=2)
            assert not worker.is_alive()
        assert sum(line.startswith("+") for line in screen.visible()) == 1
    assert screen.visible() == []
