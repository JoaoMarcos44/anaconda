"""Pixel snakes for the opening, prompt and progress line of the ANACONDA console.

Motion happens only on a real terminal (rich mode) and never with ``CI``,
``ANACONDA_REDUCED_MOTION`` or ``ANACONDA_NO_ANIMATION`` set: reduced motion shows a
static indicator, plain output shows nothing. An optional code preview appears above
the indicator and is erased with it when the wait ends.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from copy import copy
import os
import re
import sys
import threading
import time
from typing import NamedTuple
from weakref import WeakValueDictionary

from . import theme
from .i18n import tr

_FLIGHT = ("╲•▼•╱", "─•▼•─", "╱•▼•╲", "─•▼•─")
_FLIGHT_ASCII = ("\\'v'/", "-'v'-", "/'v'\\", "-'v'-")
# Each quadrant is a square on a 10 × 2 board. The tail follows the head
# around the bends, and the pellet reappears at the opposite end.
_SNAKE = (
    "▀▜▖ ▪", "▝▜▄ ▪", " ▜▄▖▪", " ▐▄▌▪", " ▗▄▛▪", "  ▄▛▘",
    "▪ ▗▛▀", "▪  ▛▜", "▪  ▀█", "▪  ▐█", "▪  ▄█", "▪  ▙▟",
    "▪ ▝▙▄", "▪ ▀▙▖", "▪▝▀▙ ", "▪▐▀▌ ", "▪▟▀▘ ", "▗▟▀  ",
    "▄▟▘ ▪", "▙▟  ▪", "█▄  ▪", "█▌  ▪", "█▀  ▪", "▛▜  ▪",
)
_SNAKE_SMALL = ("▛▀▪", "▀▀▘", "▝▀▀", "▪▀▜", "▪▝█", "▪▗█", "▪▄▟", "▗▄▄", "▄▄▖", "▙▄▪", "█▖▪", "█▘▪")
_SNAKE_ASCII = ("##o *", " ##o*", "  ##o", "*  o#", "* o##", "*o## ", "o##  ", "#o  *")
_SNAKE_SMALL_ASCII = ("#o*", " #o", "*o#", "o# ")
_RUN_CELLS = 16
DELAY = 0.3  # a quick operation draws nothing
INTERVAL = 0.1  # 10 fps
_HANDOFF_TIMEOUT = 1.0
HINT = "Ctrl+C cancels"
_MOTION_ENV = ("ANACONDA_REDUCED_MOTION", "ANACONDA_NO_ANIMATION")
_CANCEL_SUFFIX = " · " + HINT
_current: list["Waiting"] = []
_unfinished: WeakValueDictionary[int, Waiting] = WeakValueDictionary()


def finish_pending(stream=None) -> None:
    """Take back a stalled frame before reusing its terminal for a message or prompt."""
    target = sys.stdout if stream is None else stream
    if previous := _unfinished.get(id(target)):
        if not previous._screen_lock.acquire(timeout=_HANDOFF_TIMEOUT):
            raise TimeoutError(tr("The terminal is still drawing the previous preview. Wait for it to respond and retry."))
        try:
            previous._restore_cursor(closing=True)
            if _unfinished.get(id(target)) is previous:
                _unfinished.pop(id(target), None)
        finally:
            previous._screen_lock.release()


def announce(message: str) -> bool:
    """Show the message on the active progress line, if present."""
    if not _current:
        return False
    from .display import safe_text
    _current[-1].set_label(tr(safe_text(message).removesuffix(_CANCEL_SUFFIX)))
    return True


def notice(message: str | None) -> bool:
    """Show a message in the place of the label of the active progress line, or the label again. Say whether there is a line."""
    if _current:
        _current[-1].interrupt(None if message is None else tr(message))
    return bool(_current)


def reconnecting(client: str, attempt: int = 0, attempts: int = 0) -> None:
    """Say that the client asks again after a dropped connection. Without an attempt, it is back."""
    notice(f"{client} is reconnecting ({attempt} of {attempts})" if attempt else None)


_terminal_keys: tuple[int, list] | None = None  # the descriptor and its settings while typed keys are hidden


def _hide_typed_keys() -> None:
    """Keep keys typed during the wait for the next prompt instead of breaking the status line (POSIX terminals)."""
    global _terminal_keys
    if _terminal_keys is not None or os.name == "nt":
        return  # a Windows console shows keys only when a program reads them
    with suppress(Exception):  # decoration: without a terminal to adjust, the wait goes on as before
        import termios
        descriptor = sys.stdin.fileno()
        # A background job that changes the terminal is stopped by the system.
        if not os.isatty(descriptor) or os.tcgetpgrp(descriptor) != os.getpgrp():
            return
        settings = termios.tcgetattr(descriptor)
        quiet = [*settings[:3], settings[3] & ~termios.ECHO, *settings[4:]]
        _terminal_keys = descriptor, settings
        termios.tcsetattr(descriptor, termios.TCSANOW, quiet)


def _show_typed_keys() -> None:
    global _terminal_keys
    saved, _terminal_keys = _terminal_keys, None
    if saved is not None:
        with suppress(Exception):
            import termios
            termios.tcsetattr(saved[0], termios.TCSANOW, saved[1])


def reduced_motion() -> bool:
    return any(os.environ.get(name, "").strip() for name in _MOTION_ENV)


def in_ci() -> bool:
    return bool(os.environ.get("CI", "").strip())


def crow(t: int | None, m: theme.Mode) -> str:
    """A five-cell bird. Fold its wings at rest and keep the face still in flight."""
    if t is None:
        return "◢•▼•◣" if m.unicode else theme.glyph("crow", m)
    frames = _FLIGHT if m.unicode else _FLIGHT_ASCII
    return frames[t % len(frames)]


def _head_columns(frames: tuple[str, ...]) -> tuple[int, ...]:
    """The only new quadrant on each board is the head. Bits run left to right, top to bottom."""
    pixels = {block: mask for mask, block in enumerate(" ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█")}
    pixels["▪"] = 0
    return tuple(
        next(x for x, block in enumerate(frame) if pixels[block] & ~pixels[frames[t - 1][x]])
        for t, frame in enumerate(frames)
    )


_SNAKE_HEADS = _head_columns(_SNAKE)
_SNAKE_SMALL_HEADS = _head_columns(_SNAKE_SMALL)


def snake_frame(t: int, m: theme.Mode, *, compact: bool = False) -> list[tuple[str, str]]:
    """A fixed-width game icon with a green snake and a glint after eating."""
    if m.unicode:
        frames = _SNAKE_SMALL if compact else _SNAKE
    else:
        frames = _SNAKE_SMALL_ASCII if compact else _SNAKE_ASCII
    index = t % len(frames)
    frame = frames[index]
    food = "▪" if m.unicode else "*"
    if m.unicode:
        heads = _SNAKE_SMALL_HEADS if compact else _SNAKE_HEADS
        body = [heads[index - step] for step in range(5 if compact else 6)]
    else:
        head = frame.index("o")
        body = sorted((i for i, cell in enumerate(frame) if cell in "#o"), key=lambda i: abs(i - head))

    # At bends the head and tail can share a cell. Give the head, then the glint, priority.
    shades = {body[-1]: "class:scale.0", body[0]: "class:scale.2"}
    # Only the compact ASCII board eats every other tick, leaving time for a single flash.
    pulse = (body[0],) if compact and not m.unicode else (body[0], body[2 if m.unicode else 1], body[-1])
    for age, column in enumerate(pulse):
        if food in frames[index - age - 1] and food not in frames[index - age]:
            shades[column] = "class:scale.4"
            break
    return [("class:scale.4" if cell == food else shades.get(i, "class:scale.1"), cell)
            for i, cell in enumerate(frame)]


def elapsed_label(seconds: float) -> str:
    """Nothing below 1 s, ``12 s`` below a minute, then ``1 min 05 s``."""
    if seconds < 1:
        return ""
    whole = int(seconds)
    if whole < 60:
        return f"{whole} s"
    return f"{whole // 60} min {whole % 60:02d} s"


def _snake_run(start: int, width: int, length: int, m: theme.Mode) -> list[tuple[str, str]]:
    """Follow a wavy path, wrapping at the edge. The last cell holds the pellet until eaten."""
    if not width:
        return []
    cells = [("", " ")] * width
    cells[-1] = ("class:scale.4", "▪" if m.unicode else "*")
    for i in range(length - 1):
        x = (start + i) % width
        block = "▄▟▀▜"[x % 4] if m.unicode else "#"
        if i == 0:
            block = "▗▝▝▗"[x % 4] if m.unicode else "."
        cells[x] = (f"class:scale.{3 * i // length}", block)
    head = (start + length - 1) % width
    style = "class:scale.4 bold" if head == width - 1 else "class:scale.2 bold"
    cells[head] = (style, "▸" if m.unicode else "o")
    return cells


def spinner_frame(t: int, elapsed: float, width: int, m: theme.Mode, label: str = "Aguardando",
                  *, static: bool = False, prompt: bool = False) -> list[tuple[str, str]]:
    """Keep the last column free so the terminal never wraps the status onto another line."""
    from .console_hints import fit_fragments

    def fit(parts):
        return fit_fragments(parts, width - 1, ellipsis="…" if m.unicode else ".")

    if width < theme.MIN_WIDTH:
        if width < 4:
            return []
        if prompt:
            return snake_frame(0 if static else t, m, compact=True)
        return [("class:accent", crow(None if static else t, m)[::2])]

    label = label.removesuffix(_CANCEL_SUFFIX)
    when = elapsed_label(elapsed)
    icon = snake_frame(0 if static else t, m) if prompt else [("class:accent", crow(None if static else t, m))]
    leading = []
    if static:
        parts = [("", f"  {label}{theme.glyph('ellipsis', m)}")]
    else:
        gap = " " if width < 24 else "  "
        leading = [("", gap)]
        parts = []
        room = width - 1 - 2 * len(gap) - sum(theme.cells(text) for _, text in icon)
        duration = f" {theme.glyph('dot', m)} {when}" if when else ""
        label_room = room - theme.cells(duration)
        if label_room >= min(6, theme.cells(label)):
            parts.append(("", gap))
            parts += fit_fragments([("", label)], label_room, ellipsis="…" if m.unicode else ".")
            if duration:
                parts.append(("class:muted", duration))
        elif when:
            if len(when) > room:
                minutes, seconds = divmod(int(elapsed), 60)
                when = f"{minutes}:{seconds:02d}" if minutes else f"{seconds}s"
            if len(when) <= room:
                parts.append(("class:muted", gap + when))
    used = theme.cells("".join(text for _, text in leading + icon + parts))
    hint = tr(HINT)
    spare = width - used - theme.cells(hint) - 1
    if width >= 40 and spare >= 1 and hint not in label:
        # Only one sprite moves. Never shorten the label or displace the cancel hint for the snake.
        if not static and not prompt and spare >= _RUN_CELLS + 4:
            icon = [("class:accent", crow(None, m))]
            parts.append(("", " " * (spare - _RUN_CELLS - 2)))
            parts.extend(_snake_run(t, _RUN_CELLS, 7, m))
            spare = 2
        parts += [("", " " * spare), ("class:muted", hint)]
    return fit(leading + icon + parts)


def _fragment_slice(parts: theme.Fragments, start: int, end: int) -> theme.Fragments:
    """Take a character range without discarding its original styles."""
    result: theme.Fragments = []
    position = 0
    for style, text in parts:
        stop = position + len(text)
        if stop > start and position < end:
            result.append((style, text[max(0, start - position):min(len(text), end - position)]))
        position = stop
        if position >= end:
            break
    return result


def _fit_preview_heading(parts: theme.Fragments, width: int, m: theme.Mode) -> theme.Fragments:
    """Keep the block number or filename identifiable as the preview narrows."""
    from .console_hints import fit_fragments, fit_left

    text = "".join(value for _, value in parts)
    mark = "…" if m.unicode else "."
    if theme.cells(text) <= width:
        return list(parts)
    if not parts or "class:brand" not in parts[0][0].split():
        return fit_fragments(parts, width, ellipsis=mark)

    code = tr("Draft code") + "  "
    if text.startswith(code) and (block := re.fullmatch(r"(#[0-9]+)( .+)?", text[len(code):])):
        number, language = block[1], block[2] or ""
        short = tr("Draft") + " " + number
        choices = (short + language, code + number, short, number + language, number)
        heading = next((option for option in choices if theme.cells(option) <= width), mark)
        return [(parts[0][0], heading)]

    draft, current = tr("Draft") + "  ", tr("Current code") + "  "
    if text.startswith(draft):
        prefix = draft
        counts = re.search(r"  \+\d+ -\d+$", text)
        path_end = counts.start() if counts else len(text)
    elif text.startswith(current):
        prefix = current
        path_end = len(text)
    else:
        return fit_fragments(parts, width, ellipsis=mark)

    path_start = len(prefix)
    path = text[path_start:path_end]
    basename_start = path_start + max(path.rfind("/"), path.rfind("\\")) + 1
    basename = text[basename_start:path_end]
    if not basename:
        return fit_fragments(parts, width, ellipsis=mark)

    name_width = theme.cells(basename)
    prefix_width = theme.cells(prefix)
    counts_width = theme.cells(text[path_end:])
    keep_prefix = keep_counts = False
    if name_width + prefix_width + counts_width <= width:
        keep_prefix, keep_counts = True, bool(counts_width)
    elif counts_width and name_width + counts_width <= width:
        keep_counts = True
    elif name_width + prefix_width <= width:
        keep_prefix = True

    path_width = width - (prefix_width if keep_prefix else 0) - (counts_width if keep_counts else 0)
    path_parts = _fragment_slice(parts, path_start, path_end)
    if theme.cells(path) <= path_width:
        fitted_path = path_parts
    elif name_width == path_width:
        fitted_path = _fragment_slice(parts, basename_start, path_end)
    else:
        fitted_path = fit_left(path_parts, path_width, ellipsis=mark)
    return ([*_fragment_slice(parts, 0, path_start)] if keep_prefix else []) + fitted_path + (
        _fragment_slice(parts, path_end, len(text)) if keep_counts else [])


def _fit_preview_numbers(lines: list[theme.Fragments], width: int) -> None:
    """Give code priority over padded columns after a resize, without clipping a line number."""
    for row in lines:
        if width == 1 and row and row[-1][0] in {"class:diff.add", "class:diff.del"}:
            style, body = row[-1]
            if body.startswith(("+", "-")):
                row[:] = [(style, body[0])]
                continue
        if len(row) not in (1, 2) or row[0][0] != "class:muted":
            continue
        gutter = row[0][1]
        if width - len(gutter) >= 5 or not gutter.endswith(" "):
            continue
        numbers = gutter.split()
        if not numbers or not all(n.isdecimal() for n in numbers):
            continue
        body = row[1][1] if len(row) == 2 else ""
        compact = " ".join(numbers) + (" " if body else "")
        if width - len(compact) < min(4, theme.cells(body)):
            compact = ""
        row[0] = ("class:muted", compact)


class _Edit(NamedTuple):
    rows: tuple[int, ...]
    shared_chars: int
    tail_cells: int


def _replacements(lines: list[str], visible: Iterable[int]) -> Iterator[_Edit]:
    """Pair a run of removals with its additions before cutting the seven-line window."""
    from .display import readable, safe_text

    window = {index: row for row, index in enumerate(visible)}
    marker = r"\ No newline at end of file"
    pending = None
    adding = False
    for index, line in enumerate(lines):
        if line == marker:
            continue
        if line.startswith("-"):
            if pending is None or adding:
                pending = index
            adding = False
        elif line.startswith("+") and pending is not None:
            adding = True
            while lines[pending] == marker:
                pending += 1
            if not lines[pending].startswith("-"):
                pending = None
                continue
            old = pending
            pending += 1
            if index not in window:
                continue
            before, after = (safe_text(readable(lines[i]))[1:] for i in (old, index))
            if before == after:
                continue
            shared = len(os.path.commonprefix((before, after)))
            if shared:
                rows = tuple(window[i] for i in (old, index) if i in window)
                yield _Edit(rows, shared, max(theme.cells(before[shared:]), theme.cells(after[shared:])))
        else:
            pending = None


class DiffPreview(list[tuple[str, str]]):
    """Keep visible fragments and the lengths needed for reflow. Discard offscreen text."""

    def __init__(self, parts: theme.Fragments, lines: list[str], visible: Iterable[int]):
        super().__init__(parts)
        self.edits = tuple(_replacements(lines, visible))


def _edits(parts: theme.Fragments) -> tuple[_Edit, ...] | None:
    return parts.edits if isinstance(parts, DiffPreview) else None


def _focus_replacements(lines: list[theme.Fragments], width: int, mark: str, edits: tuple[_Edit, ...] | None) -> None:
    """Slide matching diff rows past a long shared prefix to show the first edit."""
    from .console_hints import fit_left

    if width < 5:
        return
    if edits is None:
        # Plain fragments can only describe replacements within their visible rows.
        source = [row[1][1] if len(row) == 2 and row[0][0] == "class:muted" and
                  row[1][0] in {"class:diff.del", "class:diff.add"} else "" for row in lines]
        edits = tuple(_replacements(source, range(len(source))))
    for edit in edits:
        rows = [lines[i] for i in edit.rows]
        room = width - max(theme.cells(row[0][1]) for row in rows) - 1
        _, first = rows[0][1]
        common = first[1:1 + edit.shared_chars]
        keep = max(room // 3, room - edit.tail_cells)
        if room < 4 or theme.cells(common) <= max(room // 2, keep):
            continue
        prefix = fit_left([("", common)], keep, ellipsis=mark)
        shown = "".join(text for _, text in prefix)
        for row in rows:
            style, text = row[1]
            row[1] = (style, text[0] + shown + text[1 + edit.shared_chars:])


def _preview_lines(fragments: theme.Fragments, width: int, rows: int, m: theme.Mode) -> list[theme.Fragments]:
    """Keep the supplied header and last code lines within the available screen."""
    if not fragments or width < 2 or rows < 2:
        return []
    from .console_hints import fit_fragments

    lines: deque[theme.Fragments] = deque(maxlen=7)
    header: theme.Fragments | None = None
    line: theme.Fragments = []
    for style, text in fragments:
        chunks = text.split("\n")
        for index, chunk in enumerate(chunks):
            if chunk:
                line.append((style, chunk))
            if index < len(chunks) - 1:
                if header is None:
                    header = line
                else:
                    lines.append(line)
                line = []
    if line:
        if header is None:
            header = line
        else:
            lines.append(line)
    if header is None:
        return []
    room = min(7, rows - 2)
    heading = _fit_preview_heading(header, width - 1, m)
    if not room:
        return [heading]
    mark = "…" if m.unicode else "."
    code = list(lines)
    _fit_preview_numbers(code, width - 1)
    _focus_replacements(code, width - 1, mark, _edits(fragments))
    return [heading, *(fit_fragments(parts, width - 1, ellipsis=mark) for parts in code[-room:])]


class _PreviewStream:
    """Deliver a complete VT frame before its rows are counted or the terminal is reused."""

    def __init__(self, stream, *, defer_flush=False):
        self.stream = stream
        self.defer_flush = defer_flush

    def __getattr__(self, name):
        return getattr(self.stream, name)

    @property
    def buffer(self):
        # prompt_toolkit prefers bytes when the stream exposes a buffer.
        return _PreviewStream(self.stream.buffer)

    def write(self, data):
        sent = 0
        while sent < len(data):
            remaining = data[sent:]
            try:
                try:
                    written = self.stream.write(remaining)
                except InterruptedError:
                    written = self.stream.write(remaining)
            except OSError as error:
                # prompt_toolkit otherwise treats an interrupted write as delivered.
                raise OSError("Interrupted preview output") from error
            if not written or not 0 < written <= len(remaining):
                raise OSError("Incomplete preview output")
            sent += written
        return sent

    def flush(self) -> None:
        if not self.defer_flush:
            self.stream.flush()


class Waiting:
    """Context manager that draws the active indicator while the main thread waits.

    ``with Waiting("Consultando codex"):`` — after ``delay`` a daemon thread redraws the
    line at 10 fps; on exit (also on Ctrl+C) the line is erased and the cursor shown.
    ``paused()`` erases it and holds the drawing while the main thread prompts.
    """

    def __init__(self, label: str, *, prompt: bool = False, stream=None, output=None, m: theme.Mode | None = None,
                 clock=time.monotonic, wait=None, delay: float = DELAY, interval: float = INTERVAL):
        self.label = tr(label.removesuffix(_CANCEL_SUFFIX))
        self.clock, self.delay, self.interval = clock, delay, interval
        self.prompt = prompt
        if stream is None:
            stream = getattr(output, "stdout", None) or sys.stdout
        self._stream = stream
        self.m = theme.mode(stream) if m is None else m
        self.output = output
        if output is None and self.m.rich and not in_ci():
            self.output = theme._color_output(stream, self.m)
        self._buffered = False
        self._vt_stream = None
        if self.output is not None:
            from prompt_toolkit.output import Output
            from prompt_toolkit.output.vt100 import Vt100_Output

            self._buffered = isinstance(self.output, Output)
            if type(self.output) is Vt100_Output:
                # Keep the caller's output and stdout untouched, including their buffers.
                vt = self.output
                self._vt_stream = vt.stdout
                self.output = Vt100_Output(_PreviewStream(vt.stdout, defer_flush=True), vt.get_size, term=vt.term,
                                           default_color_depth=vt.default_color_depth,
                                           enable_bell=vt.enable_bell, enable_cpr=vt.enable_cpr)
            elif os.name == "nt":
                from prompt_toolkit.output.windows10 import Windows10_Output

                if type(self.output) is Windows10_Output:
                    # Flush while Windows still has virtual terminal processing enabled.
                    self.output = Windows10_Output(_PreviewStream(self.output.stdout),
                                                   default_color_depth=self.output.default_color_depth)
        self.static = reduced_motion()
        self._lock = threading.Lock()  # State updates must not wait for a stalled terminal.
        self._output_lock = threading.Lock()  # Serialize whole frames, including slow flushes.
        self._screen_lock = threading.Lock()  # Keep cursor operations and their row counts together.
        self._stop = threading.Event()
        self._refresh = threading.Event()
        self._wait = wait or self._stop.wait
        self._drawn = self._paused = False
        self._drawn_lines = 0
        self._preview: theme.Fragments = []
        self._pending_preview: Callable[[], theme.Fragments | None] | None = None
        self._preview_changed = False
        self._last_size: tuple[int, int] | None = None
        self._thread: threading.Thread | None = None
        self._start = 0.0
        self._t = 0
        self._usual: str | None = None  # the label to bring back after a notice

    def interrupt(self, notice: str | None) -> None:
        """Show a notice in the place of the label, or the label again."""
        usual = self._usual
        if notice is not None:
            self._usual = self.label if usual is None else usual
            self.set_label(notice)
        elif usual is not None:
            self._usual = None
            self.set_label(usual)

    def set_label(self, label: str) -> None:
        with self._lock:
            if label == self.label:
                return
            self.label = label
            if self.static:
                self._refresh.set()

    def defer_preview(self, build: Callable[[], theme.Fragments | None] | None) -> None:
        """Keep at most one pending draft for the next frame, or cancel it on close."""
        with self._lock:
            if self.active and self._thread is not None and not self._stop.is_set():
                self._pending_preview = build

    def _replace_preview(self, fragments: theme.Fragments | None) -> bool:
        self._pending_preview = None
        if fragments is None or (fragments == self._preview and _edits(fragments) == _edits(self._preview)):
            return False
        self._preview = copy(fragments)
        self._preview_changed = True
        return True

    def preview(self, fragments: theme.Fragments) -> None:
        """Replace the temporary preview; the first line is its already-safe heading."""
        with self._lock:
            if not self.active or self._thread is None or self._stop.is_set():
                return
            if not self._replace_preview(fragments):
                return
        try:
            self.tick()  # Show even a preview produced immediately before exit.
        except Exception:  # noqa: BLE001 - decoration must not interrupt the operation
            self._pause_drawing()

    @property
    def active(self) -> bool:
        return self.output is not None

    def __enter__(self):
        if self.active:
            finish_pending(self._stream)
            self._start = self.clock()
            self._thread = threading.Thread(target=self._loop, name="anaconda-progress", daemon=True)
            try:
                _hide_typed_keys()
                self._thread.start()
                _current.append(self)
            except RuntimeError as error:
                self.__exit__()  # The worker may already be drawing.
                # On CPython an interrupted Thread.start() can fail again while releasing its condition lock.
                if isinstance(error.__context__, KeyboardInterrupt):
                    raise error.__context__ from None
                # Failure to start a worker alone does not prevent the command.
                self._thread = None
                self.output = None
            except BaseException:
                self.__exit__()
                raise
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._refresh.set()
        if self in _current:
            _current.remove(self)
        try:
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=1)
        finally:
            with self._lock:
                self._pending_preview = None
                self._preview = []
            if self.active:
                _show_typed_keys()
            self._pause_drawing(closing=True)

    def _loop(self) -> None:
        try:
            if self._wait(self.delay):
                return
            while True:
                self._refresh.clear()
                if self._stop.is_set():
                    return
                self.tick()
                if self.static:
                    # A still frame only needs updating for new code or a resize.
                    while not self._refresh.wait(max(self.interval, 0.1)):
                        if self._pending_preview is not None:
                            break
                        try:
                            size = self.output.get_size()
                            if (size.columns, size.rows) != self._last_size:
                                break
                        except Exception:  # noqa: BLE001 - a missing terminal size needs no redraw
                            pass
                elif self._wait(self.interval):
                    return
        except Exception:  # noqa: BLE001 - a drawing failure must never surface as a traceback
            self._pause_drawing()

    def _pause_drawing(self, *, closing: bool = False) -> None:
        """An interrupted writer or the next foreground output can finish the last frame."""
        if not self._output_lock.acquire(blocking=not closing):
            _unfinished[id(self._stream)] = self
            return
        try:
            with self._screen_lock:
                self._restore_cursor(closing=closing)
        finally:
            self._output_lock.release()

    def _restore_cursor(self, *, closing: bool) -> None:
        # A slow flush can outlive __exit__. Only one caller may erase these rows.
        with self._lock:
            if not self.active or self._paused:
                return
            self._paused = True
        if not closing:
            _show_typed_keys()
        with suppress(Exception):
            self._erase()
        with suppress(Exception):
            self.output.show_cursor()
            self.output.flush()
            if self._vt_stream is not None:
                self._vt_stream.flush()

    def _width(self) -> int:
        try:
            columns = self.output.get_size().columns
        except Exception:  # noqa: BLE001 - no size: keep the width known at the start
            return self.m.width
        return max(1, min(columns, theme.MAX_WIDTH))

    def tick(self) -> None:
        """Draw the current frame (the static line under reduced motion)."""
        # Parse outside the output lock. Newer events take precedence over this snapshot.
        pending = self._pending_preview
        if pending is not None:
            ready = pending()
        try:
            with self._output_lock:
                with self._lock:
                    if not self.active or self._paused or self._stop.is_set():
                        return
                    if pending is not None and pending is self._pending_preview:
                        self._replace_preview(ready)
                    preview, changed = self._preview, self._preview_changed
                    self._preview_changed = False
                self._draw_frame(preview, changed)
        finally:
            # Check after unlocking so exit cannot miss the handoff.
            if self._stop.is_set():
                self._pause_drawing(closing=True)

    def _draw_frame(self, preview: theme.Fragments, changed: bool) -> None:
        fragments = spinner_frame(self._t, self.clock() - self._start, self._width(), self.m, self.label,
                                  static=self.static, prompt=self.prompt)
        keep_preview = False
        try:
            size = self.output.get_size()
            keep_preview = (self._drawn and not changed and self._last_size == (size.columns, size.rows))
            self._last_size = (size.columns, size.rows)
            lines = [] if keep_preview else _preview_lines(preview, size.columns, size.rows, self.m)
        except Exception:  # noqa: BLE001 - a terminal without a size still gets its indicator
            lines = []
        with self._screen_lock:
            if self._stop.is_set():
                return
            self._t += 1
            self._erase(keep_preview=keep_preview)
            self._drawn = True
            if self._stop.is_set():
                return
            self.output.hide_cursor()
        for line in lines:
            self._send(line)
            self._send()
        self._send(fragments)

    def _send(self, fragments=None) -> None:
        """Hand off the screen only after the write and the corresponding row count agree."""
        with self._screen_lock:
            if self._stop.is_set():
                return
            if fragments is None:
                self.output.write("\r\n")
            else:
                self._write(fragments)
            if self._buffered:
                self.output.flush()  # prompt_toolkit queues even plain text until this call.
            if fragments is None:
                self._drawn_lines += 1
        if self._vt_stream is not None:
            self._vt_stream.flush()
        elif not self._buffered:
            self.output.flush()

    def _write(self, fragments) -> None:
        if self.m.color:
            from prompt_toolkit.formatted_text import FormattedText
            from prompt_toolkit.shortcuts import print_formatted_text
            print_formatted_text(FormattedText(fragments), end="", output=self.output, style=theme.STYLE,
                                 include_default_pygments_style=False)
        else:
            self.output.write("".join(text for _, text in fragments).replace("\n", "\r\n"))

    def _erase(self, *, keep_preview: bool = False) -> None:
        if self._drawn:
            # Flush together with the next frame or cursor restoration to avoid a blank flash.
            if os.name == "nt":
                from prompt_toolkit.output.win32 import Win32Output
                native_windows = isinstance(self.output, Win32Output)
            else:
                native_windows = False

            def erase_line():
                self.output.write_raw("\r")
                if native_windows:  # Native console cursor methods bypass the buffered write.
                    self.output.flush()
                self.output.erase_end_of_line()

            erase_line()
            while self._drawn_lines and not keep_preview:
                self.output.cursor_up(1)
                self._drawn_lines -= 1
                erase_line()
            self._drawn = False

    @contextmanager
    def paused(self):
        """Erase the line and hold the drawing (e.g. while ``input()`` asks for confirmation)."""
        self._pause_drawing()
        try:
            yield
        finally:
            with self._output_lock:
                self._paused = self._stop.is_set()
                if self.active and not self._paused:
                    _hide_typed_keys()
                if self.static:
                    self._refresh.set()


INTRO_FRAMES = 7  # six strides, then the static rule
INTRO_INTERVAL = 0.06
RULE_CELLS = 64


def intro_allowed(m: theme.Mode) -> bool:
    """The opening plays only on an interactive colour terminal, 40+ columns, with motion allowed."""
    try:
        ttys = sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, OSError, ValueError):
        return False
    return ttys and m.rich and m.color and m.unicode and m.width >= 40 and not in_ci() and not reduced_motion()


def intro_frames(width: int, m: theme.Mode) -> list[list[tuple[str, str]]]:
    """A snake draws the opening rule up to the gold pellet, leaving the last column free."""
    rule = max(0, min(width - 1, RULE_CELLS))
    line = theme.glyph("rule", m)
    length = min(11, max(1, rule - 2))
    travel = max(0, rule - length)
    frames = []
    for k in range(INTRO_FRAMES - 1):
        position = travel * k // (INTRO_FRAMES - 2)
        run = _snake_run(position, rule, length, m)
        frames.append([("class:muted", line * position), *run[position:]])
    frames.append([("class:muted", line * rule)])
    return frames


def farewell(m: theme.Mode, commands: int, minutes: int) -> list[tuple[str, str]]:
    """A perched crow and the session counts, omitting zero values."""
    counts = [tr(f"{commands} command{'s' if commands != 1 else ''}") if commands else "",
              f"{minutes} min" if minutes else ""]
    counts = f" {theme.glyph('dot', m)} ".join(item for item in counts if item)
    shades = theme.scales(len(counts))
    return [("", "  "), ("class:accent", theme.glyph("crow", m)), ("", "  " + tr("Goodbye.")),
            *([("", "  ")] if counts else []), *((f"class:{style}", char) for style, char in zip(shades, counts)),
            ("", "\n")]
