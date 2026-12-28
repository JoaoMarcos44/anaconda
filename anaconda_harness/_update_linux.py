"""Run one installer group in an isolated Linux interpreter (python -I -S).

Keep child adoption out of the console. It may have unrelated processes, and
pip can replace the package, including this file, while the command runs.
"""
import contextlib
import os
import signal
import subprocess
import sys
import time


def supervise(command: list[str]) -> int:
    if sys.platform != "linux" or not command:
        return 1
    stopping = False

    def cancel(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, cancel)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    # If the kernel denies adoption, still stop the group as on other POSIX systems.
    with contextlib.suppress(ImportError, AttributeError, OSError):
        import ctypes

        ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
    if stopping:
        return 1
    try:
        # Both command streams go to pip.log. Only we write to the status file.
        child = subprocess.Popen(command, process_group=0, stdout=sys.stderr)
    except OSError:
        print("launch")
        return 1
    try:
        # Keep the leader's PID reserved until the last signal to its group.
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        while not stopping and os.waitid(os.P_PID, child.pid, flags) is None:
            time.sleep(0.05)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        status = child.wait()
        # Only this command's group. A detached service may outlive the update.
        with contextlib.suppress(ChildProcessError):
            while True:
                os.waitpid(-child.pid, 0)
    if status < 0:
        print(status)  # An interpreter exit code cannot preserve a negative signal number.
        return 1
    return status


if __name__ == "__main__":
    raise SystemExit(supervise(sys.argv[1:]))
