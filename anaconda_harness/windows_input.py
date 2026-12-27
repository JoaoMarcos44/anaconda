"""Keys of the Windows console, with a pasted text in one piece.

The console gives a paste as ordinary keys, up to 1,024 letters at a time. The line breaks of a long error then look like Enter when
one of them comes alone, and half of the error would be sent. A person does not press the next key 25 milliseconds after Enter.
"""
from __future__ import annotations

import time

from prompt_toolkit.key_binding import KeyPress
from prompt_toolkit.keys import Keys

from .display import whole_characters

_GAP_MS = 25
_LONGEST_SECONDS = 10.0
_BATCH_KEYS = 32  # Keep short bursts of typing as keystrokes, even on a busy console.
_BREAKS = (Keys.ControlM, Keys.ControlJ)


def _is_text(key: KeyPress) -> bool:
    return not isinstance(key.key, Keys)


def _pasted(keys: list[KeyPress], *, tabs: bool = False) -> list[KeyPress]:
    """The keys with each run of letters and line breaks as one paste."""
    found: list[KeyPress] = []
    data: list[str] = []
    for key in [*keys, None]:
        if key is not None and (_is_text(key) or key.key in _BREAKS or tabs and key.key == Keys.ControlI):
            data.append(key.data)
            continue
        if data:
            # The two halves of an emoji can come in different readings.
            text = whole_characters("".join(data))
            found.append(KeyPress(Keys.BracketedPaste, text))
            data = []
        if key is not None:
            found.append(key)
    return found


class PasteReader:
    """Join the keys that come together. `read` gives the keys that wait, and `wait(ms)` tells whether something came."""

    def __init__(self, read, wait, clock=time.monotonic):
        self._read, self._wait, self._clock = read, wait, clock
        self._last_paste = -1.0

    def keys(self) -> list[KeyPress]:
        keys = list(self._read())
        started = last = self._clock()
        after_paste = started - self._last_paste < 2 * _GAP_MS / 1000
        if sum(map(_is_text, keys)) < 2 and not any(key.key in _BREAKS for key in keys) and not (after_paste and keys):
            return keys  # one key that a person typed
        while self._wait(_GAP_MS) and self._clock() - started < _LONGEST_SECONDS:
            if more := list(self._read()):
                keys += more
                last = self._clock()
            elif self._clock() - last > _GAP_MS / 1000:
                break  # only the release of the keys, or the mouse
        breaks, text = any(key.key in _BREAKS for key in keys), any(map(_is_text, keys))
        tabs = False
        if text and any(key.key == Keys.ControlI for key in keys):
            # Excel separates cells with Tab. Completion would swallow the separator
            # before the editor can check a password column. Preserve ordinary shortcuts.
            from .prompt_privacy import ends_in_field
            cells = "".join(key.data for key in keys).split("\t")
            tabs = (breaks and len(cells) > 2) or any(b and ends_in_field(a) for a, b in zip(cells, cells[1:]))
            if tabs and not breaks:
                return _pasted(keys, tabs=True)
        if not breaks and len(keys) >= _BATCH_KEYS and all(map(_is_text, keys)):
            # Scanning every prefix of a long one-line paste makes the privacy check quadratic.
            # Do not arm the multiline grace period: a separate Enter still submits the line.
            try:
                line = whole_characters("".join(key.data for key in keys), strict=True)
            except UnicodeDecodeError:
                return keys  # A split pair can still be completed by the next read.
            return [KeyPress(Keys.BracketedPaste, line)]
        if not breaks or not text and not after_paste:
            return keys
        self._last_paste = self._clock()
        return _pasted(keys, tabs=tabs)


def native_input():
    """The console input of prompt_toolkit that reads key records, and never VT text, with the pastes joined."""
    from prompt_toolkit.eventloop.win32 import wait_for_handles
    from prompt_toolkit.input.win32 import ConsoleInputReader, Win32Input, _Win32InputBase

    class _Reader(ConsoleInputReader):
        def __init__(self) -> None:
            super().__init__(recognize_paste=False)
            self._joined = PasteReader(super().read, lambda ms: wait_for_handles([self.handle], timeout=ms) is not None)

        def read(self):
            return iter(self._joined.keys())

    class _NativeWin32Input(Win32Input):
        def __init__(self) -> None:
            _Win32InputBase.__init__(self)  # skip Win32Input's VT probe and VT reader
            self._use_virtual_terminal_input = False  # raw_mode must not enable VT input
            self.console_input_reader = _Reader()

    return _NativeWin32Input()
