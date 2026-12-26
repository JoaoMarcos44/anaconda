"""Check OS process handles for a synthetic Codex process and its child."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from anaconda_harness.processes import owned_process


@pytest.mark.parametrize("access", ["limited", "query", "denied"])
def test_job_cleanup_checks_membership_before_waiting(monkeypatch, access):
    from anaconda_harness import windows_job

    opened, closed, waited, terminated = [], [], [], []

    class Kernel:
        def OpenProcess(self, rights, inherit, pid):
            assert not inherit
            opened.append((pid, rights))
            return pid, rights

        def IsProcessInJob(self, handle, job, member):
            pid, rights = handle
            if access == "denied" or (access == "query" and rights & 0x1000):
                error = PermissionError("insufficient query rights")
                error.winerror = 5
                raise error
            member._obj.value = pid == 92

        def WaitForSingleObject(self, handle, timeout):
            waited.append(handle)
            return 0

        TerminateJobObject = staticmethod(lambda job, code: terminated.append((job, code)))
        CloseHandle = staticmethod(closed.append)

    monkeypatch.setattr(windows_job, "_process_ids", lambda *args: [] if terminated else [92, 93])
    if access == "denied":
        with pytest.raises(PermissionError):
            windows_job._terminate_and_wait(Kernel(), 1)
        assert not waited
    else:
        windows_job._terminate_and_wait(Kernel(), 1)
        assert terminated == [(1, 1)]
        assert waited == [(92, 0x00101000 if access == "limited" else 0x00100400)]
    assert opened[0] == (92, 0x00101000)
    assert sorted(opened) == sorted(closed)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process ownership")
@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize("transient_permission_error", [False, True])
def test_cancel_stops_entire_tree_without_searching_for_a_helper(
    tmp_path, monkeypatch, interrupt, transient_permission_error,
):
    import _winapi

    ready = tmp_path / "ready.json"
    permission_denied = False
    if transient_permission_error:
        read_text = Path.read_text

        def deny_first_ready_read(path, *args, **kwargs):
            nonlocal permission_denied
            if path == ready and not permission_denied:
                permission_denied = True
                raise PermissionError("synthetic sharing violation while reading ready.json")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", deny_first_ready_read)

    fixture = tmp_path / "provider.py"
    fixture.write_text(
        "import json, os, pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'])\n"
        f"ready = pathlib.Path({str(ready)!r})\n"
        "tmp = ready.with_suffix('.tmp')\n"
        "tmp.write_text(json.dumps([os.getpid(), child.pid]))\n"
        "tmp.replace(ready)\n"
        "time.sleep(25)\n", encoding="utf-8")
    handles = []
    with ExitStack() as stack:
        with pytest.raises(KeyboardInterrupt if interrupt else subprocess.TimeoutExpired):
            with owned_process([sys.executable, str(fixture)], cwd=tmp_path, stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
                deadline = time.monotonic() + 12
                while not ready.is_file() and time.monotonic() < deadline:
                    time.sleep(0.025)
                assert ready.is_file()
                while True:
                    try:
                        payload = ready.read_text()
                        break
                    except PermissionError:
                        # Windows can briefly deny access after the provider publishes the file.
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.025)
                for pid in json.loads(payload):
                    handle = _winapi.OpenProcess(0x00100000, False, pid)
                    stack.callback(_winapi.CloseHandle, handle)
                    handles.append(handle)
                if interrupt:
                    raise KeyboardInterrupt
                raise subprocess.TimeoutExpired("synthetic provider", 1)
        assert permission_denied == transient_permission_error
        assert len(handles) == 2
        assert all(_winapi.WaitForSingleObject(handle, 0) == 0 for handle in handles)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process ownership")
def test_refused_job_assignment_never_starts_the_provider(tmp_path, monkeypatch):
    from anaconda_harness import windows_job

    marker = tmp_path / "provider-was-started"
    command = f"from pathlib import Path; Path({str(marker)!r}).touch()"

    def refuse_assignment(pid):
        raise OSError("synthetic job assignment failure")

    monkeypatch.setattr(windows_job, "_job_for", refuse_assignment)
    with pytest.raises(OSError, match="assignment"):
        with owned_process([sys.executable, "-c", command], cwd=tmp_path, stdin=subprocess.PIPE):
            pytest.fail("provider was allowed to start")
    assert not marker.exists()
