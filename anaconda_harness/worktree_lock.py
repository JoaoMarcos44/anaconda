"""Coordinate Git's shared worktree registry without holding a lock during a checkout or test."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import time


def _wait(acquire: Callable[[], bool], timeout: float, remaining: Callable[[], float] | None) -> None:
    end = time.monotonic() + timeout
    while not acquire():
        delay = end - time.monotonic()
        if remaining is not None:
            delay = min(delay, remaining())
        if delay <= 0:
            raise TimeoutError("Git worktree registry is busy.")
        time.sleep(min(delay, 0.025))


@contextmanager
def worktree_lock(common: Path, *, timeout: float, remaining: Callable[[], float] | None = None) -> Iterator[None]:
    """Use the common Git directory as identity, even when called from a linked checkout."""
    if os.name == "nt":
        with _windows_mutex(common, timeout, remaining):
            yield
        return

    import fcntl
    descriptor = os.open(common, os.O_RDONLY | os.O_DIRECTORY)

    def acquire():
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    try:
        _wait(acquire, timeout, remaining)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def _windows_mutex(common, timeout, remaining):
    import ctypes
    from ctypes import wintypes
    from hashlib import sha256

    # No lock files or checkout paths in the Windows object namespace.
    key = sha256(os.fsencode(os.path.normcase(common.resolve(strict=True)))).hexdigest()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.ReleaseMutex.restype = kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateMutexW(None, False, "Local\\ANACONDA-worktrees-" + key)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())

    def acquire():
        status = kernel.WaitForSingleObject(handle, 0)
        if status in (0, 0x80):  # Acquired, including an abandoned mutex.
            return True
        if status == 0x102:  # WAIT_TIMEOUT
            return False
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        _wait(acquire, timeout, remaining)
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)
