"""Contain the lifetime of local non-interactive provider processes."""
import atexit
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import errno
import math
import os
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


@contextmanager
def temporary_workdir(*, prefix):
    """Remove an owned workdir, allowing short Windows sharing delays to clear.

    A client that just ended or an antivirus can hold the folder for a moment, and the answer is already here. When it holds
    the folder for longer, the answer still goes on, and the folder is removed when the program ends.
    """
    directory = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield directory.name
    finally:
        deadline = time.monotonic() + 2.0
        while True:
            try:
                directory.cleanup()
                break
            except OSError as exc:
                remaining = deadline - time.monotonic()
                if os.name != "nt" or getattr(exc, "winerror", None) not in _BUSY_FOLDER:
                    raise
                if remaining <= 0:
                    atexit.register(shutil.rmtree, directory.name, ignore_errors=True)
                    break
                time.sleep(min(0.05, remaining))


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


def _timed_out(label, budget, data) -> ProviderError:
    error = ProviderError("timeout", f"{label} excedeu o limite de execução.")
    error.timeout_seconds = math.ceil(budget) if budget > 0 else None  # the round limit given to this call
    error.timeout_stage = "request" if data else "check"
    return error


def capture(argv, cwd, data, reader, deadline, *, label="Claude Code", exit_error=None, include_stderr=False,
            env=None, resource_limits=None, diagnose=None):
    """Bound both pipes without storing provider diagnostics, prompts or transcripts.

    `diagnose(code, text)` turns the end of the error output of a client that failed into the error to raise. The text is not kept.

    A timeout carries, for display only, the deadline it waited (``timeout_seconds``) and whether the call sent
    input (``timeout_stage``: ``request``) or was a check such as ``login status`` or ``--version`` (``check``).
    """
    budget = _remaining(deadline)
    if budget == 0:
        raise _timed_out(label, budget, data)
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
            raise _timed_out(label, budget, data) from None
        if code and exit_error is not None:
            raise exit_error(code)
        if code and listener is not None:
            listener.join(1.0)
            raise diagnose(code, bytes(diagnostics).decode("utf-8", "replace"))
        if code or not wrote:
            raise ProviderError("provider_error", f"{label} terminou com código {code} ou com entrada interrompida.")
        return value
