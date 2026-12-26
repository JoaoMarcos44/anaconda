"""A single hidden question, isolated from the active conversation and Git context."""
from __future__ import annotations

from contextlib import contextmanager
import getpass
import os
import sys
import time
import warnings

from . import console_ui, prompt_privacy, terminal_chat
from .conversation import Conversation
from .display import Cancelled, safe_text
from .i18n import tr
from .review import DESTINATIONS
from .terminal_views import _working, client_missing
from .theme import Field, Note, emit


_NO_TTY = "Private input needs an interactive terminal with echo disabled. Nothing was sent."


# A console can deliver the rest of a multiline paste after getpass returns.
# Wait for a short pause even if scheduling splits the paste across key batches.
_QUIET_MS = 100


def _finish_paste(flush, ready) -> None:
    deadline = time.monotonic() + 1.0
    while True:
        flush()
        if not ready(_QUIET_MS):
            return
        if time.monotonic() >= deadline:
            raise OSError("Continuous terminal input")


def _finish_windows_paste(fd: int) -> None:
    import ctypes
    from ctypes.wintypes import DWORD, HANDLE
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = HANDLE(msvcrt.get_osfhandle(fd))

    def flush():
        if not kernel.FlushConsoleInputBuffer(handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def ready(milliseconds):
        result = kernel.WaitForSingleObject(handle, DWORD(milliseconds))
        if result not in (0, 258):  # WAIT_OBJECT_0, WAIT_TIMEOUT
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0

    _finish_paste(flush, ready)


@contextmanager
def _hidden_line():
    if os.name == "nt":
        # FlushConsoleInputBuffer needs write access, even if stdin is read-only.
        fd = os.open("CONIN$", os.O_RDWR | os.O_BINARY)
        try:
            yield
        finally:
            try:
                _finish_windows_paste(fd)
            finally:
                os.close(fd)
        return

    import select
    import termios
    import tty

    try:
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        quiet = saved.copy()
        quiet[3] &= ~(termios.ECHO | termios.ECHONL)
        try:
            termios.tcsetattr(fd, termios.TCSAFLUSH, quiet)
            try:
                yield
            finally:
                # Make even an unfinished second line visible to select, never to the screen.
                tty.setcbreak(fd, termios.TCSANOW)
                _finish_paste(lambda: termios.tcflush(fd, termios.TCIFLUSH),
                              lambda ms: select.select([fd], [], [], ms / 1000)[0])
        finally:
            termios.tcsetattr(fd, termios.TCSAFLUSH, saved)
    except termios.error:
        raise OSError("Terminal mode unavailable") from None


def read_hidden() -> str:
    """Never accept getpass's ordinary, echoed stdin fallback."""
    if not console_ui.interactive_terminal():
        raise ValueError(_NO_TTY)
    try:
        with _hidden_line(), warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(tr("Hidden question (one line): "))
    except (AttributeError, OSError, ValueError, getpass.GetPassWarning):
        raise ValueError(_NO_TTY) from None


def ask(session, *, authorized: bool) -> None:
    from .terminal import _confirm_send, client_present
    if not console_ui.interactive_terminal():
        raise ValueError(_NO_TTY)
    console_ui.discard_pending_input()
    try:
        settings = session.chat_settings()
        if not client_present(settings.provider):
            raise ValueError(client_missing(settings.provider))
        emit(Field("Chat destination", DESTINATIONS[settings.provider]), Field("Model", safe_text(settings.model), data=True),
             Note("Private question. No chat history or Git sources. Only text outside [private]...[/private] goes to the provider.", "info"))
        question = prompt_privacy.without_private(read_hidden())
    finally:
        console_ui.discard_pending_input()
    if not authorized and not _confirm_send():
        raise Cancelled("Cancelado. Nada foi enviado.")
    chat = Conversation()
    try:
        with prompt_privacy.private_turn(), _working("Preparing question", prompt=True):
            result = chat.ask(question, settings, confirm=lambda _: True, data_dir=session.data_dir)
    finally:
        chat.clear()
    terminal_chat.show_once(result, withheld=result.get("answer_withheld") or prompt_privacy.sensitive(result["answer"]))
