"""Exercise login process ownership without starting a client or browser."""

from contextlib import contextmanager, nullcontext
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from anaconda_harness import codex
from anaconda_harness.review import ProviderError


@pytest.mark.parametrize("terminal", [True, False])
@pytest.mark.parametrize("outcome", ["success", "timeout", "interrupt"])
def test_login_process_preserves_console_and_always_leaves_ownership(monkeypatch, terminal, outcome):
    calls = []
    status = iter([False, True])
    monkeypatch.setattr(codex, "executable", lambda: ["verified-client"])
    monkeypatch.setattr(codex, "_oauth_environment", lambda: {"PATH": "fixture"})
    monkeypatch.setattr(codex, "_login_status", lambda *args: next(status))
    monkeypatch.setattr(codex.sys, "stdin", SimpleNamespace(isatty=lambda: terminal))
    monkeypatch.setattr(codex.sys, "stdout", SimpleNamespace(isatty=lambda: terminal, write=lambda _: None, flush=lambda: None))
    monkeypatch.setattr(codex.sys, "stderr", SimpleNamespace(isatty=lambda: terminal, write=lambda _: None, flush=lambda: None))

    class Process:
        def wait(self, timeout):
            assert timeout == 300
            if outcome == "timeout":
                raise subprocess.TimeoutExpired("synthetic", timeout)
            if outcome == "interrupt":
                raise KeyboardInterrupt
            return 0

    @contextmanager
    def process(argv, **options):
        calls.append((argv, options))
        try:
            yield Process()
        finally:
            calls.append("cleaned")

    monkeypatch.setattr(codex, "interactive_process", process)
    if outcome == "success":
        codex.login_chatgpt()
    elif outcome == "timeout":
        with pytest.raises(ProviderError, match=r"Browser sign-in timed out\. Use /login sign-in"):
            codex.login_chatgpt()
    else:
        with pytest.raises(KeyboardInterrupt):
            codex.login_chatgpt()
    argv, options = calls[0]
    assert argv == ["verified-client", *codex._CHATGPT_CONFIG, "login"]
    assert options["stdin"] is None if terminal else options["stdin"] == subprocess.DEVNULL
    assert options["stdout"] is None if terminal else options["stdout"] == subprocess.DEVNULL
    assert options["stderr"] is None if terminal else options["stderr"] == subprocess.DEVNULL
    assert calls[1] == "cleaned"


@pytest.mark.skipif(os.name != "nt", reason="Windows job protocol")
def test_windows_interactive_job_keeps_console_handles(monkeypatch, tmp_path):
    from anaconda_harness import windows_job

    launches = []

    class Process:
        pid = 100
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def poll(self):
            return 0

    def popen(argv, **options):
        launches.append((argv, options))
        return Process()

    monkeypatch.setattr(windows_job.subprocess, "Popen", popen)
    monkeypatch.setattr(windows_job, "_job_for", lambda pid: nullcontext())
    with windows_job.job_process(["verified-client"], interactive=True, cwd=tmp_path,
                                 stdin=None, stdout=None, stderr=None):
        pass
    argv, options = launches[0]
    assert "--ready-handle" in argv
    assert not options.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW
    assert options["stdin"] is sys.stdin
    assert options["stdout"] is sys.stdout
    assert options["stderr"] is sys.stderr
    assert options["startupinfo"].lpAttributeList["handle_list"]


@pytest.mark.skipif(os.name != "nt", reason="Windows job protocol")
@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.parametrize("code", [3, 0x80000001, 0xC0000005])
def test_windows_job_preserves_the_full_exit_code(tmp_path, interactive, code):
    from anaconda_harness.windows_job import job_process

    command = [sys.executable, "-I", "-c", f"import ctypes; ctypes.windll.kernel32.ExitProcess({code})"]
    with job_process(command, interactive=interactive, cwd=tmp_path, stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        process.communicate(timeout=10)
        assert process.returncode == code


@pytest.mark.skipif(os.name != "nt", reason="Windows job protocol")
def test_windows_interactive_job_uses_separate_stdin_for_child(tmp_path):
    from anaconda_harness.windows_job import job_process

    command = [sys.executable, "-I", "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.readline()); sys.stdout.flush()"]
    with job_process(command, interactive=True, cwd=tmp_path, stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        process.stdin.write(b"synthetic input\n")
        process.stdin.close()
        assert process.wait(timeout=5) == 0
        assert process.stdout.read() == b"synthetic input\n"


@pytest.mark.skipif(os.name != "nt", reason="Windows job protocol")
def test_windows_interactive_job_does_not_start_child_without_assignment(tmp_path, monkeypatch):
    from anaconda_harness import windows_job

    marker = tmp_path / "started"
    command = [sys.executable, "-I", "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"]

    def refuse(_pid):
        raise OSError("synthetic assignment failure")

    monkeypatch.setattr(windows_job, "_job_for", refuse)
    with pytest.raises(OSError, match="assignment"):
        with windows_job.job_process(command, interactive=True, cwd=tmp_path, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
            pytest.fail("unexpected child start")
    assert not marker.exists()


@pytest.mark.parametrize("interrupt", [False, True])
def test_posix_foreground_is_restored_and_group_stopped(monkeypatch, interrupt):
    from anaconda_harness import processes

    events = []

    class Process:
        pid = 42
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def popen(argv, **options):
        assert options["process_group"] == 0
        return Process()

    monkeypatch.setattr(processes, "os", SimpleNamespace(
        name="posix", tcgetpgrp=lambda fd: 11, getpgrp=lambda: 11,
        killpg=lambda group, action: events.append(("signal", group, action))))
    monkeypatch.setattr(processes, "signal", SimpleNamespace(SIGCONT=18, SIGKILL=9))
    monkeypatch.setattr(processes, "subprocess", SimpleNamespace(Popen=popen, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(processes, "_foreground", lambda fd, group: events.append(("foreground", fd, group)))
    monkeypatch.setattr(processes.sys, "stdin", SimpleNamespace(isatty=lambda: True, fileno=lambda: 7))
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            with processes.interactive_process(["synthetic"], stdin=None):
                raise KeyboardInterrupt
    else:
        with processes.interactive_process(["synthetic"], stdin=None):
            pass
    assert events == [("foreground", 7, 42), ("signal", 42, 18),
                      ("foreground", 7, 11), ("signal", 42, 9)]
