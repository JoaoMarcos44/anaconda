"""Inventory committed metadata before selectively loading bounded Git blobs."""

import os
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import snapshot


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
        "commit", "-qm", "fixture")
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


def test_inventory_records_metadata_without_loading_contents(repo, monkeypatch):
    write(repo, "src/good.py", "olá\n")
    write(repo, "src/binary.py", b"\xff\x00")
    write(repo, "src/large.py", "x" * (snapshot.MAX_FILE_BYTES + 1))
    write(repo, "src/notes.txt", "text")
    write(repo, "src/.hidden.py", "hidden")
    revision = commit(repo)
    original_run = snapshot._run

    def no_blob_read(repo_path, args, env, deadline, data=None):
        assert args != ["cat-file", "--batch"]
        return original_run(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", no_blob_read)
    index = snapshot.inventory(repo, "src")

    assert (index.repo, index.commit, index.scope) == (repo.resolve(), revision, "src")
    assert set(index.entries) == {"src/good.py", "src/binary.py"}
    assert index.entries["src/good.py"].oid == git(repo, "rev-parse", "HEAD:src/good.py")
    assert index.entries["src/good.py"].size == len("olá\n".encode("utf-8"))
    assert index.entries["src/binary.py"].size == 2
    assert index.skipped == {"extension": 1, "hidden": 1, "file_size": 1}


def test_inventory_includes_33rd_file_and_reads_in_requested_order(repo):
    for number in range(33):
        write(repo, f"src/file_{number:02}.py", str(number))
    commit(repo)

    index = snapshot.inventory(repo, "src")
    assert len(index.entries) == 33
    assert snapshot.read_inventory(index, ["src/file_32.py"]).files == {"src/file_32.py": "32"}

    requested = list(reversed(index.entries))
    result = snapshot.read_inventory(index, requested)
    assert list(result.files) == requested[:32]
    assert result.skipped == {"file_limit": 1}


def test_inventory_pins_blobs_when_head_moves(repo):
    write(repo, "src/a.py", "old a\n")
    write(repo, "src/b.py", "old b\n")
    first_commit = commit(repo)
    index = snapshot.inventory(repo, "src")
    write(repo, "src/a.py", "new a\n")
    commit(repo)

    result = snapshot.read_inventory(index, ["src/b.py", "src/a.py"])
    assert result.commit == first_commit
    assert result.files == {"src/b.py": "old b\n", "src/a.py": "old a\n"}
    assert list(result.files) == ["src/b.py", "src/a.py"]


@pytest.mark.parametrize("paths", [["a.py", "a.py"], ["missing.py"], ["a.py", 1]])
def test_read_rejects_invalid_or_repeated_paths_before_reading(repo, monkeypatch, paths):
    write(repo, "a.py", "safe\n")
    commit(repo)
    index = snapshot.inventory(repo, ".")

    def unexpected_read(*args, **kwargs):
        raise AssertionError("invalid request must not read blobs")

    monkeypatch.setattr(snapshot, "_run", unexpected_read)
    with pytest.raises(ValueError):
        snapshot.read_inventory(index, paths)


def test_read_respects_byte_limits_and_keeps_inventory_skip_counts(repo):
    for name in ("a.py", "b.py", "c.py"):
        write(repo, name, "x" * snapshot.MAX_FILE_BYTES)
    write(repo, "too-big.py", "x" * (snapshot.MAX_FILE_BYTES + 1))
    commit(repo)
    index = snapshot.inventory(repo, ".")

    result = snapshot.read_inventory(index, ["c.py", "a.py", "b.py"])
    assert list(result.files) == ["c.py", "a.py"]
    assert result.skipped == {"file_size": 1, "total_size": 1}


def test_read_reports_binary_and_encoding_without_changing_inventory(repo):
    write(repo, "a.py", b"\x00binary")
    write(repo, "b.py", b"\xffinvalid")
    write(repo, "c.py", "safe")
    commit(repo)
    index = snapshot.inventory(repo, ".")

    result = snapshot.read_inventory(index, ["a.py", "b.py", "c.py"])
    assert result.files == {"c.py": "safe"}
    assert result.skipped == {"binary": 1, "encoding": 1}
    assert index.skipped == {}


def test_policy_filter_runs_before_metadata_lookup(repo, monkeypatch):
    write(repo, "public.py", "public\n")
    write(repo, "private.py", "private\n")
    commit(repo)
    private_oid = git(repo, "rev-parse", "HEAD:private.py").encode("ascii")
    original_run = snapshot._run
    requests = []

    def record_requests(repo_path, args, env, deadline, data=None):
        if args and args[0] == "cat-file":
            requests.append(data)
        return original_run(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record_requests)
    index = snapshot.inventory(repo, ".", permits=lambda path: path == "public.py")

    assert list(index.entries) == ["public.py"]
    assert index.skipped == {"policy": 1}
    assert requests and all(private_oid not in request for request in requests)
    assert snapshot.read_inventory(index, ["public.py"]).files == {"public.py": "public\n"}
    with pytest.raises(ValueError):
        snapshot.read_inventory(index, ["private.py"])


def test_policy_exceptions_are_not_suppressed(repo):
    write(repo, "a.py", "a")
    commit(repo)

    def denied_by_error(path):
        raise RuntimeError("policy failed")

    with pytest.raises(RuntimeError, match="policy failed"):
        snapshot.inventory(repo, ".", permits=denied_by_error)


def test_metadata_and_blob_errors_are_not_suppressed(repo, monkeypatch):
    write(repo, "a.py", "a")
    commit(repo)
    original_run = snapshot._run

    def fail_metadata(repo_path, args, env, deadline, data=None):
        if args[0] == "cat-file":
            raise RuntimeError("metadata failed")
        return original_run(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", fail_metadata)
    with pytest.raises(RuntimeError, match="metadata failed"):
        snapshot.inventory(repo, ".")

    monkeypatch.setattr(snapshot, "_run", original_run)
    index = snapshot.inventory(repo, ".")

    def fail_contents(*args, **kwargs):
        raise RuntimeError("read failed")

    monkeypatch.setattr(snapshot, "_run", fail_contents)
    with pytest.raises(RuntimeError, match="read failed"):
        snapshot.read_inventory(index, ["a.py"])


def test_repository_root_does_not_require_a_commit_or_inventory(repo, monkeypatch):
    original_run = snapshot._run
    commands = []

    def record_commands(repo_path, args, env, deadline, data=None):
        commands.append(args)
        return original_run(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record_commands)
    assert snapshot.repository_root(repo) == repo.resolve()
    assert commands == [["rev-parse", "--show-toplevel"]]


_COMBINED_REVISION = ["rev-parse", "--show-toplevel", "--verify", "HEAD^{commit}"]
_ROOT = ["rev-parse", "--show-toplevel"]
_HEAD = ["rev-parse", "--verify", "HEAD^{commit}"]


@pytest.fixture
def revision_calls(monkeypatch):
    original_run = snapshot._run
    calls = []

    def observe(location, args, env, deadline, data=None):
        calls.append((location, args, env, deadline))
        return original_run(location, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", observe)
    return calls


@pytest.mark.parametrize("linked", [False, True])
def test_repository_revision_uses_one_git_and_reads_the_current_head(repo, revision_calls, linked):
    write(repo, "src/a.py", "first\n")
    first = commit(repo)
    location = repo
    if linked:
        location = repo.parent / "linked worktree"
        git(repo, "worktree", "add", "--detach", "-q", str(location))
        assert (location / ".git").is_file()
    assert snapshot.repository_revision(location) == (location.resolve(), first)
    write(location, "src/a.py", "second\n")
    second = commit(location)
    assert second != first
    assert snapshot.repository_revision(location) == (location.resolve(), second)
    assert [(path, args) for path, args, _, _ in revision_calls] == [(location.resolve(), _COMBINED_REVISION)] * 2


def test_repository_revision_from_subdirectory_does_not_try_combined_command(repo, revision_calls):
    write(repo, "src/a.py", "source\n")
    head = commit(repo)
    location = repo / "src"
    assert snapshot.repository_revision(location) == (repo.resolve(), head)
    assert [(path, args) for path, args, _, _ in revision_calls] == [(location.resolve(), _ROOT), (repo.resolve(), _HEAD)]


@pytest.mark.parametrize("inner_committed", [False, True])
def test_repository_revision_rechecks_outer_head_for_custom_worktree(repo, revision_calls, inner_committed):
    write(repo, "src/a.py", "outer\n")
    outer_head = commit(repo)
    nested = repo / "nested"
    nested.mkdir()
    git(nested, "init", "-q")
    if inner_committed:
        write(nested, "src/a.py", "inner\n")
        assert commit(nested) != outer_head
    git(nested, "config", "core.worktree", repo.as_posix())
    assert snapshot.repository_revision(nested) == (repo.resolve(), outer_head)
    assert [(path, args) for path, args, _, _ in revision_calls] == [
        (nested.resolve(), _COMBINED_REVISION), (nested.resolve(), _ROOT), (repo.resolve(), _HEAD),
    ]
    assert len({(id(env), deadline) for _, _, env, deadline in revision_calls}) == 1


def test_repository_revision_rejects_unborn_head_after_fallback(repo, revision_calls):
    with pytest.raises(ValueError, match="Git command failed"):
        snapshot.repository_revision(repo)
    assert [args for _, args, _, _ in revision_calls] == [_COMBINED_REVISION, _ROOT, _HEAD]


def test_repository_root_and_missing_scope(repo):
    write(repo, "src/a.py", "a")
    commit(repo)
    assert snapshot.repository_root(repo / "src") == repo.resolve()
    index = snapshot.inventory(repo, "missing", missing_ok=True)
    assert index.entries == {}
    assert index.skipped == {"scope_absent": 1}
    assert snapshot.read_inventory(index, []).skipped == {"scope_absent": 1}
    assert snapshot.capture(repo, "missing", missing_ok=True).skipped == {"scope_absent": 1}


def test_capture_uses_one_deadline_for_metadata_and_contents(repo, monkeypatch):
    write(repo, "a.py", "a")
    commit(repo)
    original_run = snapshot._run
    calls = []

    def record_deadline(repo_path, args, env, deadline, data=None):
        calls.append((tuple(args), deadline))
        return original_run(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record_deadline)
    assert snapshot.capture(repo, ".").files == {"a.py": "a"}
    commands = {args for args, _ in calls}
    assert ("cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)") in commands
    assert ("cat-file", "--batch") in commands
    assert len({deadline for _, deadline in calls}) == 1
