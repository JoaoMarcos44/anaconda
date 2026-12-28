"""Reclaim a prompt displaced by a vertical ConPTY resize.

Windows can scroll the text up but leave the cursor at its old Y. The
prompt_toolkit erase then starts below the frame. Only repair a move we
can verify against the edges of the preceding frame on this same output.
"""
from __future__ import annotations

import sys
from typing import NamedTuple

if sys.platform == "win32":
    from prompt_toolkit.output.win32 import NoConsoleScreenBufferError

    _UNAVAILABLE = (OSError, ValueError, NoConsoleScreenBufferError)
else:
    _UNAVAILABLE = (OSError, ValueError)


class _Frame(NamedTuple):
    width: int
    rows: int
    top: int
    height: int


def _edge_reader(output):
    """Read only individual border cells, never the text of the editor."""
    import ctypes
    from ctypes import wintypes
    from msvcrt import get_osfhandle

    from prompt_toolkit.win32_types import COORD

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    read = kernel.ReadConsoleOutputCharacterW
    read.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD,
                     COORD, ctypes.POINTER(wintypes.DWORD)]
    read.restype = wintypes.BOOL
    handle = get_osfhandle(output.fileno())
    cell = ctypes.create_unicode_buffer(2)
    count = wintypes.DWORD()

    def matches(x: int, y: int, expected: str) -> bool:
        return (bool(read(handle, cell, 1, COORD(x, y), ctypes.byref(count)))
                and count.value == 1 and cell.value == expected)

    return matches


def _align(output, frame: _Frame) -> None:
    info = output.get_win32_screen_buffer_info()
    view, cursor = info.srWindow, info.dwCursorPosition
    rows = view.Bottom + 1
    # Horizontal reflow and scrolling through history can move arbitrary lines.
    if view.Left or view.Top or view.Right != frame.width or cursor.X or not 4 <= rows < frame.rows:
        return
    top = max(0, rows - frame.height)
    moved = frame.top + frame.height - rows
    if cursor.Y >= rows or not 0 < cursor.Y - top <= moved:
        return
    matches = _edge_reader(output)
    for y in range(top, cursor.Y):
        if y == rows - frame.height:
            if not (matches(0, y, "\u250c") and matches(frame.width - 1, y, "\u2510")
                    and matches(frame.width // 2, y, "\u2500")):
                return
        elif not (matches(0, y, "\u2502") and matches(frame.width - 1, y, "\u2502")):
            return
    # A second resize while reading the edges invalidates this correction.
    check = output.get_win32_screen_buffer_info()
    area, point = check.srWindow, check.dwCursorPosition
    current = area.Left, area.Top, area.Right, area.Bottom, point.X, point.Y
    if current != (0, 0, frame.width, view.Bottom, 0, cursor.Y):
        return
    output.cursor_up(cursor.Y - top)
    output.erase_down()
    output.flush()


def _corners(screen, line, width, left, right):
    row = screen.data_buffer.get(line, {})
    return getattr(row.get(0), "char", "") == left and getattr(row.get(width - 1), "char", "") == right


def watch_frame(app) -> None:
    """Keep only the geometry of the last active prompt. A reset discards it."""
    if not hasattr(app.output, "get_win32_screen_buffer_info"):
        return
    previous = None

    def reset(_):
        nonlocal previous
        previous = None

    def remember(_):
        nonlocal previous
        previous = None
        screen = app.renderer.last_rendered_screen
        if app.is_done or screen is None or screen.height < 4:
            return
        cursor = screen.get_cursor_position(app.layout.current_window)
        if not 0 < cursor.y < screen.height - 1:
            return
        try:
            info = app.output.get_win32_screen_buffer_info()
        except _UNAVAILABLE:
            return
        view = info.srWindow
        top = info.dwCursorPosition.Y - cursor.y
        # The Windows output backend leaves the rightmost column unused.
        if view.Left or view.Top or view.Right < 4 or top < 0 or screen.height > view.Bottom + 1:
            return
        if not _corners(screen, 0, view.Right, "\u250c", "\u2510"):
            return
        # Screen.height may include blank space below the toolbar after growing.
        for line in range(cursor.y + 1, screen.height - 1):
            if _corners(screen, line, view.Right, "\u2514", "\u2518"):
                if top + line + 2 <= view.Bottom + 1:
                    previous = _Frame(view.Right, view.Bottom + 1, top, line + 2)
                break

    def repaint(_):
        saved = previous
        reset(None)
        if saved and not app.is_done and app.renderer.last_rendered_screen is None:
            try:
                _align(app.output, saved)
            except _UNAVAILABLE:
                pass  # A write-only console can still do the usual redraw.

    app.on_reset += reset
    app.after_render += remember
    app.before_render += repaint
