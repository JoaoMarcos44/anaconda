"""Put text in the clipboard of the system, for `/copiar`.

Selecting code in a terminal also takes the margin and the marks of the wrapped lines. Windows is called directly, because its
`clip.exe` guesses the encoding of what it reads. macOS and Linux use the programs that come with the desktop.
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import time
import unicodedata

MAX_TEXT = 1024 * 1024
_MOST_REMOTE = 74_000  # what terminals accept in one OSC 52 sequence
_SECONDS = 5.0
_BIDI = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff")


def clean(text: str) -> str:
    """The text without the controls that a terminal could run when somebody pastes it. Tabs and line breaks stay."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(char for char in text if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cs"} and char not in _BIDI)


def copy(text: str, stream=None) -> bool:
    """Whether the system took the text. The caller offers a file when it did not."""
    if len(text) > MAX_TEXT:
        return False
    try:
        if sys.platform == "win32":
            return _windows(text)
        return _program(text) or _terminal(text, sys.stdout if stream is None else stream)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _program(text: str) -> bool:
    """pbcopy, or a clipboard program of the running desktop."""
    commands = [["pbcopy"]] if sys.platform == "darwin" else [
        *([["wl-copy"]] if os.environ.get("WAYLAND_DISPLAY") else []),
        *([["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]] if os.environ.get("DISPLAY") else []),
        *([["clip.exe"]] if os.environ.get("WSL_DISTRO_NAME") else [])]
    for command in commands:
        if (path := shutil.which(command[0])) is None or not os.path.isabs(path):
            continue
        data = text.replace("\n", "\r\n").encode("utf-16-le") if command[0] == "clip.exe" else text.encode("utf-8")
        # The program stays behind to serve the text, so its outputs must not hold this one.
        done = subprocess.run([path, *command[1:]], input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=_SECONDS, check=False)
        if done.returncode == 0:
            return True
    return False


def _terminal(text: str, stream) -> bool:
    """Ask the terminal itself, which also works through SSH. Only for one that is known to accept it."""
    data = base64.b64encode(text.encode("utf-8")).decode("ascii")
    known = os.environ.get("TERM_PROGRAM") in {"iTerm.app", "WezTerm", "ghostty", "vscode", "rio"} or os.environ.get("TERM", "").startswith(("xterm-kitty", "alacritty", "foot"))
    if not known or len(data) > _MOST_REMOTE or not stream.isatty():
        return False
    stream.write(f"\x1b]52;c;{data}\x07")
    stream.flush()
    return True


def _windows(text: str) -> bool:  # pragma: no cover - only exists on Windows
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, integer, pointer = wintypes.HANDLE, wintypes.DWORD, ctypes.c_int, wintypes.LPVOID
    signatures: tuple = (
        (user32.CreateWindowExW, handle, [dword, wintypes.LPCWSTR, wintypes.LPCWSTR, dword, integer, integer, integer, integer, handle, handle, handle, pointer]),
        (user32.DestroyWindow, wintypes.BOOL, [handle]), (user32.OpenClipboard, wintypes.BOOL, [handle]), (user32.EmptyClipboard, wintypes.BOOL, []),
        (user32.CloseClipboard, wintypes.BOOL, []), (user32.SetClipboardData, handle, [wintypes.UINT, handle]),
        (kernel32.GlobalAlloc, handle, [wintypes.UINT, ctypes.c_size_t]), (kernel32.GlobalLock, pointer, [handle]), (kernel32.GlobalUnlock, wintypes.BOOL, [handle]), (kernel32.GlobalFree, handle, [handle]),
    )
    for function, result, arguments in signatures:
        function.restype, function.argtypes = result, arguments
    data = text.replace("\n", "\r\n").encode("utf-16-le") + b"\0\0"
    # Without a window of its own as the owner, SetClipboardData fails after EmptyClipboard.
    owner = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
    if not owner:
        return False
    try:
        deadline = time.monotonic() + 0.5
        while not user32.OpenClipboard(owner):  # another program can hold it for a moment
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        try:
            user32.EmptyClipboard()
            if not (memory := kernel32.GlobalAlloc(0x0002, len(data))):  # GMEM_MOVEABLE
                return False
            if not (place := kernel32.GlobalLock(memory)):
                kernel32.GlobalFree(memory)
                return False
            ctypes.memmove(place, data, len(data))
            kernel32.GlobalUnlock(memory)
            if user32.SetClipboardData(13, memory):  # CF_UNICODETEXT: the system owns the memory now
                return True
            kernel32.GlobalFree(memory)
            return False
        finally:
            user32.CloseClipboard()
    finally:
        user32.DestroyWindow(owner)
