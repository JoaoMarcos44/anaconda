"""Check OS process handles for a synthetic Codex process and its child."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from anaconda_harness import codex


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process ownership")
@pytest.mark.parametrize("interrupt", [False, True])
def test_cancel_stops_entire_tree_without_searching_for_a_helper(tmp_path, monkeypatch, interrupt):
    import _winapi

    ready = tmp_path / "ready.json"
    fixture = tmp_path / "provider.py"
    fixture.write_text(
        "import json, os, pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'])\n"
        f"ready = pathlib.Path({str(ready)!r})\n"
        "tmp = ready.with_suffix('.tmp')\n"
        "tmp.write_text(json.dumps([os.getpid(), child.pid]))\n"
        "tmp.replace(ready)\n"
        "time.sleep(25)\n", encoding="utf-8")
    monkeypatch.setattr(codex, "executable", lambda: [sys.executable, str(fixture)])
    communicate = subprocess.Popen.communicate
    run = subprocess.run
    cleanup_tools = []
    handles = []
    with ExitStack() as stack:
        def cancel_when_ready(proc, *args, **kwargs):
            if str(fixture) not in proc.args:
                return communicate(proc, *args, **kwargs)
            deadline = time.monotonic() + 12
            while not ready.is_file() and time.monotonic() < deadline:
                time.sleep(0.025)
            assert ready.is_file()
            for pid in json.loads(ready.read_text()):
                handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
                stack.callback(_winapi.CloseHandle, handle)
                handles.append(handle)
            if interrupt:
                raise KeyboardInterrupt
            raise subprocess.TimeoutExpired("synthetic provider", 1)

        def observe_cleanup(argv, *args, **kwargs):
            if Path(argv[0]).name.casefold() == "taskkill.exe":
                cleanup_tools.append(Path(argv[0]))
            return run(argv, *args, **kwargs)

        monkeypatch.setattr(subprocess.Popen, "communicate", cancel_when_ready)
        monkeypatch.setattr(subprocess, "run", observe_cleanup)
        with pytest.raises(KeyboardInterrupt if interrupt else ValueError):
            codex.complete("regression", "synthetic", False)
        assert len(handles) == 2
        assert all(_winapi.WaitForSingleObject(handle, 5000) == 0 for handle in handles)
        assert all(path.is_absolute() for path in cleanup_tools)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process ownership")
def test_refused_job_assignment_never_starts_the_provider(tmp_path, monkeypatch):
    from anaconda_harness import windows_job

    marker = tmp_path / "provider-was-started"
    command = f"from pathlib import Path; Path({str(marker)!r}).touch()"
    monkeypatch.setattr(codex, "executable", lambda: [sys.executable, "-c", command])

    def refuse_assignment(pid):
        raise OSError("synthetic job assignment failure")

    monkeypatch.setattr(windows_job, "_job_for", refuse_assignment)
    with pytest.raises(OSError, match="assignment"):
        codex.complete("regression", "synthetic", False)
    assert not marker.exists()
