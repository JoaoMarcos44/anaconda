"""Own a Windows provider process tree until the last job handle closes."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _checked(result, function, arguments):
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


@contextmanager
def _job_for(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    signatures = (
        ("CreateJobObjectW", handle, [ctypes.c_void_p, wintypes.LPCWSTR]),
        ("SetInformationJobObject", boolean, [handle, dword, ctypes.c_void_p, dword]),
        ("OpenProcess", handle, [dword, boolean, dword]),
        ("AssignProcessToJobObject", boolean, [handle, handle]),
        ("CloseHandle", boolean, [handle]),
    )
    for name, result, arguments in signatures:
        function = getattr(kernel, name)
        function.restype, function.argtypes, function.errcheck = result, arguments, _checked

    job = kernel.CreateJobObjectW(None, None)
    try:
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        process = kernel.OpenProcess(0x0100 | 0x0001, False, pid)  # SET_QUOTA | TERMINATE
        try:
            kernel.AssignProcessToJobObject(job, process)
        finally:
            kernel.CloseHandle(process)
        yield
    finally:
        kernel.CloseHandle(job)


@contextmanager
def job_process(argv, **options):
    # The trusted launcher waits on the pipe. No provider code can run before assignment.
    launcher = [sys.executable, "-I", "-S", str(Path(__file__).resolve()), *argv]
    with subprocess.Popen(launcher, **options) as process:
        try:
            with _job_for(process.pid):
                process.stdin.write(b"\0")
                process.stdin.flush()
                yield process
        finally:
            # Also reap the waiting launcher if the OS refused to create or assign the job.
            if process.poll() is None:
                process.kill()


if __name__ == "__main__":
    if os.read(0, 1) != b"\0":
        sys.exit(1)
    sys.exit(subprocess.call(sys.argv[1:], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr))
