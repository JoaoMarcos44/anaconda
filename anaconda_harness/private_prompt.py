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


# A console can deliver the rest of a multiline paste after the hidden line.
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
            # Keys can arrive while resolving the client, after the editor cleared its queue.
            # Like TCSAFLUSH below, discard them before announcing the hidden question.
            _finish_windows_paste(fd)
            try:
                yield
            finally:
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
        quiet[0] = (quiet[0] | termios.ICRNL) & ~(termios.IGNCR | termios.INLCR)
        quiet[3] = (quiet[3] | termios.ICANON | termios.ISIG) & ~(termios.ECHO | termios.ECHONL)
        quiet[6] = saved[6].copy()
        quiet[6][termios.VINTR] = b"\x03"
        quiet[6][termios.VEOF] = b"\x04"
        try:
            termios.tcsetattr(fd, termios.TCSAFLUSH, quiet)
            try:
                yield fd
            finally:
                # Make even an unfinished second line visible to select, never to the screen.
                tty.setcbreak(fd, termios.TCSANOW)
                _finish_paste(lambda: termios.tcflush(fd, termios.TCIFLUSH),
                              lambda ms: select.select([fd], [], [], ms / 1000)[0])
        finally:
            termios.tcsetattr(fd, termios.TCSAFLUSH, saved)
    except termios.error:
        raise OSError("Terminal mode unavailable") from None


def _read_posix(fd: int, prompt: str, stream=None) -> bytes:
    # A canonical read keeps Enter. getpass strips it, making an unfinished line
    # followed by EOF indistinguishable from a submitted question.
    print(prompt, end="", flush=True, file=stream)
    try:
        return prompt_privacy.read_terminal_bytes(fd)
    finally:
        print(flush=True, file=stream)


def read_hidden(prompt: str = "Hidden question (one line): ", *, stream=None) -> str:
    """Never accept getpass's ordinary, echoed stdin fallback."""
    try:
        if not (console_ui.interactive_terminal() if stream is None else sys.stdin.isatty() and stream.isatty()):
            raise ValueError(_NO_TTY)
        with _hidden_line() as fd, warnings.catch_warnings():
            prompt = tr(prompt)
            if fd is None:
                warnings.simplefilter("error", getpass.GetPassWarning)
                return getpass.getpass(prompt)
            line = _read_posix(fd, prompt) if stream is None else _read_posix(fd, prompt, stream)
    except (AttributeError, OSError, ValueError, getpass.GetPassWarning):
        raise ValueError(_NO_TTY) from None
    return prompt_privacy.decode_terminal_line(line)


def ask(session, *, authorized: bool) -> None:
    from .terminal import _confirm_send, client_present
    if not console_ui.interactive_terminal():
        raise ValueError(_NO_TTY)
    console_ui.discard_pending_input()
    try:
        settings = session.send_settings()
        if not client_present(settings.provider):
            raise ValueError(client_missing(settings.provider))
        emit(Field("Chat destination", DESTINATIONS[settings.provider]), Field("Model", safe_text(settings.model), data=True),
             Note("Private question. No chat history or Git sources. Only text outside [private]...[/private] goes to the provider.", "info"))
        question = prompt_privacy.without_private(read_hidden())
    finally:
        console_ui.discard_pending_input()
    if not authorized:
        try:
            if not _confirm_send():
                raise Cancelled("Cancelado. Nada foi enviado.")
        finally:
            # A paste or repeated EOF at the confirmation belongs to this turn.
            console_ui.discard_pending_input()
    send_visible(session, settings, question)


def send_visible(session, settings, question: str) -> None:
    """Send only checked, public text in an isolated conversation."""
    prompt_privacy.check(question)
    chat = Conversation()
    try:
        with prompt_privacy.private_turn(), _working("Preparing question", prompt=True):
            result = chat.ask(question, settings, confirm=lambda _: True, data_dir=session.data_dir)
            session.recover_codex_login_effort()
    finally:
        chat.clear()
    terminal_chat.show_once(result, withheld=result.get("answer_withheld") or prompt_privacy.sensitive(result["answer"]))
