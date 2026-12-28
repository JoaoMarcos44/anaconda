"""Own a Windows provider process tree until the last job handle closes."""
import os
import sys

_WORKER_NAME = "typescript_context.py"

# The isolated syntax worker needs no job API or subprocess helpers. The parent still owns
# the job, and no worker code or parser input is read before the assignment handshake.
if __name__ == "__main__" and sys.argv[1:2] != ["--ready-handle"]:
    if os.read(0, 1) != b"\0":
        sys.exit(1)
    if sys.argv[1:2] == ["--own-worker"]:
        sys.dont_write_bytecode = True
        del sys.argv[1]
        import runpy
        worker = os.path.join(os.path.dirname(os.path.realpath(__file__)), _WORKER_NAME)
        runpy.run_path(worker, run_name="__main__")
        sys.exit(0)


from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import time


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


def _process_ids(kernel, job):
    # JOBOBJECT_BASIC_PROCESS_ID_LIST ends with an array sized by the caller.
    capacity = 16
    while True:
        class ProcessIds(ctypes.Structure):
            _fields_ = [("assigned", wintypes.DWORD), ("listed", wintypes.DWORD), ("ids", ctypes.c_size_t * capacity)]

        listing = ProcessIds()
        try:
            kernel.QueryInformationJobObject(job, 3, ctypes.byref(listing), ctypes.sizeof(listing), None)
        except OSError as exc:
            if exc.winerror != 234:  # ERROR_MORE_DATA means the process list grew.
                raise
        else:
            if listing.listed >= listing.assigned:
                return list(listing.ids[:listing.listed])
        capacity = max(capacity * 2, listing.assigned)


def _member_handle(kernel, job, pid, stack):
    # Prefer PROCESS_QUERY_LIMITED_INFORMATION. Some implementations of IsProcessInJob
    # require PROCESS_QUERY_INFORMATION. Keep the first handle alive while checking the same PID.
    for query in (0x1000, 0x0400):
        try:
            handle = kernel.OpenProcess(0x00100000 | query, False, pid)  # SYNCHRONIZE
        except OSError as exc:
            if exc.winerror == 87:  # Already exited before OpenProcess.
                return None
            raise
        stack.callback(kernel.CloseHandle, handle)
        member = wintypes.BOOL()
        try:
            kernel.IsProcessInJob(handle, job, ctypes.byref(member))
        except PermissionError as exc:
            if query == 0x1000 and exc.winerror == 5:
                continue
            raise
        return handle if member.value else None


def _terminate_and_wait(kernel, job):
    # Job accounting can reach zero before the kernel signals individual process handles.
    with ExitStack() as stack:
        handles = {}
        def remember_members():
            for pid in _process_ids(kernel, job):
                if pid not in handles and (handle := _member_handle(kernel, job, pid, stack)) is not None:
                    handles[pid] = handle

        remember_members()
        kernel.TerminateJobObject(job, 1)
        remember_members()  # Include a descendant created while the first snapshot was collected.
        deadline = time.monotonic() + 5
        for handle in handles.values():
            while True:
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                result = kernel.WaitForSingleObject(handle, remaining_ms)
                if result == 0:
                    break
                if result == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
                # A millisecond wait may expire before the shared monotonic deadline.
                if result == 0x102 and time.monotonic() < deadline:  # WAIT_TIMEOUT
                    continue
                raise OSError("O Windows não confirmou a saída dos processos do provedor no prazo de encerramento.")


def _checked(result, function, arguments):
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


@contextmanager
def _configured_job(resource_limits):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    signatures = (
        ("CreateJobObjectW", handle, [ctypes.c_void_p, wintypes.LPCWSTR]),
        ("SetInformationJobObject", boolean, [handle, dword, ctypes.c_void_p, dword]),
        ("OpenProcess", handle, [dword, boolean, dword]),
        ("AssignProcessToJobObject", boolean, [handle, handle]),
        ("QueryInformationJobObject", boolean, [handle, dword, ctypes.c_void_p, dword, ctypes.POINTER(dword)]),
        ("TerminateJobObject", boolean, [handle, wintypes.UINT]),
        ("IsProcessInJob", boolean, [handle, handle, ctypes.POINTER(boolean)]),
        ("CloseHandle", boolean, [handle]),
    )
    for name, result, arguments in signatures:
        function = getattr(kernel, name)
        function.restype, function.argtypes, function.errcheck = result, arguments, _checked

    kernel.WaitForSingleObject.argtypes = [handle, dword]
    kernel.WaitForSingleObject.restype = dword  # WAIT_OBJECT_0 (zero) is success.

    job = kernel.CreateJobObjectW(None, None)
    try:
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if resource_limits is not None:
            # JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_ACTIVE_PROCESS; the launcher counts too.
            limits.BasicLimitInformation.LimitFlags |= 0x200 | 0x8
            limits.JobMemoryLimit = resource_limits.memory_bytes
            limits.BasicLimitInformation.ActiveProcessLimit = resource_limits.max_processes
        kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        if resource_limits is not None:
            # JobObjectBasicUIRestrictions: HANDLES | READCLIPBOARD | WRITECLIPBOARD | SYSTEMPARAMETERS
            # | DISPLAYSETTINGS | GLOBALATOMS | DESKTOP | EXITWINDOWS. The login path keeps its UI.
            restrictions = wintypes.DWORD(0xFF)
            kernel.SetInformationJobObject(job, 4, ctypes.byref(restrictions), ctypes.sizeof(restrictions))
        yield kernel, job
    finally:
        kernel.CloseHandle(job)


def read_job_limits(resource_limits):
    """Check the settings of an empty job. The values cannot prove enforcement on a running process."""
    with _configured_job(resource_limits) as (kernel, job):
        data = _ExtendedLimits()
        ui = wintypes.DWORD()
        lengths = []
        for kind, target in ((9, data), (4, ui)):
            written = wintypes.DWORD()
            size = ctypes.sizeof(target)
            kernel.QueryInformationJobObject(job, kind, ctypes.byref(target), size, ctypes.byref(written))
            lengths.append(written.value == size)
        if not all(lengths):
            raise OSError("Incomplete job information")
        basic = data.BasicLimitInformation
        flags = basic.LimitFlags
        return {
            "job_memory": bool(flags & 0x200) and data.JobMemoryLimit == resource_limits.memory_bytes,
            "active_processes": bool(flags & 0x8) and basic.ActiveProcessLimit == resource_limits.max_processes,
            "kill_on_close": bool(flags & 0x2000),
            "ui_restrictions": ui.value & 0xFF == 0xFF,
        }


@contextmanager
def _job_for(pid, resource_limits=None):
    with _configured_job(resource_limits) as (kernel, job):
        process = kernel.OpenProcess(0x0100 | 0x0001, False, pid)  # SET_QUOTA | TERMINATE
        try:
            kernel.AssignProcessToJobObject(job, process)
        finally:
            kernel.CloseHandle(process)
        try:
            yield
        finally:
            _terminate_and_wait(kernel, job)


# The only program that the launcher runs itself instead of starting another Python for it.
_OWN_WORKER = Path(__file__).resolve().with_name(_WORKER_NAME)


def _own_worker(argv) -> bool:
    """True for our parser script with this interpreter in isolated mode, and for nothing else."""
    return (len(argv) > 5 and list(argv[1:5]) == ["-I", "-S", "-B", str(_OWN_WORKER)]
            and argv[0] in {sys.executable, getattr(sys, "_base_executable", None)})


@contextmanager
def job_process(argv, *, interactive=False, **options):
    # The trusted launcher waits on the pipe. No provider code can run before assignment.
    resource_limits = options.pop("resource_limits", None)

    def job(pid):
        # Without limits, keep the one-argument call that callers and tests rely on.
        return _job_for(pid) if resource_limits is None else _job_for(pid, resource_limits)

    base = getattr(sys, "_base_executable", None)
    if not isinstance(base, str) or not Path(base).is_absolute():
        raise OSError("Não foi possível localizar o interpretador Python base para o processo isolado.")
    launcher = [str(Path(base).resolve(strict=True)), "-I", "-S", str(Path(__file__).resolve())]
    if interactive:
        import msvcrt
        read_fd, write_fd = os.pipe()
        try:
            os.set_inheritable(read_fd, True)
            handle = msvcrt.get_osfhandle(read_fd)
            startup = subprocess.STARTUPINFO()
            startup.lpAttributeList = {"handle_list": [handle]}
            options["startupinfo"] = startup
            options["close_fds"] = True
            for name in ("stdin", "stdout", "stderr"):
                if options.get(name) is None:
                    options[name] = getattr(sys, name)
            launcher.extend(["--ready-handle", str(handle), *argv])
            with subprocess.Popen(launcher, **options) as process:
                try:
                    with job(process.pid):
                        os.write(write_fd, b"\0")
                        yield process
                finally:
                    if process.poll() is None:
                        process.kill()
        finally:
            os.close(read_fd)
            os.close(write_fd)
        return
    # The launcher is already isolated and inside the job when it reads the byte. A second Python would add nothing but time.
    launcher.extend(["--own-worker", *argv[5:]] if _own_worker(argv) else argv)
    options["creationflags"] = options.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    with subprocess.Popen(launcher, **options) as process:
        try:
            with job(process.pid):
                process.stdin.write(b"\0")
                process.stdin.flush()
                yield process
        finally:
            # Also reap the waiting launcher if the OS refused to create or assign the job.
            if process.poll() is None:
                process.kill()


def _client_status(argv, *, creationflags=0):
    code = subprocess.call(argv, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr, creationflags=creationflags)
    # GetExitCodeProcess returns a DWORD. Older Python versions use -1 for a sys.exit argument
    # outside the range of a signed C int. Preserve the bits, including Windows exception codes.
    return ctypes.c_int32(code).value


if __name__ == "__main__":
    if sys.argv[1:2] == ["--ready-handle"]:
        import msvcrt
        ready = msvcrt.open_osfhandle(int(sys.argv[2]), os.O_RDONLY | os.O_BINARY)
        try:
            if os.read(ready, 1) != b"\0":
                sys.exit(1)
        finally:
            os.close(ready)
        sys.exit(_client_status(sys.argv[3:]))
    sys.exit(_client_status(sys.argv[1:], creationflags=subprocess.CREATE_NO_WINDOW))
