"""Read only bounded, authorized committed source from synthetic repositories."""

import json
import os
from pathlib import Path
import socket
import subprocess

import pytest

from anaconda_harness import reader, snapshot
from anaconda_harness.policy import set_policy


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout.decode("ascii").strip()


def write(repo: Path, path: str, content: str | bytes) -> None:
    destination = repo.joinpath(*path.split("/"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)


def commit(repo: Path) -> str:
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Synthetic Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in tuple(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "-q")
    git(directory, "config", "core.autocrlf", "false")
    return directory


def test_paginated_committed_file_with_windows_separator_and_spaces(repo, tmp_path, monkeypatch):
    source = "".join(f"line {number}\n" for number in range(1, 126))
    write(repo, "src/file name.py", source)
    write(repo, "src/sibling.py", "unrelated")
    revision = commit(repo)
    write(repo, "src/file name.py", "uncommitted change\n")
    scopes = []
    original = snapshot._tree_records

    def record_tree(repo_path, tree, scope, env, deadline):
        scopes.append(scope)
        return original(repo_path, tree, scope, env, deadline)

    monkeypatch.setattr(snapshot, "_tree_records", record_tree)
    first = reader.read_source(repo, "src", r"src\file name.py", tmp_path / "ledger")
    second = reader.read_source(repo, "src", "src/file name.py", tmp_path / "ledger", start=61)
    last = reader.read_source(repo, "src", "src/file name.py", tmp_path / "ledger", start=121)

    assert first == {"path": "src/file name.py", "commit": revision, "start": 1,
                     "total_lines": 125, "lines": [f"line {n}" for n in range(1, 61)],
                     "next_line": 61, "withheld": False}
    assert second["lines"] == [f"line {n}" for n in range(61, 121)]
    assert second["next_line"] == 121
    assert last["lines"] == [f"line {n}" for n in range(121, 126)]
    assert last["next_line"] is None
    assert scopes == ["src/file name.py"] * 3


def test_privacy_check_withholds_whole_file_even_if_flag_is_off_page(repo, tmp_path, capsys, monkeypatch):
    source = "safe line\n" * 70 + "password = 'synthetic-private-value'\n"
    write(repo, "src/example.py", source)
    revision = commit(repo)

    def no_network(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    monkeypatch.setattr(socket, "socket", no_network)
    result = reader.read_source(repo, "src", "src/example.py", tmp_path / "ledger")

    assert result == {"path": "src/example.py", "commit": revision, "start": 1,
                      "total_lines": 71, "lines": [], "next_line": None, "withheld": True,
                      "flags": [{"line": 71, "rule": "sensitive_assignment"}]}
    assert "synthetic-private-value" not in json.dumps(result)
    assert "safe line" not in json.dumps(result)
    assert capsys.readouterr() == ("", "")


def test_escape_terminal_controls_in_returned_lines(repo, tmp_path):
    write(repo, "safe.py", "a\tb\ntext\u009bcontrol\u202eend\n")
    commit(repo)
    result = reader.read_source(repo, ".", "safe.py", tmp_path / "ledger")
    assert result["lines"] == [r"a\u0009b", r"text\u009bcontrol\u202eend"]


@pytest.mark.parametrize("start,limit", [(0, 60), (-1, 60), (True, 60), (1, 0), (1, 101), (1, True)])
def test_rejects_invalid_pagination_before_reading(repo, tmp_path, start, limit, monkeypatch):
    def unexpected_inventory(*args, **kwargs):
        raise AssertionError("invalid pagination must not read Git")

    monkeypatch.setattr(snapshot, "inventory", unexpected_inventory)
    with pytest.raises(ValueError):
        reader.read_source(repo, ".", "safe.py", tmp_path / "ledger", start=start, limit=limit)


@pytest.mark.parametrize("path", ["../outside.py", "src/../../outside.py", "/outside.py", "C:\\outside.py", "."])
def test_rejects_invalid_path_without_echoing_it(repo, tmp_path, path):
    write(repo, "src/safe.py", "safe")
    commit(repo)
    with pytest.raises(ValueError) as exc:
        reader.read_source(repo, "src", path, tmp_path / "ledger")
    if path != ".":
        assert path not in str(exc.value)


def test_policy_and_component_scope_deny_before_file_lookup(repo, tmp_path, monkeypatch):
    write(repo, "src/allowed.py", "allowed")
    write(repo, "src/blocked.py", "blocked")
    write(repo, "src2/outside.py", "outside")
    commit(repo)
    data_dir = tmp_path / "ledger"
    set_policy(data_dir, repo, ["src"], ["src/blocked.py"], False)
    assert reader.read_source(repo, "src", "src/allowed.py", data_dir)["lines"] == ["allowed"]

    def unexpected_inventory(*args, **kwargs):
        raise AssertionError("denied paths must not be inventoried")

    monkeypatch.setattr(snapshot, "inventory", unexpected_inventory)
    for scope, path in (("src", "src/blocked.py"), ("src", "src2/outside.py"),
                        (".", "src/allowed.py")):
        with pytest.raises(ValueError):
            reader.read_source(repo, scope, path, data_dir)


def test_nested_repository_cannot_expand_scope_before_file_lookup(repo, tmp_path, monkeypatch):
    write(repo, "src/allowed.py", "allowed")
    write(repo, "outside.py", "outside")
    commit(repo)
    original_run = snapshot._run
    commands = []

    def record_run(repo_path, args, env, deadline, data=None):
        commands.append(args)
        return original_run(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record_run)
    with pytest.raises(ValueError):
        reader.read_source(repo / "src", ".", "outside.py", tmp_path / "ledger")
    assert all("ls-tree" not in command for command in commands)


def test_directory_missing_oversized_binary_and_ineligible_files_are_rejected(repo, tmp_path, monkeypatch):
    write(repo, "src/folder/nested.py", "nested")
    write(repo, "src/note.txt", "note")
    write(repo, "src/binary.py", b"binary\x00")
    write(repo, "src/large.py", "x" * (snapshot.MAX_FILE_BYTES + 1))
    commit(repo)
    original = snapshot._tree_records
    scopes = []

    def record_tree(repo_path, tree, scope, env, deadline):
        scopes.append(scope)
        return original(repo_path, tree, scope, env, deadline)

    monkeypatch.setattr(snapshot, "_tree_records", record_tree)
    for path in ("src/folder", "src/missing.py", "src/note.txt", "src/binary.py", "src/large.py"):
        with pytest.raises(ValueError) as exc:
            reader.read_source(repo, "src", path, tmp_path / "ledger")
        assert path not in str(exc.value)
    assert "src/folder" not in scopes


def test_changed_head_between_preflight_and_inventory_is_rejected(repo, tmp_path, monkeypatch):
    write(repo, "a.py", "first")
    commit(repo)
    original = snapshot.inventory

    def change_head(*args, **kwargs):
        write(repo, "a.py", "second")
        commit(repo)
        return original(*args, **kwargs)

    monkeypatch.setattr(snapshot, "inventory", change_head)
    with pytest.raises(ValueError, match="HEAD"):
        reader.read_source(repo, ".", "a.py", tmp_path / "ledger")
