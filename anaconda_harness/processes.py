"""Contain the lifetime of local non-interactive provider processes."""
import atexit
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import errno
import math
import os
from pathlib import Path
import re
import shutil
import signal
from queue import Empty, Queue
import tempfile
from threading import Thread
import time
import subprocess
import sys

from .review import ProviderError


# Windows: access denied to an entry that is being deleted, file in use, locked file, and folder that still has such an entry.
_BUSY_FOLDER = (5, 32, 33, 145)
_DIAGNOSTIC_BYTES = 16 * 1024
_FOLDER = re.compile(r"anaconda-.{1,60}-p(\d{1,10})-\w{1,20}")
_ABANDONED_SECONDS = 6 * 3600
_swept = False


def process_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            if sys.platform.startswith("linux"):
                try:
                    # A zombie still responds to kill(pid, 0) even though it has released the worktree.
                    state = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b") ")[2]
                    return not state.startswith((b"Z ", b"X "))
                except OSError:
                    # The process may have been reaped since the first probe. A missing
                    # or restricted /proc alone does not mean the process is gone.
                    os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    # Avoid os.kill(pid, 0) on Windows because it terminates the process.
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() != 87  # An invalid parameter means the process exited. Access denied implies it is alive.
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def temporary_pid(text: str) -> int | None:
    """Accept only owner IDs that round-trip through the platform's process API."""
    if not re.fullmatch(r"[1-9][0-9]{0,9}", text):
        return None
    pid = int(text)
    return pid if pid <= (0xFFFFFFFF if os.name == "nt" else 0x7FFFFFFF) else None


def _sweep() -> None:
    """Remove the folders of a program that was killed, or whose window was closed. They can hold source code."""
    global _swept
    if _swept:
        return
    _swept, left = True, []
    with suppress(OSError), os.scandir(tempfile.gettempdir()) as entries:
        for entry in entries:
            if not entry.name.startswith("anaconda-") or not (owner := _FOLDER.fullmatch(entry.name)):
                continue
            pid = temporary_pid(owner[1])
            # Another instance can finish between reading an entry and inspecting it.
            with suppress(OSError):
                if pid is None or not entry.is_dir(follow_symlinks=False):
                    continue
                age = time.time() - entry.stat(follow_symlinks=False).st_mtime
                # Containers can have active owners outside our visible process namespace.
                if age <= _ABANDONED_SECONDS or process_alive(pid):
                    continue
                if entry.name.startswith("anaconda-worktree-"):
                    # Only the repository sweep knows whether Git still protects a checkout.
                    with os.scandir(entry.path) as contents:
                        if any(not item.is_file(follow_symlinks=False) for item in contents):
                            continue
                left.append(entry.path)
    for path in left:
        shutil.rmtree(path, ignore_errors=True)


def _remove_when_released(cleanup, seconds):
    deadline = time.monotonic() + seconds
    while True:
        try:
            cleanup()
            return True
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in _BUSY_FOLDER:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.05, remaining))


def _remove_at_exit(path):
    # A process can signal its exit before the OS releases its working directory.
    # Leave anything still held to the next run's sweep.
    with suppress(OSError):
        _remove_when_released(lambda: shutil.rmtree(path), 0.25)


@contextmanager
def temporary_workdir(*, prefix):
    """Remove an owned workdir, allowing short Windows sharing delays to clear.

    A client that just ended or an antivirus can hold the folder for a moment, and the answer is already here. When it holds
    the folder for longer, the answer still goes on, and the folder is removed when the program ends.
    """
    _sweep()
    # The system temp root can itself be an alias (e.g. /var on macOS).
    # Resolve only that parent before creation. Readers must still reject
    # any links inside the workdir, and cleanup must use the same parent.
    parent = Path(tempfile.gettempdir()).resolve(strict=True)
    directory = tempfile.TemporaryDirectory(prefix=f"{prefix}p{os.getpid()}-", dir=parent)
    try:
        yield directory.name
    finally:
        try:
            removed = _remove_when_released(directory.cleanup, 2.0)
        except KeyboardInterrupt:
            # TemporaryDirectory may already have detached its finalizer.
            _remove_at_exit(directory.name)
            raise
        if not removed:
            atexit.register(_remove_at_exit, directory.name)


@dataclass(frozen=True)
class ProcessLimits:
    memory_bytes: int
    max_processes: int


@contextmanager
def owned_process(argv, *, resource_limits=None, **options):
    if os.name == "nt":
        from .windows_job import job_process
        if resource_limits is not None:
            options["resource_limits"] = resource_limits
        with job_process(argv, **options) as process:
            yield process
        return
    with subprocess.Popen(argv, start_new_session=True, **options) as process:
        try:
            if resource_limits is not None:
                _limit_memory(process.pid, resource_limits.memory_bytes)
            yield process
        finally:
            _kill_process_group(process)


def _limit_memory(pid, memory_bytes):
    """Bound the address space on Linux. Reserved pages count too, so it is twice the committed limit of Windows."""
    if sys.platform != "linux":
        return  # macOS does not enforce RLIMIT_AS. The deadline still applies there.
    import resource
    # The child may exit, or lower its own hard limit, between the two calls.
    with suppress(ProcessLookupError, PermissionError, ValueError):
        hard = resource.prlimit(pid, resource.RLIMIT_AS)[1]
        cap = 2 * memory_bytes if hard == resource.RLIM_INFINITY else min(2 * memory_bytes, hard)
        resource.prlimit(pid, resource.RLIMIT_AS, (cap, cap))


def _kill_process_group(process):
    # A child may still own a pipe after its group leader exits.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        if exc.errno != errno.EPERM:
            raise
        try:
            process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            raise exc from None
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError as missing:
            if missing.errno != errno.ESRCH:
                raise
        else:
            raise


def _foreground(fd, group):
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
    try:
        os.tcsetpgrp(fd, group)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


@contextmanager
def interactive_process(argv, **options):
    """Own a login process tree while allowing its console to remain interactive."""
    if os.name == "nt":
        from .windows_job import job_process
        with job_process(argv, interactive=True, **options) as process:
            yield process
        return
    with subprocess.Popen(argv, process_group=0, **options) as process:
        fd = None
        foreground = None
        try:
            if options.get("stdin") is None and sys.stdin.isatty():
                terminal = sys.stdin.fileno()
                previous_group = os.tcgetpgrp(terminal)
                if previous_group != os.getpgrp():
                    raise OSError("O terminal não pertence ao processo em primeiro plano.")
                _foreground(terminal, process.pid)
                fd, foreground = terminal, previous_group
                try:
                    os.killpg(process.pid, signal.SIGCONT)
                except ProcessLookupError:
                    pass
            yield process
        finally:
            try:
                if fd is not None and foreground is not None:
                    _foreground(fd, foreground)
            finally:
                _kill_process_group(process)


def _remaining(deadline):
    return max(0.0, deadline - time.monotonic())


def _timed_out(label, budget, data, deadline) -> ProviderError:
    error = ProviderError("timeout", f"{label} excedeu o limite de execução.")
    error.timeout_seconds = math.ceil(budget) if budget > 0 else None  # the round limit given to this call
    error.timeout_stage = "request" if data else "check"
    error.timeout_deadline = deadline  # Keep the effective limit even if process cleanup takes longer.
    return error


def capture(argv, cwd, data, reader, deadline, *, label="Claude Code", exit_error=None, include_stderr=False,
            env=None, resource_limits=None, diagnose=None):
    """Bound both pipes without storing provider diagnostics, prompts or transcripts.

    `diagnose(code, text)` turns the end of the error output of a client that failed into the error to raise. The text is not kept.

    A timeout carries the absolute monotonic limit (``timeout_deadline``), the rounded duration for display
    (``timeout_seconds``) and whether the call sent input (``timeout_stage``: ``request``) or ran a check (``check``).
    """
    budget = _remaining(deadline)
    if budget == 0:
        raise _timed_out(label, budget, data, deadline)
    with owned_process(argv, cwd=cwd, env=env, resource_limits=resource_limits, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT if include_stderr else subprocess.PIPE if diagnose else subprocess.DEVNULL) as process:
        done, diagnostics = Queue(), bytearray()

        def listen():
            with suppress(OSError, ValueError):
                while part := process.stderr.read1(8192):
                    diagnostics.extend(part)
                    del diagnostics[:-_DIAGNOSTIC_BYTES]

        def read():
            try:
                done.put(("read", reader(process.stdout)))
            except Exception as exc:
                done.put(("error", exc))

        def write():
            try:
                with process.stdin as stdin:
                    stdin.write(data)
                done.put(("wrote", True))
            except (OSError, ValueError):
                done.put(("wrote", False))

        Thread(target=read, daemon=True).start()
        Thread(target=write, daemon=True).start()
        listener = Thread(target=listen, daemon=True) if diagnose else None
        if listener is not None:
            listener.start()
        value = None
        wrote = False
        try:
            for _ in range(2):
                key, result = done.get(timeout=_remaining(deadline))
                if key == "error":
                    raise result
                if key == "read":
                    value = result
                else:
                    wrote = result
            code = process.wait(timeout=_remaining(deadline))
        except (Empty, subprocess.TimeoutExpired):
            raise _timed_out(label, budget, data, deadline) from None
        if code and exit_error is not None:
            raise exit_error(code)
        if code and listener is not None:
            listener.join(1.0)
            raise diagnose(code, bytes(diagnostics).decode("utf-8", "replace"))
        if code or not wrote:
            raise ProviderError("provider_error", f"{label} terminou com código {code} ou com entrada interrompida.")
        return value
