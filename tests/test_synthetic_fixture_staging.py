"""Only declared files are needed to create an ordinary synthetic Git repository."""
import json
import subprocess

import pytest

from anaconda_harness import experiment_data


def test_plain_fixture_does_not_need_a_git_directory_scan(tmp_path, monkeypatch):
    trace = tmp_path / "trace.jsonl"
    environment = experiment_data._environment()
    environment["GIT_TRACE2_EVENT"] = trace.as_posix()
    monkeypatch.setattr(experiment_data, "_environment", lambda: environment.copy())
    root = tmp_path / "project"
    files = {"src/café.py": "value = 7\n", "lib/-literal.py": "def helper(): return 3\n"}
    commit = experiment_data.fixture_repository(root, files, "Synthetic files")
    assert len(commit) == 40
    records = [json.loads(line) for line in trace.read_bytes().splitlines()]
    commands = {row["sid"]: row["name"] for row in records if row["event"] == "cmd_name"}
    assert "init" in commands.values() and "commit" in commands.values()
    scans = [commands[row["sid"]] for row in records if row["event"] == "region_enter"
             and row.get("category") == "dir" and row.get("label") == "read_directory"]
    assert scans == []


@pytest.mark.parametrize("problem", ["timeout", "nonzero-exit", "ignored-path"])
def test_staging_failure_keeps_the_same_timeout_and_never_creates_a_commit(tmp_path, monkeypatch, problem):
    calls = []
    original = subprocess.check_output

    def interrupt(command, **options):
        calls.append(command)
        if "update-index" in command or "add" in command:
            assert options["timeout"] == 30
            if problem == "timeout":
                raise subprocess.TimeoutExpired(command, 30)
            if problem == "ignored-path":
                assert options["stderr"] == subprocess.STDOUT
                return b"Ignoring path app.py\n"
            raise subprocess.CalledProcessError(1, command)
        return original(command, **options)

    monkeypatch.setattr(subprocess, "check_output", interrupt)
    with pytest.raises(ValueError, match="fixture sintética"):
        experiment_data.fixture_repository(tmp_path / "repo", {"app.py": "number = 1\n"}, "Synthetic")
    assert len(calls) == 2 and "init" in calls[0]
    assert not any("commit" in command for command in calls)
