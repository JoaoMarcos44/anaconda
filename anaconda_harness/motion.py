"""A pixel snake for prompts and the crow for the rest of the console.

Motion happens only on a real terminal (rich mode) and never with ``CI``,
``ANACONDA_REDUCED_MOTION`` or ``ANACONDA_NO_ANIMATION`` set: reduced motion shows one
static line, plain output shows nothing. Every frame is one line, at most ``width``
cells, drawn only with prompt_toolkit ``Output`` methods; the final state is always
the static layout (or an erased line).
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
import os
import sys
import threading
import time

from . import theme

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
DELAY = 0.3  # a quick operation draws nothing
INTERVAL = 0.1  # 10 fps
HINT = "Ctrl+C cancela"
_MOTION_ENV = ("ANACONDA_REDUCED_MOTION", "ANACONDA_NO_ANIMATION")
_CANCEL_SUFFIX = " · Ctrl+C cancela"
_current: list["Waiting"] = []


def announce(message: str) -> bool:
    """Show the message on the active progress line, if present."""
    if not _current:
        return False
    from .display import safe_text
    _current[-1].set_label(safe_text(message).removesuffix(_CANCEL_SUFFIX))
    return True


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


def snake_frame(t: int, m: theme.Mode, *, compact: bool = False) -> list[tuple[str, str]]:
    """A fixed-width game icon with a green snake and a gold pellet."""
    if m.unicode:
        frames = _SNAKE_SMALL if compact else _SNAKE
    else:
        frames = _SNAKE_SMALL_ASCII if compact else _SNAKE_ASCII
    return [("class:scale.4" if cell in "▪*" else "class:accent", cell) for cell in frames[t % len(frames)]]


def elapsed_label(seconds: float) -> str:
    """Nothing below 1 s, ``12 s`` below a minute, then ``1 min 05 s``."""
    if seconds < 1:
        return ""
    whole = int(seconds)
    if whole < 60:
        return f"{whole} s"
    return f"{whole // 60} min {whole % 60:02d} s"


def spinner_frame(t: int, elapsed: float, width: int, m: theme.Mode, label: str = "Aguardando",
                  *, static: bool = False, prompt: bool = False) -> list[tuple[str, str]]:
    """Keep the last column free so the terminal never wraps the status onto another line."""
    from .console_ui import _fit_fragments

    def fit(parts):
        return _fit_fragments(parts, width - 1, ellipsis="…" if m.unicode else ".")

    label = label.removesuffix(_CANCEL_SUFFIX)
    when = elapsed_label(elapsed)
    icon = snake_frame(0 if static else t, m) if prompt else [("class:accent", crow(None if static else t, m))]
    if static:
        parts = [*icon, ("", f"  {label}{theme.glyph('ellipsis', m)}")]
    else:
        gap = " " if width < 24 else "  "
        parts = [("", gap), *icon]
        room = width - 1 - 2 * len(gap) - sum(theme.cells(text) for _, text in icon)
        duration = f" {theme.glyph('dot', m)} {when}" if when else ""
        label_room = room - theme.cells(duration)
        if label_room >= min(6, theme.cells(label)):
            parts.append(("", gap))
            parts += _fit_fragments([("", label)], label_room, ellipsis="…" if m.unicode else ".")
            if duration:
                parts.append(("class:muted", duration))
        elif when:
            if len(when) > room:
                minutes, seconds = divmod(int(elapsed), 60)
                when = f"{minutes}:{seconds:02d}" if minutes else f"{seconds}s"
            if len(when) <= room:
                parts.append(("class:muted", gap + when))
    used = theme.cells("".join(text for _, text in parts))
    if width >= 40 and used + 2 + len(HINT) <= width and HINT not in label:  # the label may already say it
        parts += [("", " " * (width - used - len(HINT) - 1)), ("class:muted", HINT)]
    return fit(parts)


class Waiting:
    """Context manager that draws the active indicator while the main thread waits.

    ``with Waiting("Consultando codex"):`` — after ``delay`` a daemon thread redraws the
    line at 10 fps; on exit (also on Ctrl+C) the line is erased and the cursor shown.
    ``paused()`` erases it and holds the drawing while the main thread prompts.
    """

    def __init__(self, label: str, *, prompt: bool = False, stream=None, output=None, m: theme.Mode | None = None,
                 clock=time.monotonic, wait=None, delay: float = DELAY, interval: float = INTERVAL):
        self.label, self.clock, self.delay, self.interval = label, clock, delay, interval
        self.prompt = prompt
        stream = sys.stdout if stream is None else stream
        self.m = theme.mode(stream) if m is None else m
        self.output = output
        if output is None and self.m.rich and not in_ci():
            self.output = theme._color_output(stream, self.m)
        self.static = reduced_motion()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._refresh = threading.Event()
        self._wait = wait or self._stop.wait
        self._drawn = self._paused = False
        self._thread: threading.Thread | None = None
        self._start = 0.0
        self._t = 0

    def set_label(self, label: str) -> None:
        with self._lock:
            if label == self.label:
                return
            self.label = label
            if self.static:
                self._refresh.set()

    @property
    def active(self) -> bool:
        return self.output is not None

    def __enter__(self):
        if self.active:
            self._start = self.clock()
            self._thread = threading.Thread(target=self._loop, name="anaconda-progress", daemon=True)
            try:
                self._thread.start()
                _current.append(self)
            except RuntimeError:  # The command can still run without a progress line.
                self._thread = None
                self.output = None
            except KeyboardInterrupt:
                # A thread can already be running when start() is interrupted.
                self.__exit__()
                raise
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._refresh.set()
        if self in _current:
            _current.remove(self)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1)
        self._pause_drawing()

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
                    # A confirmation can erase the line, or still be open when the delay expires.
                    self._refresh.wait()
                elif self._wait(self.interval):
                    return
        except Exception:  # noqa: BLE001 - a drawing failure must never surface as a traceback
            self._pause_drawing()

    def _pause_drawing(self) -> None:
        """Release the cursor for confirmation or exit, even if the line cannot be erased."""
        with self._lock:
            self._paused = True
            if not self.active:
                return
            with suppress(Exception):
                self._erase()
            with suppress(Exception):
                self.output.show_cursor()
                self.output.flush()

    def _width(self) -> int:
        try:
            columns = self.output.get_size().columns
        except Exception:  # noqa: BLE001 - no size: keep the width known at the start
            return self.m.width
        return max(theme.MIN_WIDTH, min(columns, theme.MAX_WIDTH))

    def tick(self) -> None:
        """Draw the current frame (the static line under reduced motion)."""
        with self._lock:
            if not self.active or self._paused or self._stop.is_set() and self._thread is not None:
                return
            fragments = spinner_frame(self._t, self.clock() - self._start, self._width(), self.m, self.label,
                                      static=self.static, prompt=self.prompt)
            self._t += 1
            self._erase()
            self.output.hide_cursor()
            self._write(fragments)
            self._drawn = True

    def _write(self, fragments) -> None:
        if self.m.color:
            from prompt_toolkit.formatted_text import FormattedText
            from prompt_toolkit.shortcuts import print_formatted_text
            print_formatted_text(FormattedText(fragments), end="", output=self.output, style=theme.STYLE,
                                 include_default_pygments_style=False)
        else:
            self.output.write("".join(text for _, text in fragments))
        self.output.flush()

    def _erase(self) -> None:
        if self._drawn:
            self.output.write_raw("\r")
            self.output.erase_end_of_line()
            self.output.flush()
            self._drawn = False

    @contextmanager
    def paused(self):
        """Erase the line and hold the drawing (e.g. while ``input()`` asks for confirmation)."""
        self._pause_drawing()
        try:
            yield
        finally:
            with self._lock:
                self._paused = False
                if self.static:
                    self._refresh.set()


INTRO_FRAMES = 7  # six frames in flight, then the static rule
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
    """The crow crosses the opening rule, leaving the last column free."""
    rule = min(width - 1, RULE_CELLS)
    line = theme.glyph("rule", m)
    travel = rule - theme.cells(crow(0, m))
    frames = []
    for k in range(INTRO_FRAMES - 1):
        position = travel * k // (INTRO_FRAMES - 2)
        frames.append([("class:muted", line * position), ("class:accent", crow(k, m))])
    frames.append([("class:muted", line * rule)])
    return frames


def farewell(m: theme.Mode, commands: int, minutes: int) -> list[tuple[str, str]]:
    """A perched crow and the session counts, omitting zero values."""
    counts = [f"{commands} comando{'s' if commands != 1 else ''}" if commands else "", f"{minutes} min" if minutes else ""]
    counts = f" {theme.glyph('dot', m)} ".join(item for item in counts if item)
    shades = theme.scales(len(counts))
    return [("", "  "), ("class:accent", theme.glyph("crow", m)), ("", "  Até logo."),
            *([("", "  ")] if counts else []), *((f"class:{style}", char) for style, char in zip(shades, counts)),
            ("", "\n")]
