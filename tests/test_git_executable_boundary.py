"""Exercise Git selection with inert paths and mocked process starts."""

import os
from pathlib import Path
import shlex
from types import SimpleNamespace

import pytest

from anaconda_harness import executables, policy, sandbox_git, snapshot
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def target(tmp_path, monkeypatch):
    checkout = tmp_path / "target"
    (checkout / ".git").mkdir(parents=True)
    (checkout / "src").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / ".git").mkdir()
    monkeypatch.chdir(elsewhere)
    return checkout


def test_executable_search_skips_target_path_entry(target, tmp_path, monkeypatch):
    target_bin = target / "bin"
    trusted = tmp_path / "trusted"
    target_bin.mkdir()
    trusted.mkdir()
    checked = []
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(target_bin), str(trusted)])
    monkeypatch.setattr(executables.shutil, "which", lambda path: checked.append(path) or None)

    assert executables.select("git.exe", excluded_roots=(target,)) is None
    assert checked == [str(trusted / "git.exe")]


def test_repository_probe_does_not_start_target_git(target, tmp_path, monkeypatch):
    trusted = tmp_path / "trusted" / "git.exe"
    selections = []
    launches = []
    def select(name, **options):
        selections.append((name, options))
        return str(trusted)

    def run(command, **options):
        launches.append(command)
        return SimpleNamespace(stdout=b"safe output")

    monkeypatch.setattr(snapshot, "select_executable", select)
    monkeypatch.setattr(snapshot.subprocess, "run", run)

    assert snapshot._run(target / "src", ["rev-parse"], {}, float("inf")) == b"safe output"
    assert launches[0][0] == str(trusted)
    assert target in selections[0][1]["excluded_roots"]


def test_repository_probe_fails_closed_without_external_git(target, monkeypatch):
    monkeypatch.setattr(snapshot, "select_executable", lambda *args, **kwargs: None)
    monkeypatch.setattr(snapshot.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected process start"))

    with pytest.raises(ValueError, match="Git"):
        snapshot._run(target / "src", ["rev-parse"], {}, float("inf"))


def test_patch_git_excludes_repository_before_start(target, tmp_path, monkeypatch):
    trusted = tmp_path / "trusted" / "git.exe"
    selections = []
    launches = []

    def select(repo):
        selections.append(repo)
        return str(trusted)

    def run(command, **options):
        launches.append(command)
        return SimpleNamespace(returncode=0, stdout=b"safe output")

    monkeypatch.setattr(sandbox_git, "_git_executable", select)
    monkeypatch.setattr(sandbox_git.subprocess, "run", run)

    result = sandbox_git._git(target / "src", ["status"])
    assert result.output == "safe output"
    assert selections == [target / "src"]
    assert launches[0][0] == str(trusted)


def test_worktree_reuses_target_selected_git(tmp_path, monkeypatch):
    target = tmp_path / "repository"
    commit = fixture_repository(target, {"value.py": "VALUE = 1\n"}, "base")
    trusted = snapshot._git_executable(target)
    selections = []
    launches = []
    real_run = sandbox_git.subprocess.run

    def select(repo):
        selections.append(repo)
        return str(trusted)

    def run(command, **options):
        launches.append(command)
        return real_run(command, **options)

    monkeypatch.setattr(sandbox_git, "_git_executable", select)
    monkeypatch.setattr(sandbox_git.subprocess, "run", run)

    patch = "--- a/value.py\n+++ b/value.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n"
    with sandbox_git.with_worktree(target, commit) as worktree:
        applied = sandbox_git.apply_patch(worktree, patch)
        assert (worktree / "value.py").read_text() == "VALUE = 2\n"

    operations = [command[command.index("-C") + 2:] for command in launches]
    assert applied.code == 0
    assert selections == [target]
    assert all(command[0] == str(trusted) for command in launches)
    if os.name == "nt":
        assert all("core.longpaths=true" in command for command in launches)
    assert ["apply", "--check", "-"] in operations
    assert ["apply", "-"] in operations
    assert ["worktree", "remove", "--force", str(worktree)] in operations
    assert ["worktree", "prune"] in operations
    assert (target / "value.py").read_text() == "VALUE = 1\n"
    sandbox_git._git(target, ["status", "--porcelain"])
    assert selections == [target, target]


@pytest.mark.skipif(os.name == "nt", reason="POSIX inert shell fixture; selector checks cover Windows separately")
def test_patch_git_skips_real_target_path_candidate(target, tmp_path, monkeypatch):
    candidate_dir = target / "bin"
    candidate_dir.mkdir()
    marker = tmp_path / "untrusted-git-ran"
    candidate = candidate_dir / "git"
    candidate.write_text("#!/bin/sh\nprintf invoked > " + shlex.quote(str(marker)) + "\nexit 0\n")
    candidate.chmod(0o700)
    monkeypatch.setenv("PATH", str(candidate_dir) + os.pathsep + os.environ.get("PATH", ""))

    result = sandbox_git._git(target / "src", ["--version"])

    assert result.code == 0 and result.output.startswith("git version")
    assert not marker.exists()


def test_patch_git_fails_closed_without_external_git(target, monkeypatch):
    monkeypatch.setattr(snapshot, "select_executable", lambda *args, **kwargs: None)
    monkeypatch.setattr(sandbox_git.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected process start"))
    with pytest.raises(ValueError, match="Git"):
        sandbox_git._git(target / "src", ["status"])


def test_failed_worktree_resets_pinned_git(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    selected = []
    monkeypatch.setattr(sandbox_git, "_git_executable", lambda path: selected.append(path) or "external-git")
    monkeypatch.setattr(sandbox_git, "_scan_orphans", lambda path: (_ for _ in ()).throw(OSError("scan failed")))
    with pytest.raises(OSError, match="scan failed"):
        with sandbox_git.with_worktree(repo, "HEAD"):
            pytest.fail("worktree was not created")
    monkeypatch.setattr(sandbox_git.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b""))
    sandbox_git._git(repo, ["status"])
    assert selected == [repo, repo]


def test_tree_probe_uses_same_repository_boundary(target, tmp_path, monkeypatch):
    trusted = tmp_path / "trusted" / "git.exe"
    launches = []
    selections = []
    def select(name, **options):
        selections.append(options)
        return str(trusted)
    monkeypatch.setattr(snapshot, "select_executable", select)

    class StopBeforeStart(Exception):
        pass

    def popen(command, **options):
        launches.append(command)
        raise StopBeforeStart

    monkeypatch.setattr(snapshot.subprocess, "Popen", popen)
    with pytest.raises(StopBeforeStart):
        list(snapshot._tree_records(target / "src", "a" * 40, ".", {}, float("inf")))
    assert launches[0][0] == str(trusted)
    assert target in selections[0]["excluded_roots"]


@pytest.mark.parametrize("method", ["run", "popen"])
def test_policy_uses_repository_exclusion_before_start(target, tmp_path, monkeypatch, method):
    selected = []
    trusted = tmp_path / "trusted" / "git.exe"

    def select(name, **options):
        selected.append(options)
        return str(trusted)

    class StopBeforeStart(Exception):
        pass

    def process(command, **options):
        assert command[0] == str(trusted)
        raise StopBeforeStart

    monkeypatch.setattr(snapshot, "select_executable", select)
    monkeypatch.setattr(policy.subprocess, "run" if method == "run" else "Popen", process)
    with pytest.raises(StopBeforeStart):
        if method == "run":
            store = SimpleNamespace(path=target / "ledger" / "db.sqlite3")
            policy._ensure_untracked(store, str(target))
        else:
            policy._windows_tracked(str(target), ["ls-files"], "ledger", {})
    assert target in selected[0]["excluded_roots"]


def test_path_entry_text_inside_checkout_is_rejected_before_resolving(target, tmp_path, monkeypatch):
    alias, outside, trusted = target / "alias", tmp_path / "outside", tmp_path / "trusted"
    outside.mkdir()
    trusted.mkdir()
    real_resolve = Path.resolve
    checked = []

    def resolve(path, *args, **kwargs):
        if path == alias:
            return outside
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(alias), str(trusted)])
    monkeypatch.setattr(executables.shutil, "which", lambda path: checked.append(path) or None)
    assert executables.select("git.exe", excluded_roots=(target,)) is None
    assert checked == [str(trusted / "git.exe")]


def test_aliased_checkout_text_is_not_lost_during_exclusion(target, tmp_path, monkeypatch):
    alias, outside, trusted = tmp_path / "checkout-alias", tmp_path / "outside", tmp_path / "trusted"
    outside.mkdir()
    trusted.mkdir()
    real_resolve = Path.resolve
    checked = []

    def resolve(path, *args, **kwargs):
        if path == alias:
            return target
        if path == alias / "bin":
            return outside
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(alias / "bin"), str(trusted)])
    monkeypatch.setattr(executables.shutil, "which", lambda path: checked.append(path) or None)
    assert executables.select("git.exe", excluded_roots=(alias,)) is None
    assert checked == [str(trusted / "git.exe")]


def test_alias_ancestor_of_path_entry_cannot_escape_resolved_checkout(target, tmp_path, monkeypatch):
    alias, outside, trusted = tmp_path / "checkout-alias", tmp_path / "outside", tmp_path / "trusted"
    outside.mkdir()
    trusted.mkdir()
    real_resolve = Path.resolve
    checked = []

    def resolve(path, *args, **kwargs):
        if path == alias:
            return target
        if path == alias / "bin":
            return outside
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(alias / "bin"), str(trusted)])
    monkeypatch.setattr(executables.shutil, "which", lambda path: checked.append(path) or None)
    assert executables.select("git.exe", excluded_roots=(target,)) is None
    assert checked == [str(trusted / "git.exe")]


def test_external_link_into_checkout_is_rejected(target, tmp_path, monkeypatch):
    directory = tmp_path / "trusted"
    directory.mkdir()
    candidate = directory / "git.exe"
    real_resolve = Path.resolve

    def resolve(path, *args, **kwargs):
        if path == candidate:
            return target / "bin" / "git.exe"
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(directory)])
    monkeypatch.setattr(executables.shutil, "which", lambda path: path)
    assert executables.select("git.exe", excluded_roots=(target,)) is None


def test_external_link_to_external_binary_is_allowed(target, tmp_path, monkeypatch):
    directory, real_dir = tmp_path / "trusted", tmp_path / "installed"
    directory.mkdir()
    real_dir.mkdir()
    candidate, real = directory / "git.exe", real_dir / "git-real.exe"
    real_resolve, real_is_file = Path.resolve, Path.is_file

    def resolve(path, *args, **kwargs):
        if path == candidate:
            return real
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(Path, "is_file", lambda path: True if path == real else real_is_file(path))
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(directory)])
    monkeypatch.setattr(executables.shutil, "which", lambda path: path)
    assert executables.select("git.exe", native_windows=True, excluded_roots=(target,)) == str(real)


def test_external_directory_link_outside_checkout_is_allowed(target, tmp_path, monkeypatch):
    alias, directory = tmp_path / "outside-alias", tmp_path / "trusted"
    directory.mkdir()
    candidate = directory / "git.exe"
    real_resolve, real_is_file = Path.resolve, Path.is_file

    def resolve(path, *args, **kwargs):
        if path == alias:
            return directory
        if path == candidate:
            return candidate
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(Path, "is_file", lambda path: True if path == candidate else real_is_file(path))
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(alias)])
    monkeypatch.setattr(executables.shutil, "which", lambda path: path)
    assert executables.select("git.exe", native_windows=True, excluded_roots=(target,)) == str(candidate)
