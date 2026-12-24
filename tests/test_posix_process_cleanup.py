"""Exercise POSIX process-group races using only synthetic clients."""

import errno
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from anaconda_harness import claude_code, processes
from anaconda_harness.ledger import audit_attempt, recent_attempts
from anaconda_harness.review import ProviderError


KILL = getattr(signal, "SIGKILL", 9)


def test_exited_group_permission_race_keeps_refusal_receipt(tmp_path, monkeypatch):
    script = tmp_path / "synthetic_cli.py"
    script.write_text(
        "import json, sys\n"
        "sys.stdin.buffer.read()\n"
        "print(json.dumps({'type':'result','stop_reason':'refusal','usage':{'input_tokens':3},"
        "'modelUsage':{'test-model':{}},'result':'fixture'}), flush=True)\n", encoding="utf-8")
    real_popen = subprocess.Popen
    children = []
    signals = []

    def popen(argv, *, start_new_session, **options):
        assert start_new_session is True
        child = real_popen(argv, **options)
        # The signal can fail before a nonblocking wait sees the exiting child.
        monkeypatch.setattr(child, "poll", lambda: child.returncode)
        children.append(child)
        return child

    def killpg(pid, action):
        assert children and pid == children[-1].pid
        signals.append(action)
        if action == KILL:
            raise PermissionError(errno.EPERM, "synthetic zombie group")
        assert action == 0 and children[-1].returncode is not None
        raise ProcessLookupError(errno.ESRCH, "synthetic absent group")

    monkeypatch.setattr(processes, "os", SimpleNamespace(name="posix", killpg=killpg))
    monkeypatch.setattr(processes, "signal", SimpleNamespace(SIGKILL=KILL))
    monkeypatch.setattr(processes, "subprocess", SimpleNamespace(
        Popen=popen, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT,
        TimeoutExpired=subprocess.TimeoutExpired))
    execution = {}
    reply = claude_code.Reply()
    with pytest.raises(ProviderError) as error:
        with audit_attempt(tmp_path / "ledger", selection_id="a" * 64, commit="b" * 40,
                           provider="claude-code-cli", model="test-model",
                           started_at="2026-01-01T00:00:00Z", execution=execution):
            processes.capture([sys.executable, "-I", str(script)], tmp_path, b"synthetic request",
                              lambda stream: claude_code._read_events(stream, "test-model", reply),
                              time.monotonic() + 10)
    assert error.value.kind == "provider_refusal"
    assert signals == [KILL, 0]
    row, = recent_attempts(tmp_path / "ledger")
    assert row["state"] == "refused" and row["audit_id"] is None
    assert row["provider_execution"]["category"] == "safety_refusal"
    assert reply.usage["input_tokens"] == 3
    assert all(child.poll() is not None for child in children)


@pytest.mark.parametrize("status,probe,initial_errno", [
    (None, None, errno.EPERM), (0, "exists", errno.EPERM),
    (0, "denied", errno.EPERM), (0, None, errno.EACCES),
])
def test_unconfirmed_group_exit_never_suppresses_permission_error(status, probe, initial_errno, monkeypatch):
    signals = []

    class Process:
        pid = 123456

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def wait(self, timeout):
            assert 0 < timeout <= 1
            if status is None:
                raise subprocess.TimeoutExpired("synthetic", timeout)
            return status

    def killpg(pid, action):
        assert pid == Process.pid
        signals.append(action)
        if action == KILL:
            raise PermissionError(initial_errno, "synthetic permission error")
        if probe == "denied":
            raise PermissionError(errno.EPERM, "synthetic permission error")
        assert action == 0 and probe == "exists"

    monkeypatch.setattr(processes, "os", SimpleNamespace(name="posix", killpg=killpg))
    monkeypatch.setattr(processes, "signal", SimpleNamespace(SIGKILL=KILL))
    monkeypatch.setattr(processes, "subprocess", SimpleNamespace(
        Popen=lambda *args, **kwargs: Process(), TimeoutExpired=subprocess.TimeoutExpired))
    with pytest.raises(PermissionError) as error:
        with processes.owned_process(["synthetic"]):
            raise ProviderError("provider_refusal", "synthetic refusal")
    assert error.value.errno == initial_errno
    assert signals == ([KILL] if status is None or initial_errno != errno.EPERM else [KILL, 0])


@pytest.mark.skipif(os.name != "posix" or not all(hasattr(os, name) for name in
                    ("waitid", "WNOWAIT", "P_PID", "WEXITED", "WNOHANG")),
                    reason="POSIX waitid with WNOWAIT is required")
def test_exited_real_group_with_unreaped_leader(tmp_path):
    command = [sys.executable, "-I", "-c", "print('synthetic', flush=True)"]
    with processes.owned_process(command, cwd=tmp_path, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        assert child.stdout.read() == b"synthetic\n"
        deadline = time.monotonic() + 10
        while os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
            if time.monotonic() >= deadline:
                pytest.fail("synthetic process did not exit")
            time.sleep(0.01)


_ALLOCATE = "import sys; sys.stdin.read(1); bytearray(int(sys.argv[1])); print('ok')"


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS is enforced on Linux")
def test_resource_limits_bound_the_memory_of_a_parser_process(tmp_path):
    def allocate(megabytes, limits):
        return processes.capture([sys.executable, "-I", "-c", _ALLOCATE, str(megabytes * 1024 * 1024)], tmp_path, b"x",
                                 lambda stream: stream.read(), time.monotonic() + 20, resource_limits=limits)

    limits = processes.ProcessLimits(memory_bytes=256 * 1024 * 1024, max_processes=2)
    assert allocate(32, limits).strip() == b"ok"
    assert allocate(600, None).strip() == b"ok"
    with pytest.raises(ProviderError, match="terminou com código"):
        allocate(600, limits)
