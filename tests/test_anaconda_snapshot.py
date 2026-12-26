"""Capture only bounded, committed source content from synthetic Git trees."""

from dataclasses import FrozenInstanceError
import os
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from anaconda_harness.policy import ScopePolicy
from anaconda_harness import executables, snapshot, updater


def test_git_executable_uses_absolute_path_entries_without_cwd_or_batch_shims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    shim_dir = tmp_path / "shim"
    trusted_dir = tmp_path / "trusted"
    trusted_dir.mkdir()
    (trusted_dir / "git.exe").write_bytes(b"fixture")
    entries = ["", ".", "relative", str(Path.cwd()), str(shim_dir), str(trusted_dir)]
    checked = []

    def which(candidate: str) -> str:
        checked.append(candidate)
        return candidate + ".bat" if Path(candidate).parent == shim_dir else candidate

    monkeypatch.setattr(snapshot, "os", SimpleNamespace(name="nt", get_exec_path=lambda: entries))
    monkeypatch.setattr(executables, "os", SimpleNamespace(get_exec_path=lambda: entries))
    monkeypatch.setattr(executables.shutil, "which", which)

    assert snapshot._git_executable() == str(trusted_dir / "git.exe")
    assert checked == [str(shim_dir / "git.exe"), str(trusted_dir / "git.exe")]


def test_git_executable_fails_if_no_absolute_path_entry_contains_native_git(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(snapshot, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(executables, "os", SimpleNamespace(get_exec_path=lambda: ["", ".", "relative"]))
    monkeypatch.setattr(executables.shutil, "which", lambda _: pytest.fail("relative PATH entry was checked"))

    with pytest.raises(ValueError, match="Git"):
        snapshot._git_executable()


def test_git_executable_rejects_checkout_target_but_allows_external_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".git").mkdir()
    subdir = checkout / "src"
    subdir.mkdir()
    name = "git.exe" if os.name == "nt" else "git"
    checkout_bin = checkout / "bin"
    checkout_bin.mkdir()
    unsafe = checkout_bin / name
    unsafe.write_text("fixture", encoding="utf-8")
    unsafe.chmod(0o755)
    external = tmp_path / "external"
    external.mkdir()
    target = external / ("git-real.exe" if os.name == "nt" else "git-real")
    target.write_text("fixture", encoding="utf-8")
    target.chmod(0o755)
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    try:
        (trusted / name).symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")

    monkeypatch.chdir(subdir)
    monkeypatch.setattr(executables, "os", SimpleNamespace(
        get_exec_path=lambda: [str(checkout_bin), str(trusted)]))

    assert snapshot._git_executable() == str(target.resolve())


def test_git_environment_overrides_repository_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", "4")
    monkeypatch.setenv("GIT_CONFIG_KEY_3", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_3", "untrusted-helper")

    env = snapshot._environment()

    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_0"] == "core.fsmonitor"
    assert env["GIT_CONFIG_VALUE_0"] == "false"
    assert env["GIT_CONFIG_KEY_1"] == "core.hooksPath"
    assert env["GIT_CONFIG_VALUE_1"] == os.devnull
    assert env["GIT_CONFIG_KEY_2"] == "maintenance.auto"
    assert env["GIT_CONFIG_VALUE_2"] == "false"
    assert "GIT_CONFIG_KEY_3" not in env
    assert "GIT_CONFIG_VALUE_3" not in env


def test_snapshot_git_processes_use_the_selected_absolute_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = str(tmp_path.parent / "trusted" / "git.exe")
    calls = []

    class SeenCommand(Exception):
        pass

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=b"ok")

    def popen(command, **kwargs):
        calls.append(command)
        raise SeenCommand

    monkeypatch.setattr(snapshot, "_git_executable", lambda repo: executable, raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)

    assert snapshot._run(tmp_path, ["status"], {}, time.monotonic() + 1) == b"ok"
    with pytest.raises(SeenCommand):
        list(snapshot._tree_records(tmp_path, "a" * 40, ".", {}, time.monotonic() + 1))
    assert len(calls) == 2
    assert all(command[0] == executable for command in calls)


def git(repo: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return result.stdout


def write(repo: Path, name: str, data: str | bytes) -> None:
    path = repo.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


def commit(repo: Path) -> str:
    git(repo, "add", "--all")
    git(
        repo,
        "-c", "user.name=Synthetic Test",
        "-c", "user.email=synthetic@example.invalid",
        "commit", "-qm", "synthetic fixture",
    )
    return git(repo, "rev-parse", "HEAD").decode("ascii").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    return repo


@pytest.mark.parametrize("environment", [os.environ.copy, snapshot._environment, updater._environment],
                         ids=["fixtures", "snapshot", "updater"])
@pytest.mark.parametrize("numbered_options", [True, False])
def test_isolated_git_disables_maintenance_without_editing_config(repo, environment, numbered_options):
    git(repo, "config", "--local", "maintenance.auto", "true")
    settings = environment()
    if not numbered_options:  # Git through 2.30 ignores the numbered entries.
        settings.pop("GIT_CONFIG_COUNT")
    value = subprocess.check_output(
        ["git", "-C", str(repo), "config", "--bool", "--get", "maintenance.auto"], env=settings,
    )
    assert value.strip() == b"false"
    assert git(repo, "config", "--local", "--get", "maintenance.auto").strip() == b"true"


def test_git_reads_do_not_load_global_settings_even_without_git_config_global(repo, tmp_path, monkeypatch):
    home = tmp_path / "profile"
    xdg = home / ".config"
    (xdg / "git").mkdir(parents=True)
    for config in (home / ".gitconfig", xdg / "git" / "config"):
        config.write_text("[fixture]\n\tsource = unwanted\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'fixture.source=unwanted'")
    git_program = snapshot._git_executable(repo)
    options = ["config", "--get", "fixture.source"]
    isolated = snapshot._environment()
    del isolated["GIT_CONFIG_GLOBAL"]
    check = subprocess.run([git_program, "-C", str(repo), *options], env=isolated, capture_output=True, timeout=15)
    assert check.returncode == 1 and not check.stdout
    install = updater._environment()
    del install["GIT_CONFIG_GLOBAL"]
    updated = updater._git(git_program, repo, install, *options, allow_failure=True)
    assert updated.returncode == 1 and not updated.stdout
    assert install["HOME"] == str(home)  # pip must still see the original user installation


def test_capture_uses_only_resolved_commit_and_preserves_utf8(repo: Path) -> None:
    original = "print('olá')\r\n"
    write(repo, "src/main.py", original)
    write(repo, "other.py", "committed elsewhere\n")
    expected_commit = commit(repo)
    write(repo, "src/main.py", "uncommitted edit\n")
    write(repo, "src/untracked.py", "untracked\n")

    result = snapshot.capture(repo / "src", "./src//")

    assert result.repo == repo.resolve()
    assert result.commit == expected_commit
    assert result.scope == "src"
    assert result.files == {"src/main.py": original}
    assert result.skipped == {}
    with pytest.raises(FrozenInstanceError):
        result.commit = "changed"


def test_scopes_are_literal_not_git_pathspecs(repo: Path) -> None:
    write(repo, "src/[ab].py", "literal\n")
    write(repo, "src/a.py", "different\n")
    write(repo, "-source.py", "leading dash\n")
    commit(repo)

    assert snapshot.capture(repo, "src/[ab].py").files == {"src/[ab].py": "literal\n"}
    assert snapshot.capture(repo, "-source.py").files == {"-source.py": "leading dash\n"}
    with pytest.raises(ValueError):
        snapshot.capture(repo, ":(glob)**")


def test_extensionless_names_are_not_source_extensions(repo: Path) -> None:
    write(repo, "src/py", "extensionless\n")
    write(repo, "src/safe.py", "source\n")
    commit(repo)

    result = snapshot.capture(repo, "src")

    assert result.files == {"src/safe.py": "source\n"}
    assert result.skipped == {"extension": 1}


def test_scoped_inventory_is_not_exhausted_by_unrelated_tree_entries(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(repo, "tiny/[ab].py", "literal\n")
    for index in range(8):
        write(repo, f"unrelated/file_{index}.py", "x")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_TREE_ENTRIES", 2)

    assert snapshot.capture(repo, "tiny").files == {"tiny/[ab].py": "literal\n"}
    assert snapshot.capture(repo, "tiny/[ab].py").files == {"tiny/[ab].py": "literal\n"}
    with pytest.raises(ValueError, match="tree"):
        snapshot.capture(repo, ".")


@pytest.mark.parametrize(
    "scope",
    ["", "/etc/passwd", "../src", "src/../safe.py", "C:/private", "C:relative", "\\\\server\\share", "src\\file.py", "file\x00.py"],
)
def test_rejects_non_relative_or_traversing_scopes(repo: Path, scope: str) -> None:
    write(repo, "safe.py", "safe\n")
    commit(repo)
    with pytest.raises(ValueError):
        snapshot.capture(repo, scope)


def test_skips_sensitive_paths_non_sources_binary_and_git_links(repo: Path) -> None:
    write(repo, "src/ok.py", "print('ok')\n")
    write(repo, "src/note.txt", "not source\n")
    write(repo, "src/zero.py", b"x\x00y")
    write(repo, "src/control.py", b"x\x01y")
    write(repo, "src/encoding.py", b"x\xffy")
    write(repo, ".hidden/config.py", "hidden\n")
    write(repo, "secrets/config.py", "synthetic secret marker\n")
    write(repo, "src/credentials.py", "synthetic credential marker\n")
    parent = commit(repo)
    link_oid = git(repo, "hash-object", "-w", "--stdin", input_bytes=b"src/ok.py").decode().strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{link_oid},link.py")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{parent},submodule")
    git(repo, "-c", "user.name=Synthetic Test", "-c", "user.email=synthetic@example.invalid", "commit", "-qm", "links")

    result = snapshot.capture(repo, ".")

    assert result.files == {"src/ok.py": "print('ok')\n"}
    assert result.skipped == {
        "hidden": 1,
        "secret": 2,
        "extension": 1,
        "binary": 2,
        "encoding": 1,
        "symlink": 1,
        "submodule": 1,
    }


def test_secret_names_with_multiple_extensions_are_not_read(repo: Path) -> None:
    write(repo, "secrets.production.py", "synthetic secret marker\n")
    write(repo, "api_key.backup.py", "synthetic credential marker\n")
    write(repo, "safe.py", "safe\n")
    commit(repo)

    result = snapshot.capture(repo, ".")

    assert result.files == {"safe.py": "safe\n"}
    assert result.skipped == {"secret": 2}


def test_limits_count_each_omitted_candidate(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(repo, "a.py", "1234")
    write(repo, "b.py", "123456")
    write(repo, "c.py", "1234")
    write(repo, "d.py", "12")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_FILE_BYTES", 5)
    monkeypatch.setattr(snapshot, "MAX_TOTAL_BYTES", 5)
    monkeypatch.setattr(snapshot, "MAX_FILES", 2)

    result = snapshot.capture(repo, ".")

    assert result.files == {"a.py": "1234"}
    assert result.skipped == {"file_size": 1, "total_size": 2}


def test_candidate_file_limit_is_enforced(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(repo, "a.py", "a")
    write(repo, "b.py", "b")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_FILES", 1)
    result = snapshot.capture(repo, ".")
    assert result.files == {"a.py": "a"}
    assert result.skipped == {"file_limit": 1}


def test_default_file_limit_bounds_a_lightweight_capture(repo: Path) -> None:
    for index in range(33):
        write(repo, f"file_{index:02}.py", "x")
    commit(repo)

    result = snapshot.capture(repo, ".")

    assert len(result.files) == 32
    assert result.skipped == {"file_limit": 1}


def test_default_byte_limits_bound_a_lightweight_capture(repo: Path) -> None:
    for index in range(3):
        write(repo, f"file_{index}.py", "x" * (48 * 1024))
    write(repo, "oversized.py", "x" * (48 * 1024 + 1))
    commit(repo)

    result = snapshot.capture(repo, ".")

    assert list(result.files) == ["file_0.py", "file_1.py"]
    assert result.skipped == {"total_size": 1, "file_size": 1}


def test_capture_pins_head_before_it_moves(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(repo, "safe.py", "first commit\n")
    first = commit(repo)
    original_run = snapshot._run
    next_commit = None

    def run_and_advance(repo_path, args, env, deadline, data=None):
        nonlocal next_commit
        result = original_run(repo_path, args, env, deadline, data)
        if args[0] == "rev-parse" and args[-2:] == ["--verify", "HEAD^{commit}"]:
            write(repo, "safe.py", "second commit\n")
            next_commit = commit(repo)
        return result

    monkeypatch.setattr(snapshot, "_run", run_and_advance)
    result = snapshot.capture(repo, ".")

    assert next_commit is not None and next_commit != first
    assert result.commit == first
    assert result.files == {"safe.py": "first commit\n"}


def test_git_replacement_refs_cannot_change_captured_commit(repo: Path) -> None:
    write(repo, "safe.py", "first commit\n")
    first = commit(repo)
    write(repo, "safe.py", "second commit\n")
    second = commit(repo)
    git(repo, "replace", first, second)
    git(repo, "update-ref", "HEAD", first)

    result = snapshot.capture(repo, ".")

    assert result.commit == first
    assert result.files == {"safe.py": "first commit\n"}


@pytest.mark.parametrize("limit", ["MAX_TREE_ENTRIES", "MAX_TREE_BYTES"])
def test_refuses_tree_enumeration_when_budget_is_exceeded(
    repo: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    write(repo, "a.py", "a")
    write(repo, "b.py", "b")
    commit(repo)
    monkeypatch.setattr(snapshot, limit, 1)
    with pytest.raises(ValueError, match="tree"):
        snapshot.capture(repo, ".")


def test_rejects_missing_head_scope_and_non_repository(repo: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        snapshot.capture(repo, ".")
    bare = tmp_path / "bare.git"
    bare.mkdir()
    git(bare, "init", "--bare", "-q")
    with pytest.raises(ValueError):
        snapshot.capture(bare, ".")
    with pytest.raises(ValueError):
        snapshot.capture(tmp_path / "missing", ".")
    write(repo, "safe.py", "safe\n")
    commit(repo)
    with pytest.raises(ValueError):
        snapshot.capture(repo, "absent")


def test_ignores_inherited_git_directory_overrides(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(repo, "safe.py", "safe\n")
    commit(repo)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "not-a-git-dir"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    assert snapshot.capture(repo, ".").files == {"safe.py": "safe\n"}


def test_zero_time_budget_refuses_capture(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(repo, "safe.py", "safe\n")
    commit(repo)
    monkeypatch.setattr(snapshot, "TIMEOUT_SECONDS", 0)
    with pytest.raises(ValueError, match="time"):
        snapshot.capture(repo, ".")


def test_tree_read_failure_refuses_a_partial_snapshot(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(repo, "safe.py", "safe\n")
    commit(repo)
    original_read = os.read

    def failed_reader(fd: int, size: int) -> bytes:
        if threading.current_thread() is not threading.main_thread():
            raise OSError("synthetic pipe failure")
        return original_read(fd, size)

    monkeypatch.setattr(snapshot.os, "read", failed_reader)
    with pytest.raises(ValueError, match="tree"):
        snapshot.capture(repo, ".")


def test_one_unusable_path_is_skipped_without_stopping_the_review(repo):
    """Git accepts names that _scope refuses. A single one must not block the other files."""
    write(repo, "normal.py", "x = 1\n")
    commit(repo)
    blob = git(repo, "rev-parse", "HEAD:normal.py").decode().strip()
    names = ["a:b.py", "c:/pasta/x.py", "/".join(["d" * 200] * 21) + "/x.py"]
    long_entry = f"100644 {blob}\t{names[2]}\0".encode()
    git(repo, "update-index", "-z", "--index-info", input_bytes=long_entry)
    staged_tree = git(repo, "write-tree").decode().strip()

    # Windows Git may silently discard colon-containing names when updating the index.
    def make_tree(entries: bytes) -> str:
        return git(repo, "mktree", "-z", input_bytes=entries).decode().strip()

    drive, folder, filename = names[1].split("/")
    folder_tree = make_tree(f"100644 blob {blob}\t{filename}\0".encode())
    drive_tree = make_tree(f"040000 tree {folder_tree}\t{folder}\0".encode())
    entries = git(repo, "ls-tree", "-z", staged_tree) + (
        f"100644 blob {blob}\t{names[0]}\0"
        f"040000 tree {drive_tree}\t{drive}\0"
    ).encode()
    tree = make_tree(entries)
    new_commit = git(repo, "-c", "user.name=Synthetic Test", "-c", "user.email=synthetic@example.invalid",
                     "commit-tree", tree, "-p", "HEAD", "-m", "synthetic fixture").decode().strip()
    git(repo, "update-ref", "HEAD", new_commit)
    for permits in (None, ScopePolicy().includes):
        index = snapshot.inventory(repo, ".", permits=permits)
        assert list(index.entries) == ["normal.py"]
        assert index.skipped["invalid_path"] == len(names)
