"""Cross-process exclusion for operations using a review profile."""
from collections.abc import Callable
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from functools import cache
import os
from pathlib import Path
import stat
import tempfile
import time

from .bounded_io import discard, when_free


_BUSY = "Outro ANACONDA está usando este projeto agora. Espere ele terminar e tente de novo."
_LONGEST_WAIT = 20 * 60  # longer than the longest request and its tests
_PATIENT: ContextVar[bool] = ContextVar("anaconda_waits_for_the_profile", default=False)
_HELD: set[Path] = set()


def _open_lock(path: Path) -> int:
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if os.name == "nt":
            # The Windows CRT can follow a dangling symlink with O_CREAT|O_EXCL.
            # On Windows rename refuses an existing name, including a reparse point.
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".anaconda-lock-", delete=False) as stream:
                    temporary = Path(stream.name)
                with suppress(FileExistsError):
                    when_free(lambda: temporary.rename(path))
            finally:
                if temporary is not None:
                    discard(temporary)
        else:
            try:
                return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
        info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("O bloqueio do Ledger exige um arquivo regular privado.")
    return os.open(path, flags)


def ignore_default_profile(data_dir: Path) -> None:
    """The default ``.anaconda/`` folder holds local history: keep it out of Git (never overwrite a file)."""
    if data_dir.name != ".anaconda":
        return
    try:
        with (data_dir / ".gitignore").open("x", encoding="utf-8", newline="\n") as handle:
            handle.write("*\n")
    except OSError:  # already there (kept as is) or not writable: the history itself is what matters
        pass


@cache
def _windows_lock_file():
    import ctypes
    from ctypes import wintypes
    lock = ctypes.WinDLL("kernel32", use_last_error=True).LockFile
    lock.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
    lock.restype = wintypes.BOOL
    return lock


def _take(handle) -> None:
    handle.seek(0)
    if os.name == "nt":
        import ctypes
        import msvcrt
        # Lock the same byte as older clients. The CRT may discard the
        # Windows error, making a busy profile indistinguishable from an I/O failure.
        if not _windows_lock_file()(msvcrt.get_osfhandle(handle.fileno()), 0, 0, 1, 0):
            code = ctypes.get_last_error()
            if code == 33:  # ERROR_LOCK_VIOLATION
                raise BlockingIOError(_BUSY)
            raise ctypes.WinError(code)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _taken_later(handle, *, remaining: Callable[[], float] | None = None) -> bool:
    """Wait for the other program, and say so. Ctrl+C gives up."""
    from . import motion
    from .display import activity
    notice, deadline = "Another ANACONDA is using this project. Waiting for its turn", time.monotonic() + _LONGEST_WAIT
    if not motion.notice(notice):
        activity(notice)
    try:
        while (left := deadline - time.monotonic()) > 0:
            delay = 0.2 if remaining is None else min(0.2, left, remaining())
            if delay <= 0:
                return False
            time.sleep(delay)
            if remaining is not None and (remaining() <= 0 or time.monotonic() >= deadline):
                return False
            with suppress(BlockingIOError):
                _take(handle)
                return True
        return False
    finally:
        motion.notice(None)


@contextmanager
def patient():
    """In the console, a second window of the same project waits instead of losing the question."""
    token = _PATIENT.set(True)
    try:
        yield
    finally:
        _PATIENT.reset(token)


@contextmanager
def audit_lock(data_dir: Path, *, remaining: Callable[[], float] | None = None):
    """One live provider invocation per ledger directory; the OS releases on exit."""
    if data_dir.is_symlink() or data_dir.is_junction():
        raise ValueError("O diretório do Ledger não pode ser um link simbólico ou uma junção.")
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    ignore_default_profile(data_dir)
    path = data_dir / ".anaconda.lock"
    with os.fdopen(_open_lock(path), "r+b") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not os.path.samestat(opened, path.lstat()):
            raise ValueError("O arquivo de bloqueio do Ledger mudou.")
        # The same profile can be reached through both a relative and an absolute path.
        key = path.resolve(strict=True)
        try:
            _take(handle)
        except BlockingIOError as exc:
            # The same program would wait for itself for ever.
            options = {"remaining": remaining} if remaining is not None else {}
            if not _PATIENT.get() or key in _HELD or not _taken_later(handle, **options):
                raise ValueError(_BUSY) from exc
        _HELD.add(key)
        try:
            yield
        finally:
            _HELD.discard(key)

