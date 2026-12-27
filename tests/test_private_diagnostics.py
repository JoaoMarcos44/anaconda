"""Diagnostics are a public output, including when a caller saves the JSON directly."""
import json
import socket
import subprocess
from uuid import uuid4

import pytest

from anaconda_harness import cli, local_tools, terminal


@pytest.fixture
def tools(monkeypatch):
    binaries = {
        "git": r"C:\Program Files\Git\cmd\git.exe",
        "codex": "/home/user/.local/bin/codex",
        "claude": "/opt/My Tools/claude",
    }

    def forbidden(*args, **kwargs):
        pytest.fail("diagnostics must not start a process or contact a service")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(local_tools, "_git_executable", lambda: binaries["git"])
    monkeypatch.setattr(local_tools.codex, "installed_path", lambda: binaries["codex"])
    monkeypatch.setattr(local_tools.claude_code, "installed_path", lambda: binaries["claude"])
    monkeypatch.setattr(local_tools.sys, "executable", "/opt/Python 3.14/bin/python")
    return binaries


@pytest.mark.parametrize("binary", ["git", "codex", "claude", "python"])
@pytest.mark.parametrize("pattern", [
    "/opt/token={}/bin/tool", r"C:\Users\{}@lab.invalid\tool.exe", r"C:\acct\ghp_{}\tool.exe",
    "/Users/[privado]{}[/privado]/app", r"C:\api_key%3D{}\tool.exe", "/opt/user:{}@host.example/tool",
])
def test_diagnostics_hide_only_the_affected_path(tools, monkeypatch, capsys, binary, pattern):
    marker = "Canary95" + uuid4().hex[:16]
    path = pattern.format(marker)
    if binary == "python":
        monkeypatch.setattr(local_tools.sys, "executable", path)
    else:
        tools[binary] = path
    report = local_tools.doctor()
    records = []
    assert cli.main(["--doctor"], on_json=records.append) == 0
    assert cli.main(["--doctor"]) == 0
    captured = capsys.readouterr()
    assert not captured.err
    assert marker not in captured.out
    assert json.loads(captured.out) == report and records == [report]
    hidden = "[caminho oculto]"
    assert json.dumps(report).count(hidden) == 1
    assert report["python"]["executable"] == (hidden if binary == "python" else local_tools.sys.executable)
    for name, value in tools.items():
        assert report["executables"][name] == {"available": True, "path": hidden if binary == name else value}
    assert all(provider["cli_available"] is True for provider in report["providers"].values())


@pytest.mark.parametrize("surface", ["repl", "cli"])
@pytest.mark.parametrize("color", [True, False])
def test_screens_do_not_reveal_a_private_tool_directory(tools, capsys, rich_tty, surface, color):
    marker = "Canary95" + uuid4().hex[:16]
    tools["git"] = "/users/" + marker + "@contact.invalid/git"
    rich_tty(color=color, width=160)
    if surface == "cli":
        assert cli.main(["--doctor"]) == 0
    else:
        terminal.Session().execute("/diagnostico")
    out, err = capsys.readouterr()
    assert marker not in out + err
    assert "[caminho oculto]" in out and "git" in out
    assert "/home/user/.local/bin/codex" in out


def test_ordinary_install_paths_and_missing_binaries_survive_unchanged(tools, capsys):
    tools.update(git=None, codex=r"C:\Tools\KeyTools\codex.exe", claude="/home/ana/tokenizer/bin/claude")
    assert cli.main(["--doctor"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["executables"] == {key: {"available": path is not None, "path": path} for key, path in tools.items()}
    assert report["python"]["executable"] == "/opt/Python 3.14/bin/python"
