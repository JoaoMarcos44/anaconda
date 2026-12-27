"""Synthetic Windows process, console, and temporary-directory regressions."""

import ctypes
from ctypes import wintypes
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time
from types import SimpleNamespace

import pytest

from anaconda_harness import claude_code, processes
from anaconda_harness.circuit_breaker import CircuitBreaker


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows process and directory behavior")


def hold_current_directory(directory):
    code = "import sys; print('ready', flush=True); sys.stdin.buffer.read(1)"
    process = subprocess.Popen([sys._base_executable, "-I", "-c", code], cwd=directory,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    if process.stdout.readline().strip() != b"ready":
        stop_holder(process)
        raise RuntimeError("synthetic holder did not start")
    return process


def stop_holder(process):
    try:
        if process.poll() is None:
            try:
                process.stdin.write(b"x")
                process.stdin.flush()
            except (BrokenPipeError, ValueError):
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    finally:
        process.stdin.close()
        process.stdout.close()


def delete_owned_directory(directory, root):
    path = Path(directory).resolve()
    assert path != root.resolve() and path.is_relative_to(root.resolve())
    if path.exists():
        shutil.rmtree(path)


@pytest.fixture
def deferred_cleanup(monkeypatch):
    # Do not intercept other libraries registering their own handlers, e.g. weakref.finalize.
    later = []
    monkeypatch.setattr(processes, "atexit", SimpleNamespace(register=lambda *call, **options: later.append((call, options))))
    return later


def test_process_cwd_reproduces_windows_sharing_violation(tmp_path):
    directory = tempfile.TemporaryDirectory(dir=tmp_path)
    holder = hold_current_directory(directory.name)
    try:
        with pytest.raises(OSError) as error:
            directory.cleanup()
        assert error.value.winerror == 32
    finally:
        stop_holder(holder)
        # The process handle can be signalled just before Windows releases its cwd.
        deadline = time.monotonic() + 2
        while True:
            try:
                directory.cleanup()
                break
            except PermissionError as exc:
                if exc.winerror != 32 or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
    assert not Path(directory.name).exists()


def test_temporary_workdir_retries_only_until_holder_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    release = holder = directory = None
    try:
        with processes.temporary_workdir(prefix="fixture-") as directory:
            holder = hold_current_directory(directory)

            def unlock():
                time.sleep(0.25)
                stop_holder(holder)

            release = Thread(target=unlock)
            release.start()
        assert not Path(directory).exists()
    finally:
        if release is not None:
            release.join(timeout=5)
            assert not release.is_alive()
        elif holder is not None:
            stop_holder(holder)
        if directory is not None:
            delete_owned_directory(directory, tmp_path)


def test_temporary_workdir_leaves_a_folder_in_use_for_the_end_of_the_program(tmp_path, monkeypatch, deferred_cleanup):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    directory = holder = None
    try:
        with processes.temporary_workdir(prefix="fixture-") as directory:
            holder = hold_current_directory(directory)
        ((cleanup, path), options), = deferred_cleanup
        assert path == directory and not options
        assert Path(directory).exists() and holder.poll() is None
        stop_holder(holder)
        assert holder.returncode == 0
        holder = None
        # Test the registered cleanup. A signalled Windows process can still hold its cwd.
        cleanup(path, **options)
        assert not Path(directory).exists()
    finally:
        if holder is not None:
            stop_holder(holder)
        if directory is not None:
            delete_owned_directory(directory, tmp_path)


def test_temporary_workdir_does_not_retry_unrelated_errors(tmp_path, monkeypatch):
    calls = []

    class FakeDirectory:
        name = str(tmp_path)

        def cleanup(self):
            calls.append(1)
            raise PermissionError(13, "synthetic permission failure")

    monkeypatch.setattr(processes.tempfile, "TemporaryDirectory", lambda **kwargs: FakeDirectory())
    with pytest.raises(PermissionError, match="synthetic permission failure"):
        with processes.temporary_workdir(prefix="fixture-"):
            pass
    assert calls == [1]


def test_launcher_uses_python_base_instead_of_venv_redirector(tmp_path):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    command = [sys._base_executable, "-I", "-c", "import sys; sys.stdin.buffer.read(1)"]
    with processes.owned_process(command, cwd=tmp_path, stdin=subprocess.PIPE,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        handle = kernel.OpenProcess(0x1000, False, child.pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(buffer))
            if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                raise ctypes.WinError(ctypes.get_last_error())
            assert Path(buffer.value).resolve() == Path(sys._base_executable).resolve()
        finally:
            kernel.CloseHandle(handle)


def test_launcher_and_client_do_not_create_console_when_parent_has_none(tmp_path):
    script = tmp_path / "without_console.py"
    source_root = Path(__file__).resolve().parents[1]
    script.write_text(
        "import subprocess, sys\n"
        f"sys.path.insert(0, {str(source_root)!r})\n"
        "from anaconda_harness.processes import owned_process\n"
        "command = [sys._base_executable, '-I', '-c', 'import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())']\n"
        f"with owned_process(command, cwd={str(tmp_path)!r}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:\n"
        "    output, errors = child.communicate(input=b'', timeout=10)\n"
        "    assert child.returncode == 0, errors\n"
        "print(output.decode('ascii').strip())\n", encoding="utf-8")
    run = subprocess.run([sys._base_executable, "-I", str(script)], cwd=tmp_path, capture_output=True,
                         creationflags=subprocess.CREATE_NO_WINDOW, timeout=20, check=True, text=True)
    assert run.stdout.strip() == "0", run.stdout


def test_claude_response_survives_transient_cwd_holder(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(claude_code, "_BREAKER", CircuitBreaker())
    monkeypatch.setattr(claude_code, "verified_binary", lambda: (["synthetic"], "a" * 64))
    monkeypatch.setattr(claude_code, "_check_auth", lambda *args: None)
    original_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path: False if path.name == ".git" else original_exists(path))
    release = holder = directory = None

    def capture(args, cwd, data, reader, deadline, **kwargs):
        nonlocal release, holder, directory
        if "--version" in args:
            return "2.1.300"
        assert json.loads(args[args.index("--settings") + 1])["disableAllHooks"] is True
        directory = cwd
        holder = hold_current_directory(cwd)

        def unlock():
            time.sleep(0.25)
            stop_holder(holder)

        release = Thread(target=unlock)
        release.start()
        event = {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn",
                 "num_turns": 1, "modelUsage": {"test-model": {}}, "result": "synthetic response"}
        events = [{"type": "system", "subtype": "hook_started"},
                  {"type": "system", "subtype": "hook_response"}, event]
        return reader(io.BytesIO(b"".join(json.dumps(item).encode() + b"\n" for item in events)))

    monkeypatch.setattr(claude_code, "_capture", capture)
    try:
        reply = claude_code.complete("synthetic request", "test-model", authorized=True)
        assert reply.text == "synthetic response" and reply.execution["provider_calls"] == 1
        assert reply.execution["response_sha256"] == hashlib.sha256(b"synthetic response").hexdigest()
        assert reply.execution["hook_events"] == {"hook_started": 1, "hook_response": 1}
        assert not Path(directory).exists()
    finally:
        if release is not None:
            release.join(timeout=5)
            assert not release.is_alive()
        elif holder is not None:
            stop_holder(holder)
        if directory is not None:
            delete_owned_directory(directory, tmp_path)


def test_claude_persistent_holder_preserves_the_reply_and_defers_only_cleanup(tmp_path, monkeypatch, deferred_cleanup):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(claude_code, "_BREAKER", CircuitBreaker())
    monkeypatch.setattr(claude_code, "verified_binary", lambda: (["synthetic"], "a" * 64))
    monkeypatch.setattr(claude_code, "_check_auth", lambda *args: None)
    original_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path: False if path.name == ".git" else original_exists(path))
    holder = directory = None

    def capture(args, cwd, data, reader, deadline, **kwargs):
        nonlocal holder, directory
        if "--version" in args:
            return "2.1.300"
        directory = cwd
        holder = hold_current_directory(cwd)
        event = {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn",
                 "num_turns": 1, "modelUsage": {"test-model": {}}, "result": "synthetic response"}
        return reader(io.BytesIO(json.dumps(event).encode() + b"\n"))

    monkeypatch.setattr(claude_code, "_capture", capture)
    try:
        reply = claude_code.complete("synthetic request", "test-model", authorized=True)
        assert reply.text == "synthetic response" and reply.execution["provider_calls"] == 1
        assert reply.execution["response_sha256"] == hashlib.sha256(b"synthetic response").hexdigest()
        assert holder.poll() is None and Path(directory).exists()
        ((cleanup, path), options), = deferred_cleanup
        assert path == directory
        stop_holder(holder)
        holder = None
        cleanup(path, **options)
        assert not Path(directory).exists()
    finally:
        if holder is not None:
            stop_holder(holder)
        if directory is not None:
            delete_owned_directory(directory, tmp_path)
