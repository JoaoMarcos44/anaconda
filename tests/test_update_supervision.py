"""The updater owns the installer group, including children it does not start directly."""
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from anaconda_harness import updater


# Each level can signal readiness only after its child has started. The leaf
# closes the loop. The root either exits immediately or waits to be cancelled.
TREE = """\
from pathlib import Path
import os, signal, subprocess, sys, time
depth, result = int(sys.argv[1]), sys.argv[2]
Path(f"pid-{depth}").write_text(str(os.getpid()))
if depth:
    subprocess.Popen([sys.executable, "-I", __file__, str(depth-1), result])
else:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path("ready").touch()
if depth == 3 and result != "cancel":
    deadline = time.monotonic() + 10
    while not Path("ready").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    raise SystemExit(int(result))
time.sleep(15)
"""


def run(tmp_path, command):
    updater._apart(command, scratch=tmp_path, env=dict(os.environ), description="instalar")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux installer subreaper")
@pytest.mark.parametrize("result", ["0", "17", "cancel"])
def test_installer_tree_is_gone_before_success_error_or_cancellation(tmp_path, monkeypatch, result):
    monkeypatch.setattr(updater, "_site_paths", lambda: [])
    script = tmp_path / "installer.py"
    script.write_text(TREE, encoding="utf-8")
    command = [sys.executable, "-I", str(script), "3", result]
    if result == "cancel":
        # Simulate Ctrl+C on the polling thread, after all generations started.
        sleep = time.sleep
        deadline = time.monotonic() + 10

        def interrupt(seconds):
            if (tmp_path / "ready").exists() or time.monotonic() >= deadline:
                raise KeyboardInterrupt
            sleep(seconds)

        monkeypatch.setattr(updater, "time", SimpleNamespace(sleep=interrupt, monotonic=time.monotonic))
        with pytest.raises(KeyboardInterrupt):
            run(tmp_path, command)
    elif result == "17":
        with pytest.raises(updater.UpdateError) as exc:
            run(tmp_path, command)
        assert exc.value.returncode == 17
    else:
        run(tmp_path, command)
    assert (tmp_path / "ready").is_file()
    for depth in range(4):
        pid = int((tmp_path / f"pid-{depth}").read_text())
        # Linux still accepts a signal probe for an exited, unreaped child.
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_launch_error_and_real_error_do_not_disclose_arguments(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "_site_paths", lambda: [])
    with pytest.raises(updater.UpdateError) as missing:
        run(tmp_path, [str(tmp_path / "does-not-exist"), "private-argument"])
    assert str(missing.value) == "Não foi possível instalar."
    assert missing.value.returncode == 1
    with pytest.raises(updater.UpdateError) as failed:
        run(tmp_path, [sys.executable, "-I", "-c", "import sys; sys.exit(127)"])
    assert failed.value.returncode == 127
    assert str(failed.value) == "Falha ao instalar (código 127)."


@pytest.mark.parametrize("text", ["-15", "launch"])
def test_installer_output_cannot_change_the_reported_status(tmp_path, monkeypatch, text):
    monkeypatch.setattr(updater, "_site_paths", lambda: [])
    code = "import sys; sys.stdout.write(sys.argv[1]); sys.exit(1)"
    with pytest.raises(updater.UpdateError) as error:
        run(tmp_path, [sys.executable, "-I", "-c", code, text])
    assert str(error.value) == "Falha ao instalar (código 1)."
    assert (tmp_path / "pip.log").read_bytes() == text.encode()


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX child termination")
def test_exit_signal_is_distinct_from_an_error_code(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "_site_paths", lambda: [])
    code = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
    with pytest.raises(updater.UpdateError) as stopped:
        run(tmp_path, [sys.executable, "-I", "-c", code])
    assert str(stopped.value) == "Falha ao instalar (código -15)."
    assert stopped.value.returncode == 1


def test_non_linux_cannot_enter_the_supervisor(monkeypatch):
    from anaconda_harness import _update_linux

    monkeypatch.setattr(_update_linux, "sys", SimpleNamespace(platform="win32"))
    assert _update_linux.supervise(["never-called"]) != 0


def test_repair_can_launch_without_the_helper(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "_site_paths", lambda: [])
    monkeypatch.setattr(updater, "_LINUX_HELPER", tmp_path / "missing.py")
    run(tmp_path, [sys.executable, "-I", "-c", "open('finished', 'wb').close()"])
    assert (tmp_path / "finished").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux installer subreaper")
def test_cancellation_cannot_reap_an_unrelated_child(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "_site_paths", lambda: [])
    # An unrelated subprocess stays responsive, and its parent retains the exit status.
    code = "import sys; data=sys.stdin.buffer.readline(); sys.stdout.buffer.write(data); sys.exit(12)"
    with subprocess.Popen([sys.executable, "-I", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as other:
        try:
            monkeypatch.setattr(updater, "_PIP_SECONDS", 0)
            with pytest.raises(updater.UpdateError, match="Tempo esgotado"):
                run(tmp_path, [sys.executable, "-I", "-c", "import time; time.sleep(30)"])
            assert other.poll() is None
            out, _ = other.communicate(b"ok\n", timeout=5)
            assert out == b"ok\n" and other.returncode == 12
        finally:
            if other.poll() is None:
                other.kill()
