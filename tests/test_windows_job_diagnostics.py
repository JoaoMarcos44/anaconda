"""Offline Windows diagnostics must report what the job returned, not a successful setter."""
from ctypes import wintypes
import ctypes
import json
import socket
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, i18n, local_tools, terminal, windows_job


_ALL = {"job_memory": True, "active_processes": True, "kill_on_close": True, "ui_restrictions": True}
_WARNING = "O Windows não confirmou todas as restrições. Evite testar patches e executar o RSI neste ambiente."


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.setattr(local_tools, "sys", SimpleNamespace(platform="win32", executable="C:/Python/python.exe"))
    monkeypatch.setattr(local_tools, "_git_executable", lambda: None)
    monkeypatch.setattr(local_tools.codex, "installed_path", lambda: None)
    monkeypatch.setattr(local_tools.claude_code, "installed_path", lambda: None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("doctor started a command"))
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("doctor contacted a service"))

    def run(*, flags=0x2208, memory=2**31, slots=31, ui=0xff, fail_at=None, short=None):
        api = Mock(spec=["CreateJobObjectW", "SetInformationJobObject", "QueryInformationJobObject",
                         "CloseHandle", "OpenProcess", "AssignProcessToJobObject", "TerminateJobObject",
                         "IsProcessInJob", "WaitForSingleObject"])
        job = 123456
        events = []

        def record(event):
            events.append(event)
            if event == fail_at:
                raise OSError("private synthetic diagnostic")

        def create(attributes, name):
            assert (attributes, name) == (None, None)
            record("create")
            return job

        def configure(handle, kind, buf, size):
            assert handle == job
            if kind == 9:
                assert size == ctypes.sizeof(windows_job._ExtendedLimits)
                data = windows_job._ExtendedLimits.from_buffer_copy(ctypes.string_at(buf, size))
                assert data.JobMemoryLimit == 2**31
                assert data.BasicLimitInformation.ActiveProcessLimit == 31
                assert data.BasicLimitInformation.LimitFlags == 0x2208
            else:
                assert kind == 4 and size == ctypes.sizeof(wintypes.DWORD)
                assert ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value == 0xff
            record(f"set-{kind}")
            return 1

        def read(handle, kind, buf, size, written):
            assert handle == job
            record(f"read-{kind}")
            if kind == 9:
                data = windows_job._ExtendedLimits()
                data.BasicLimitInformation.LimitFlags = flags
                data.BasicLimitInformation.ActiveProcessLimit = slots
                data.JobMemoryLimit = memory
            else:
                assert kind == 4
                data = wintypes.DWORD(ui)
            assert size == ctypes.sizeof(data)
            ctypes.memmove(buf, ctypes.byref(data), size)
            ctypes.cast(written, ctypes.POINTER(wintypes.DWORD)).contents.value = size - int(short == kind)
            return 1

        def close(handle):
            assert handle == job
            record("close")
            return 1

        api.CreateJobObjectW.side_effect = create
        api.SetInformationJobObject.side_effect = configure
        api.QueryInformationJobObject.side_effect = read
        api.CloseHandle.side_effect = close
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: api, raising=False)
        report = local_tools.doctor()
        assert "private synthetic diagnostic" not in json.dumps(report)
        status = report["windows_job"]
        assert not api.OpenProcess.called and not api.AssignProcessToJobObject.called
        assert not api.TerminateJobObject.called
        if fail_at == "create":
            assert events == ["create"]
        else:
            assert events.count("close") == 1 and events[-1] == "close"
        if not fail_at:
            assert events == ["create", "set-9", "set-4", "read-9", "read-4", "close"]
        return status

    return run


def _expected(*missing):
    if not missing:
        return _ALL.copy()
    return {**_ALL, **dict.fromkeys(missing, False), "reason": _WARNING}


def test_all_exact_limits_confirmed_and_no_stale_result(probe):
    assert probe() == _expected()
    assert probe(flags=0, memory=0, slots=0, ui=0) == _expected(*_ALL)
    assert probe(flags=0x2208 | 0x100) == _expected()


@pytest.mark.parametrize("case,missing", [
    ({"flags": 0x2200}, "active_processes"),
    ({"flags": 0x0208}, "kill_on_close"),
    ({"flags": 0x2008}, "job_memory"),
    ({"slots": 30}, "active_processes"),
    ({"slots": 32}, "active_processes"),
    ({"memory": 2**31 - 1}, "job_memory"),
    ({"memory": 2**31 + 1}, "job_memory"),
    *[({"ui": 0xff ^ (1 << n)}, "ui_restrictions") for n in range(8)],
])
def test_each_flag_and_each_exact_limit_is_required(probe, case, missing):
    assert probe(**case) == _expected(missing)


@pytest.mark.parametrize("step", ["create", "set-9", "set-4", "read-9", "read-4", "close"])
def test_unavailable_apis_cannot_report_confirmation_or_leak_diagnostics(probe, step):
    assert probe(fail_at=step) == _expected(*_ALL)


@pytest.mark.parametrize("kind", [4, 9])
def test_partial_reads_are_not_success(probe, kind):
    assert probe(short=kind) == _expected(*_ALL)


def test_non_windows_reports_keep_their_original_keys(monkeypatch):
    monkeypatch.setattr(local_tools, "sys", SimpleNamespace(platform="linux", executable="/usr/bin/python"))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: pytest.fail("unexpected Windows API"), raising=False)
    assert set(local_tools.doctor()) == {"python", "package", "executables", "providers"}


@pytest.mark.parametrize("locale", ["pt", "en"])
@pytest.mark.parametrize("surface", ["cli", "repl"])
@pytest.mark.parametrize("ready", [False, True])
def test_human_views_distinguish_configuration_from_enforcement(probe, monkeypatch, rich_tty, capsys,
                                                                 locale, surface, ready):
    info = probe(ui=0xff if ready else 0)
    rich_tty(width=152)
    with i18n.using(locale):
        if surface == "cli":
            monkeypatch.setattr(cli, "doctor", lambda: {"windows_job": info})
            assert cli.main(["--doctor"]) == 0
        else:
            monkeypatch.setattr(terminal, "doctor", lambda: {"windows_job": info})
            terminal.Session().execute("/diagnostico")
    out, err = capsys.readouterr()
    assert not err
    pt = locale == "pt"
    for label in (["Configuração informada pelo Windows", "Memória do grupo", "Processos ativos",
                   "Encerramento do grupo", "Restrições da interface"] if pt else
                  ["Settings reported by Windows", "Job memory", "Active processes",
                   "Job termination on close", "User interface restrictions"]):
        assert label in out
    assert ("Evite testar patches" in out) == (pt and not ready)
    assert ("Avoid testing patches" in out) == (not pt and not ready)
    assert "windows_job" not in out and "True" not in out and "False" not in out
