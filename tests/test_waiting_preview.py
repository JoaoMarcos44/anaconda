"""The temporary code preview shares the waiting indicator's terminal lifecycle."""
from contextlib import nullcontext
import io
import threading

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import i18n, motion, theme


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


@pytest.mark.parametrize("width", [18, 30, 40, 72, 100])
@pytest.mark.parametrize("kind", ["draft", "current"])
def test_long_preview_paths_keep_the_filename_and_fitting_details(width, kind):
    path = "src/" + "deeply-nested-directory/" * 8 + "invoice.py"
    if kind == "draft":
        prefix = "Draft  "
        suffix = "  +12 -3"
        header = [("class:brand", prefix), ("class:title", path), ("", "  "),
                  ("class:diff.add", "+12"), ("", " "), ("class:diff.del", "-3")]
    else:
        prefix, suffix = "Current code  ", ""
        header = [("class:brand", prefix + path)]
    screen = Screen(columns=width)
    with waiting(screen) as progress:
        progress.preview([*header, ("", "\n"), ("class:diff.add", "+ line\n")])
        shown = screen.visible()[0]
        assert theme.cells(shown) < width
        assert "invoice.py" in shown
        if theme.cells(prefix + "invoice.py" + suffix) < width:
            assert prefix.strip() in shown
            assert not suffix or ("+12" in shown and "-3" in shown)
    assert screen.visible() == []


@pytest.mark.parametrize("language,label", [("en", "Current code"), ("pt", "Código atual")])
def test_current_code_heading_keeps_localized_label_and_wide_filename(language, label):
    path = "src/" + "directory/" * 8 + "preço界.py"
    with i18n.using(language):
        header = [("class:brand", label + "  " + path), ("", "\n")]
        line = motion._preview_lines(header, 40, 24, theme.Mode(rich=True))[0]
    shown = "".join(text for _, text in line)
    assert label in shown and "preço界.py" in shown
    assert theme.cells(shown) < 40


@pytest.mark.parametrize("language,label", [("en", "Draft"), ("pt", "Rascunho")])
def test_draft_heading_keeps_localized_label_and_counts(language, label):
    path = "src/" + "directory/" * 8 + "invoice.py"
    header = [("class:brand", label + "  "), ("class:title", path), ("", "  "),
              ("class:diff.add", "+12"), ("", " "), ("class:diff.del", "-3"), ("", "\n")]
    with i18n.using(language):
        line = motion._preview_lines(header, 40, 24, theme.Mode(rich=True))[0]
    shown = "".join(text for _, text in line)
    assert label in shown and "invoice.py" in shown and "+12" in shown and "-3" in shown


def test_narrow_draft_header_preserves_fragment_styles():
    header = [("class:brand", "Draft  "), ("class:title", "src/very/long/"),
              ("class:label", "invoice.py"), ("", "  "), ("class:diff.add", "+12"),
              ("", " "), ("class:diff.del", "-3"), ("", "\n")]
    line = motion._preview_lines(header, 30, 24, theme.Mode(rich=True))[0]
    assert ("class:label", "invoice.py") in line
    assert ("class:diff.add", "+12") in line
    assert ("class:diff.del", "-3") in line
    assert any(style == "class:brand" and "Draft" in text for style, text in line)


def test_exact_filename_fit_has_priority_over_the_ellipsis():
    header = [("class:brand", "Current code  src/long/invoice.py\n")]
    line = motion._preview_lines(header, 11, 24, theme.Mode(rich=True))[0]
    assert "".join(text for _, text in line) == "invoice.py"


def test_filename_longer_than_the_terminal_keeps_its_extension():
    header = [("class:brand", "Current code  src/long/a-very-long-module-name.py\n")]
    line = motion._preview_lines(header, 18, 24, theme.Mode(rich=True))[0]
    shown = "".join(text for _, text in line)
    assert shown.endswith(".py") and theme.cells(shown) < 18


def test_short_preview_heading_is_unchanged():
    header = [("class:brand", "Draft  "), ("class:title", "src/file.py"), ("", "  "),
              ("class:diff.add", "+1"), ("", " "), ("class:diff.del", "-2")]
    line = motion._preview_lines([*header, ("", "\n")], 72, 24, theme.Mode(rich=True))[0]
    assert line == header


def test_unrelated_headers_keep_the_existing_truncation():
    from anaconda_harness.console_hints import fit_fragments

    header = [("class:brand", "Other heading  "), ("class:title", "src/long/path/file.py")]
    line = motion._preview_lines([*header, ("", "\n")], 18, 24, theme.Mode(rich=True))[0]
    assert line == fit_fragments(header, 17)


def replacement_preview(before, after, mode):
    from anaconda_harness.patch_ui import _diff_fragments

    patch = ("diff --git a/cart.py b/cart.py\n--- a/cart.py\n+++ b/cart.py\n"
             f"@@ -128,{len(before)} +128,{len(after)} @@\n"
             + "".join("-" + line + "\n" for line in before)
             + "".join("+" + line + "\n" for line in after))
    return [("class:brand", "Draft  "), *_diff_fragments(patch, mode, preview=True)]


@pytest.mark.parametrize("unicode,mark", [(True, "…"), (False, ".")])
@pytest.mark.parametrize("prefix", ["invoice.summary." * 6, "商品.價格." * 10])
def test_long_replacements_keep_the_changed_value_and_its_gutter(unicode, mark, prefix):
    mode = theme.Mode(rich=True, unicode=unicode)
    suffix = ", display_name=invoice.customer.name)"
    before = [prefix + "tax=old_rate" + suffix, prefix + "rounding=False"]
    after = [prefix + "tax=new_rate" + suffix, prefix + "rounding=True"]
    parts = replacement_preview(before, after, mode)
    rows = motion._preview_lines(parts, 40, 24, mode)
    assert len(rows) == 5
    for row, number, value, style, sign in zip(
        rows[1:], ["128", "129"] * 2, ["old_rate", "False", "new_rate", "True"],
        ["class:diff.del"] * 2 + ["class:diff.add"] * 2, "--++"
    ):
        assert row[0][0] == "class:muted" and row[0][1].strip() == number
        changed = "".join(text for color, text in row if color == style)
        assert changed.startswith(sign) and value in changed
        shown = "".join(text for _, text in row)
        assert mark in shown and theme.cells(shown) < 40
    # A wider terminal can display the original code after the very same update.
    restored = motion._preview_lines(parts, 250, 24, mode)
    assert [row[-1][1] for row in restored[1:]] == [
        "-" + before[0], "-" + before[1], "+" + after[0], "+" + after[1]
    ]


def test_short_screen_keeps_the_changed_tail_when_only_the_addition_fits():
    mode = theme.Mode(rich=True)
    prefix = "products.current_inventory." * 4
    parts = replacement_preview([prefix + "count = 9"], [prefix + "count = 10"], mode)
    header, last = motion._preview_lines(parts, 32, 3, mode)
    assert "cart.py" in "".join(text for _, text in header)
    assert "".join(text for _, text in last).endswith("count = 10")
    assert last[0][1].strip() == "128"


@pytest.mark.parametrize("width", [18, 30, 40, 72, 100])
@pytest.mark.parametrize("kind", ["draft", "current"])
def test_no_color_still_shows_the_filename(monkeypatch, width, kind):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm")
    mode = theme.mode(Terminal())
    assert mode.rich and not mode.color
    screen = Screen(columns=width)
    path = "C:\\src\\" + "long\\" * 20 + "invoice.py"
    header = ([("class:brand", "Draft  "), ("class:title", path), ("", "  "),
               ("class:diff.add", "+12"), ("", " "), ("class:diff.del", "-3")]
              if kind == "draft" else [("class:brand", "Current code  " + path)])
    with motion.Waiting("Working", output=screen, m=mode, delay=60) as progress:
        progress.preview([*header, ("", "\n")])
        assert "invoice.py" in screen.visible()[0]
        assert theme.cells(screen.visible()[0]) < width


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


@pytest.mark.parametrize("reduced", [True, False])
def test_queued_preview_refreshes_without_more_input(monkeypatch, reduced):
    monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1" if reduced else "")
    screen = Screen()
    progress = motion.Waiting("Working", output=screen, m=theme.Mode(rich=True), delay=0, interval=0.01)
    drawn = threading.Event()
    flush = screen.flush

    def observe():
        flush()
        if "+ latest" in screen.visible():
            drawn.set()

    monkeypatch.setattr(screen, "flush", observe)
    with progress:
        progress.preview(draft(("", "+ first\n")))
        progress.defer_preview(lambda: draft(("", "+ latest\n")))
        assert drawn.wait(2)
        assert "+ first" not in screen.visible()
    assert screen.visible() == [] and screen.cursor_visible


def test_a_slow_draft_cannot_overwrite_the_final_one():
    screen = Screen()
    started, resume = threading.Event(), threading.Event()

    def slow():
        started.set()
        resume.wait(2)
        return draft(("", "+ stale\n"))

    with waiting(screen) as progress:
        progress.defer_preview(slow)
        worker = threading.Thread(target=progress.tick)
        worker.start()
        try:
            assert started.wait(2)
            progress.preview(draft(("", "+ final\n")))
            assert "+ final" in screen.visible()
        finally:
            resume.set()
            worker.join(timeout=2)
        assert not worker.is_alive()
        assert "+ final" in screen.visible() and "+ stale" not in screen.visible()
    assert screen.visible() == [] and screen.cursor_visible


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


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
@pytest.mark.parametrize("failed_row", [2, 3])
def test_flush_after_newline_erases_preview_without_touching_previous_line(error, failed_row):
    class FailingScreen(Screen):
        failed = False

        def flush(self):
            if self.row == failed_row and not self.failed:
                self.failed = True
                raise error("flush interrupted")
            super().flush()

    screen = FailingScreen()
    screen.lines, screen.row = ["previous user line", ""], 1
    context = pytest.raises(KeyboardInterrupt) if error is KeyboardInterrupt else nullcontext()
    with context:
        with waiting(screen) as progress:
            progress.preview(draft(("class:diff.add", "+ first\n+ second\n")))
    assert screen.failed
    assert screen.visible() == ["previous user line"]
    assert screen.cursor_visible


@pytest.mark.parametrize("failure", ["during_text", "before_newline"])
def test_write_before_newline_does_not_erase_previous_line(failure):
    class FailingScreen(Screen):
        failed = False

        def write(self, text):
            if not self.failed and (failure == "during_text" or "\n" in text):
                self.failed = True
                super().write(text[:3] if failure == "during_text" else text.split("\r")[0])
                raise OSError("write interrupted before newline")
            super().write(text)

    screen = FailingScreen()
    screen.lines, screen.row = ["previous user line", ""], 1
    with waiting(screen) as progress:
        progress.preview(draft(("class:diff.add", "+ first\n")))
    assert screen.failed
    assert screen.visible() == ["previous user line"]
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


@pytest.mark.parametrize("interrupt", [False, True])
def test_exit_while_a_preview_write_is_stalled(monkeypatch, interrupt):
    from anaconda_harness import live_code

    start, writing, release = threading.Event(), threading.Event(), threading.Event()
    timed_out, restored = threading.Event(), threading.Event()
    written = []

    class SlowScreen(Screen):
        def write(self, text):
            written.append(text)
            if text == "+ first":
                writing.set()
                if not release.wait(4):
                    timed_out.set()
            super().write(text)

    screen = SlowScreen()
    screen.lines, screen.row = ["previous user line", ""], 1
    progress = motion.Waiting("Working", output=screen, m=theme.Mode(rich=True, color=False),
                              wait=lambda _: not start.wait(3))
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", restored.set)
    context = pytest.raises(KeyboardInterrupt) if interrupt else nullcontext()
    try:
        with context, progress, live_code.showing(progress):
            progress.defer_preview(lambda: draft(("", "+ first\n+ cancelled\n")))
            start.set()
            assert writing.wait(3)
            if interrupt:
                raise KeyboardInterrupt
        assert not timed_out.is_set(), "exit waited for the blocked output"
        assert restored.is_set() and progress not in motion._current
        assert not progress._preview and progress._pending_preview is None
    finally:
        release.set()
        progress._thread.join(timeout=3)
    assert not progress._thread.is_alive()
    assert screen.visible() == ["previous user line"] and screen.cursor_visible
    assert "+ cancelled" not in written


@pytest.mark.parametrize("operation", ["erase", "cursor", "hide", "write", "newline"])
def test_a_stalled_drawing_operation_finishes_before_the_next_prompt(monkeypatch, operation):
    start, blocked, release = threading.Event(), threading.Event(), threading.Event()
    requested, displayed = threading.Event(), threading.Event()
    errors = []

    class SlowScreen(Screen):
        def stall(self, name):
            if start.is_set() and operation == name and not blocked.is_set():
                blocked.set()
                if not release.wait(5):
                    errors.append("drawing operation did not resume")

        def erase_end_of_line(self):
            self.stall("erase")
            super().erase_end_of_line()

        def cursor_up(self, amount):
            self.stall("cursor")
            if self.row < amount:
                errors.append("cursor moved above the preview")
                raise OSError("cursor above the screen")
            super().cursor_up(amount)

        def hide_cursor(self):
            self.stall("hide")
            super().hide_cursor()

        def write(self, text):
            self.stall("newline" if text == "\r\n" else "write")
            super().write(text)

    screen = SlowScreen()
    screen.lines, screen.row = ["previous user line", ""], 1
    old = motion.Waiting("Old", stream=screen, output=screen, m=theme.Mode(rich=True),
                         wait=lambda _: not start.wait(3))
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)

    def show():
        requested.set()
        try:
            theme.emit(theme.Line("Cancelled."), stream=screen)
            screen.write("New question")
        except BaseException as exc:
            errors.append(exc)
        finally:
            displayed.set()

    next_output = threading.Thread(target=show)
    try:
        with pytest.raises(KeyboardInterrupt), old:
            old.preview(draft(("", "+ old\n")))
            old.defer_preview(lambda: draft(("", "+ cancelled\n")))
            start.set()
            assert blocked.wait(3)
            raise KeyboardInterrupt
        assert old._thread.is_alive() and old not in motion._current
        next_output.start()
        assert requested.wait(2)
        overlapped = displayed.wait(0.1)
    finally:
        release.set()
        old._thread.join(timeout=3)
        if next_output.ident is not None:
            next_output.join(timeout=3)
    assert not old._thread.is_alive() and not next_output.is_alive() and displayed.is_set()
    assert not errors
    assert screen.visible() == ["previous user line", "Cancelled.", "New question"]
    assert screen.cursor_visible and not overlapped


def test_an_unresponsive_terminal_cannot_drop_its_pending_cleanup(monkeypatch):
    start, blocked, release = threading.Event(), threading.Event(), threading.Event()

    class SlowScreen(Screen):
        def erase_end_of_line(self):
            if start.is_set() and not blocked.is_set():
                blocked.set()
                assert release.wait(5)
            super().erase_end_of_line()

    screen = SlowScreen()
    screen.lines, screen.row = ["earlier text", ""], 1
    old = motion.Waiting("Old", stream=screen, output=screen, m=theme.Mode(rich=True),
                         wait=lambda _: not start.wait(3))
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_HANDOFF_TIMEOUT", 0.01)
    try:
        with old:
            old.preview(draft(("", "+ old\n")))
            start.set()
            assert blocked.wait(3)
        for language, message in (("en", "The terminal"), ("pt", "O terminal")):
            with i18n.using(language), pytest.raises(TimeoutError, match=message):
                theme.emit(theme.Line("New prompt"), stream=screen)
        assert "New prompt" not in screen.visible()
        log = io.StringIO()
        theme.emit(theme.Line("Other output"), stream=log)
        assert log.getvalue() == "Other output\n"
    finally:
        release.set()
        old._thread.join(timeout=3)
    assert not old._thread.is_alive()
    theme.emit(theme.Line("New prompt"), stream=screen)
    assert screen.visible() == ["earlier text", "New prompt"] and screen.cursor_visible


@pytest.mark.parametrize("next_output", ["message", "preview", "other_stream"])
def test_late_preview_cleanup_does_not_erase_new_output(monkeypatch, next_output):
    start, blocked, release = threading.Event(), threading.Event(), threading.Event()

    class SlowScreen(Screen):
        def flush(self):
            super().flush()
            if self.lines[self.row] == "+ old" and not blocked.is_set():
                blocked.set()
                assert release.wait(5)

    screen = SlowScreen()
    screen.lines, screen.row = ["previous user line", ""], 1
    mode = theme.Mode(rich=True, color=False)
    old = motion.Waiting("Old", stream=screen, output=screen, m=mode, wait=lambda _: not start.wait(3))
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)

    def finish():
        release.set()
        old._thread.join(timeout=3)
        assert not old._thread.is_alive()

    try:
        with pytest.raises(KeyboardInterrupt), old:
            old.defer_preview(lambda: draft(("", "+ old\n+ never\n")))
            start.set()
            assert blocked.wait(3)
            raise KeyboardInterrupt
        assert old._thread.is_alive()
        if next_output == "preview":
            with motion.Waiting("Next", stream=screen, output=screen, m=mode, delay=60) as new:
                new.preview(draft(("", "+ new\n")))
                finish()
                assert screen.visible()[:3] == ["previous user line", "Draft: test.py", "+ new"]
                assert "Next" in screen.visible()[-1] and not screen.cursor_visible
        elif next_output == "message":
            theme.emit(theme.Line("Cancelled."), stream=screen)
            screen.write("Next question")
            finish()
            assert screen.visible() == ["previous user line", "Cancelled.", "Next question"]
            assert screen.cursor_visible
            return
        else:
            target = io.StringIO()
            theme.emit(theme.Line("Separate log"), stream=target)
            finish()
            assert target.getvalue() == "Separate log\n"
        assert screen.visible() == ["previous user line"] and screen.cursor_visible
    finally:
        finish()


@pytest.mark.parametrize("operation", ["read", "write", "confirm"])
def test_a_late_flush_leaves_the_next_console_screen_untouched(monkeypatch, operation):
    from prompt_toolkit.input import create_pipe_input
    from anaconda_harness import console_ui

    start, blocked, release = threading.Event(), threading.Event(), threading.Event()

    class SlowBuffer(io.StringIO):
        def flush(self):
            super().flush()
            if "+ old" in self.getvalue() and not blocked.is_set():
                blocked.set()
                assert release.wait(5)

    stream = SlowBuffer()

    def output():
        return Vt100_Output(stream, lambda: Size(rows=24, columns=80))

    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)
    monkeypatch.setattr(console_ui, "_drop_typed_ahead", lambda _: None)
    old = motion.Waiting("Old", stream=stream, output=output(), m=theme.Mode(rich=True),
                         wait=lambda _: not start.wait(3))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI({}, input=pipe, output=output())
        try:
            with old:
                old.defer_preview(lambda: draft(("", "+ old\n")))
                start.set()
                assert blocked.wait(3)
            if operation == "read":
                pipe.send_text("/exit\r")
                assert ui.read("repo", ".", "model") == "/exit"
            elif operation == "confirm":
                pipe.send_text("no\r")
                assert ui.confirm("New question?") == "no"
            else:
                ui.write("Cancelled.")
            before_release = stream.getvalue()
            assert old._thread.is_alive()
        finally:
            release.set()
            old._thread.join(timeout=3)
        assert not old._thread.is_alive()
        assert stream.getvalue() == before_release  # No old cursor commands after the new prompt.
