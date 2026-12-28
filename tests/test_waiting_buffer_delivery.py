"""An undelivered terminal write must not overtake the next message."""
import errno
import io
import os
import re
import threading
from types import SimpleNamespace

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, motion, theme
from tests.test_waiting_preview import Screen, draft


_ORIGINAL = "previous user line"
_NEXT = "Next message"
_CSI = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])")


class _BinaryOutput:
    def __init__(self, stream):
        self.stream = stream
        self.wrote_preview = False

    def write(self, data):
        self.wrote_preview |= b"+ old" in data
        text = data.decode("utf-8")
        written = self.stream.write(text)
        return len(text[:written].encode("utf-8"))


class _StalledStream(io.StringIO):
    """Record real VT100 writes and hold either delivery or its following flush."""

    def __init__(self, stall, binary=False):
        super().__init__(_ORIGINAL + "\n")
        if binary:
            self.buffer = _BinaryOutput(self)
        self.seek(0, io.SEEK_END)
        self.screen = Screen(columns=80)
        self.screen.lines, self.screen.row = [_ORIGINAL, ""], 1
        self.stall = stall
        self.blocked = threading.Event()
        self.release = threading.Event()
        self.expired = threading.Event()
        self._guard = threading.Lock()

    def _hold(self):
        self.blocked.set()
        if not self.release.wait(15):
            self.expired.set()

    def write(self, text):
        if self.stall.startswith("error-") and "\r\n" in text and not self.blocked.is_set():
            self.blocked.set()
            if self.stall == "error-short":
                return self.write(text[:1])
            if self.stall == "error-interrupted":
                raise InterruptedError(errno.EINTR, "terminal resized")
            raise OSError("newline was never delivered")
        if not self.blocked.is_set() and (
            (self.stall == "write" and "+ old" in text) or (self.stall == "newline" and "\r\n" in text)
        ):
            self._hold()  # The text has not reached either the stream or the screen.
        with self._guard:
            written = super().write(text)
            start = 0
            for match in _CSI.finditer(text):
                self.screen.write(text[start:match.start()])
                args, command = match.groups()
                if command == "K":
                    self.screen.erase_end_of_line()
                elif command == "A":
                    self.screen.cursor_up(int(args or "1"))
                elif args == "?25" and command == "l":
                    self.screen.hide_cursor()
                elif args == "?25" and command == "h":
                    self.screen.show_cursor()
                elif not (command == "m" or args in ("?7", "?12") and command in ("h", "l")):
                    raise AssertionError(f"Unexpected terminal command: {match.group()!r}")
                start = match.end()
            self.screen.write(text[start:])
            return written

    def flush(self):
        super().flush()
        if self.stall == "flush" and "+ old" in self.getvalue() and not self.blocked.is_set():
            self._hold()  # The text was already delivered before flush stalled.


@pytest.mark.parametrize("stall", ["write", "newline", "flush"])
@pytest.mark.parametrize("destination,binary,color", [
    ("theme", False, False), ("console", False, False),
    ("console", True, False), ("theme", True, True),
])
def test_pending_vt100_delivery_cannot_overtake_next_output(monkeypatch, stall, destination, binary, color):
    start, requested, done = threading.Event(), threading.Event(), threading.Event()
    stream = _StalledStream(stall, binary)
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_HANDOFF_TIMEOUT", 0.05)
    monkeypatch.setenv("NO_COLOR", "1")

    def output():
        return Vt100_Output(stream, lambda: Size(rows=24, columns=80),
                            default_color_depth=ColorDepth.DEPTH_1_BIT)

    original_output = output()
    old = motion.Waiting("Old", stream=stream, output=original_output, m=theme.Mode(rich=True, color=color),
                         wait=lambda _: not start.wait(3))
    errors = []
    completed_in_time = False
    before_release = ""
    sender = None

    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI({}, input=pipe, output=output())

        def publish():
            if destination == "theme":
                theme.emit(theme.Line(_NEXT), stream=stream)
            else:
                ui.write(_NEXT)

        def attempt():
            requested.set()
            try:
                publish()
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()

        try:
            with old:
                old.defer_preview(lambda: draft(("", "+ old\n+ never\n")))
                start.set()
                assert stream.blocked.wait(3)
            assert old._thread.is_alive()
            assert ("+ old" in stream.getvalue()) == (stall == "flush")
            sender = threading.Thread(target=attempt, daemon=True)
            sender.start()
            assert requested.wait(2)
            completed_in_time = done.wait(2)
            before_release = stream.getvalue()
        finally:
            stream.release.set()
            if old._thread is not None:
                old._thread.join(timeout=3)
            if sender is not None and sender.ident is not None:
                sender.join(timeout=3)

        assert old._thread is not None and not old._thread.is_alive()
        assert sender is not None and not sender.is_alive()
        assert not stream.expired.is_set()
        assert original_output.stdout is stream
        if binary and stall != "newline":
            assert stream.buffer.wrote_preview
        assert completed_in_time, "The next output neither completed nor timed out"
        assert len(errors) <= 1 and (not errors or isinstance(errors[0], TimeoutError))
        if stall == "flush":
            assert not errors, "A flush stalled after delivery must not block the next output"
        if errors:
            assert _NEXT not in before_release
            retried, retry_errors = threading.Event(), []

            def retry():
                try:
                    publish()
                except BaseException as exc:
                    retry_errors.append(exc)
                finally:
                    retried.set()

            retry_sender = threading.Thread(target=retry, daemon=True)
            try:
                retry_sender.start()
                retried_in_time = retried.wait(2)
            finally:
                stream.release.set()
                if retry_sender.ident is not None:
                    retry_sender.join(timeout=3)
            assert retried_in_time and not retry_sender.is_alive() and not retry_errors
        else:
            assert _NEXT in before_release
            assert stream.getvalue() == before_release  # No old text or cursor commands after it.

        assert stream.getvalue().startswith(_ORIGINAL + "\n")
        assert stream.screen.visible() == [_ORIGINAL, _NEXT]
        assert stream.screen.cursor_visible


@pytest.mark.parametrize("color,binary", [(False, False), (True, True)])
@pytest.mark.parametrize("failure", ["error-write", "error-interrupted", "error-short"])
def test_undelivered_vt100_newline_cannot_erase_a_previous_line(monkeypatch, color, binary, failure):
    stream = _StalledStream(failure, binary)
    output = Vt100_Output(stream, lambda: Size(rows=24, columns=80))
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)
    mode = theme.Mode(rich=True, color=color)
    with motion.Waiting("Old", stream=stream, output=output, m=mode, delay=60) as progress:
        progress.preview(draft(("", "+ old\n")))
    assert stream.blocked.is_set()
    assert stream.screen.visible() == [_ORIGINAL]
    assert stream.screen.cursor_visible


class _CleanupFaultStream(_StalledStream):
    """Interrupt one cleanup write before or after a complete cursor movement."""

    def __init__(self, failure, binary):
        super().__init__("cleanup", binary=binary)
        self.failure = failure
        self.armed = False
        self.failed = False
        self.attempt = ""
        self.delivered = ""

    def write(self, text):
        if self.armed and not self.failed and "\x1b[K" in text and "\x1b[A" in text:
            self.failed = True
            self.attempt = text
            if self.failure == "interrupted":
                raise InterruptedError(errno.EINTR, "cleanup interrupted")
            end = text.index("\x1b[A")
            if self.failure == "after-up":
                end += len("\x1b[A")
            elif self.failure == "before-show":
                end = text.index("\x1b[?12l")
            self.delivered = text[:end]
            return super().write(self.delivered)
        return super().write(text)


def _emit_after_failed_cleanup(monkeypatch, failure, binary):
    stream = _CleanupFaultStream(failure, binary)
    output = Vt100_Output(stream, lambda: Size(rows=24, columns=80))
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)
    with motion.Waiting("Old", stream=stream, output=output,
                        m=theme.Mode(rich=True), delay=60) as progress:
        progress.preview(draft(("", "+ old\n")))
        assert "+ old" in stream.screen.visible()
        stream.armed = True
    assert stream.failed
    if binary:
        assert stream.buffer.wrote_preview
    theme.emit(theme.Line(_NEXT), stream=stream)
    return stream


@pytest.mark.parametrize("binary", [False, True], ids=["text", "binary"])
def test_interrupted_cleanup_is_retried_before_the_next_message(monkeypatch, binary):
    stream = _emit_after_failed_cleanup(monkeypatch, "interrupted", binary)
    assert stream.screen.visible() == [_ORIGINAL, _NEXT]
    assert stream.screen.cursor_visible


@pytest.mark.parametrize("binary", [False, True], ids=["text", "binary"])
def test_partial_cleanup_resumes_at_the_known_written_count(monkeypatch, binary):
    stream = _emit_after_failed_cleanup(monkeypatch, "before-up", binary)
    count = len(stream.delivered.encode("utf-8") if binary else stream.delivered)
    total = len(stream.attempt.encode("utf-8") if binary else stream.attempt)
    assert 0 < count < total
    assert stream.delivered.endswith("\x1b[K") and "\x1b[A" not in stream.delivered
    assert stream.screen.visible() == [_ORIGINAL, _NEXT]
    assert stream.screen.cursor_visible


@pytest.mark.parametrize("binary", [False, True], ids=["text", "binary"])
def test_partial_cleanup_after_cursor_up_does_not_replay_and_erase_history(monkeypatch, binary):
    stream = _emit_after_failed_cleanup(monkeypatch, "after-up", binary)
    count = len(stream.delivered.encode("utf-8") if binary else stream.delivered)
    total = len(stream.attempt.encode("utf-8") if binary else stream.attempt)
    assert 0 < count < total
    assert stream.delivered.endswith("\x1b[A") and stream.delivered.count("\x1b[A") == 1
    assert stream.screen.visible() == [_ORIGINAL, _NEXT]
    assert stream.screen.cursor_visible


@pytest.mark.parametrize("binary", [False, True], ids=["text", "binary"])
def test_cursor_is_shown_when_cleanup_was_delivered_before_its_restore(monkeypatch, binary):
    stream = _emit_after_failed_cleanup(monkeypatch, "before-show", binary)
    assert stream.delivered.count("\x1b[A") == 2
    assert "\x1b[?25h" not in stream.delivered
    assert stream.screen.visible() == [_ORIGINAL, _NEXT]
    assert stream.screen.cursor_visible


@pytest.mark.skipif(os.name != "nt", reason="Windows VT console adapter")
@pytest.mark.parametrize("failure", ["error-interrupted", "error-short", "error-write", "after-up"])
def test_windows_vt_delivery_preserves_history_and_console_mode(monkeypatch, failure):
    from prompt_toolkit.output import windows10

    modes = []

    class Console:
        def GetStdHandle(self, handle):
            return 1

        def GetConsoleMode(self, handle, target):
            target._obj.value = 23

        def SetConsoleMode(self, handle, mode):
            modes.append(mode.value)

    class Terminal(_CleanupFaultStream):
        def flush(self):
            super().flush()
            if not modes or modes[-1] != 5:
                self.flushed_outside_vt = True

    stream = Terminal(failure, binary=True)
    stream.flushed_outside_vt = False
    if failure.startswith("error-"):
        stream.stall = failure
    monkeypatch.setattr(windows10, "windll", SimpleNamespace(kernel32=Console()))
    monkeypatch.setattr(windows10, "Win32Output", lambda *args, **kwargs: SimpleNamespace(
        get_size=lambda: Size(rows=24, columns=80)))
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: None)
    output = windows10.Windows10_Output(stream)
    adapter = output.vt100_output
    with motion.Waiting("Old", output=output, m=theme.Mode(rich=True, color=False), delay=60) as progress:
        progress.preview(draft(("", "+ old\n")))
        if failure == "after-up":
            assert "+ old" in stream.screen.visible()
            stream.armed = True
    assert stream.failed if failure == "after-up" else stream.blocked.is_set()
    assert output.vt100_output is adapter and adapter.stdout is stream
    assert modes and modes == [5, 23] * (len(modes) // 2)
    assert not stream.flushed_outside_vt
    assert stream.screen.visible() == [_ORIGINAL]
    assert stream.screen.cursor_visible
