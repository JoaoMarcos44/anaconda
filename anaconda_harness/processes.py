"""Contain the lifetime of local non-interactive provider processes."""
from contextlib import contextmanager
import errno
import os
import signal
from queue import Empty, Queue
import tempfile
from threading import Thread
import time
import subprocess

from .review import ProviderError


@contextmanager
def temporary_workdir(*, prefix):
    """Remove an owned workdir, allowing short Windows sharing delays to clear."""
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
                if os.name != "nt" or getattr(exc, "winerror", None) not in (32, 33) or remaining <= 0:
                    raise
                time.sleep(min(0.05, remaining))


@contextmanager
def owned_process(argv, **options):
    if os.name == "nt":
        from .windows_job import job_process
        with job_process(argv, **options) as process:
            yield process
        return
    with subprocess.Popen(argv, start_new_session=True, **options) as process:
        try:
            yield process
        finally:
            # A child may still own a pipe after its group leader exits.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                # macOS can report EPERM just before an exiting leader is waitable.
                if exc.errno != errno.EPERM:
                    raise
                try:
                    process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    raise exc from None
                # The child has been reaped. Its group must also be gone.
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError as missing:
                    if missing.errno != errno.ESRCH:
                        raise
                else:
                    raise


def _remaining(deadline):
    return max(0.0, deadline - time.monotonic())


def capture(argv, cwd, data, reader, deadline, *, label="Claude Code", exit_error=None, include_stderr=False, env=None):
    """Bound both pipes without storing provider diagnostics, prompts or transcripts."""
    if _remaining(deadline) == 0:
        raise ProviderError("timeout", f"{label} excedeu o limite de execução.")
    with owned_process(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT if include_stderr else subprocess.DEVNULL) as process:
        done = Queue()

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
            raise ProviderError("timeout", f"{label} excedeu o limite de execução.") from None
        if code and exit_error is not None:
            raise exit_error(code)
        if code or not wrote:
            raise ProviderError("provider_error", f"{label} terminou com código {code} ou com entrada interrompida.")
        return value
