"""Contain the lifetime of local non-interactive provider processes."""
from contextlib import contextmanager
import os
import signal
import subprocess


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
