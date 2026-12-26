"""Exercise the local project-creation contract with disposable repositories."""

from dataclasses import FrozenInstanceError
from pathlib import Path
import subprocess
import sys

import pytest

from anaconda_harness import project
from anaconda_harness.snapshot import _environment, _git_executable


def _git(root, *args):
    env = _environment()
    env.update(
        GIT_AUTHOR_NAME="Test Author", GIT_AUTHOR_EMAIL="author@localhost",
        GIT_COMMITTER_NAME="Test Author", GIT_COMMITTER_EMAIL="author@localhost",
    )
    return subprocess.run(
        [_git_executable(root), "-C", str(root), *args], env=env, check=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=30,
    ).stdout.strip()


def test_plan_is_local_read_only_and_immutable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(project, "_git_executable", lambda *args: pytest.fail("Git was consulted"))
    monkeypatch.setattr(project, "_environment", lambda: pytest.fail("Git environment was consulted"))

    result = project.plan(Path("."), "demo_app")

    assert result.name == "demo_app"
    assert result.root == tmp_path.resolve() / "demo_app"
    assert result.files == (
        "demo_app/__init__.py", "demo_app/__main__.py", "demo_app/app.py",
        "tests/test_app.py", "README.md", ".gitignore",
    )
    assert result.target == "demo_app/app.py"
    assert result.commit is None
    with pytest.raises(FrozenInstanceError):
        result.name = "other"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", [
    "", "A", "a-b", "1app", "space name", "..", "../escape", "a/b", "a\\b",
    "a.b", "á", "a\n", "a" * 49, "for", "os", "sys", "pathlib", "con", "prn",
    "aux", "nul", "com1", "com9", "lpt1", "lpt9", "test", "tests", "pytest", "anaconda_harness",
    "__main__", "_pytest", "pluggy", "py", "pygments", "iniconfig",
])
def test_unsafe_names_are_rejected_before_writing(tmp_path, name):
    with pytest.raises(ValueError):
        project.plan(tmp_path, name)
    with pytest.raises(ValueError):
        project.create(tmp_path, name)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["a", "_app", "my_app2", "a" * 48])
def test_safe_names_are_accepted(tmp_path, name):
    assert project.plan(tmp_path, name).name == name


@pytest.mark.parametrize("name, explanation", [
    ("sample-app", "Python identifier"), ("sys", "reserved"), ("tests", "reserved"),
])
def test_create_explains_invalid_names_in_english(tmp_path, name, explanation):
    with pytest.raises(ValueError, match=explanation):
        project.plan(tmp_path, name)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("kind", ["directory", "file", "symlink"])
def test_existing_destination_is_never_overwritten(tmp_path, kind):
    destination = tmp_path / "demo"
    if kind == "directory":
        destination.mkdir()
        (destination / "keep").write_text("unchanged", encoding="utf-8")
    elif kind == "file":
        destination.write_text("unchanged", encoding="utf-8")
    else:
        try:
            destination.symlink_to(tmp_path / "missing", target_is_directory=True)
        except OSError:
            pytest.skip("This Windows account cannot create symbolic links")

    for operation in (project.plan, project.create):
        with pytest.raises(FileExistsError, match="already exists"):
            operation(tmp_path, "demo")
    if kind == "directory":
        assert (destination / "keep").read_text(encoding="utf-8") == "unchanged"
    elif kind == "file":
        assert destination.read_text(encoding="utf-8") == "unchanged"
    else:
        assert destination.is_symlink()


def test_parent_must_exist_and_be_a_directory(tmp_path):
    missing = tmp_path / "missing"
    regular_file = tmp_path / "regular"
    regular_file.write_text("keep", encoding="utf-8")
    for parent in (missing, regular_file):
        for operation in (project.plan, project.create):
            with pytest.raises((ValueError, OSError)):
                operation(parent, "demo")
    assert not missing.exists()
    assert regular_file.read_text(encoding="utf-8") == "keep"


def test_create_initial_commit_and_generated_cli_and_tests(tmp_path):
    planned = project.plan(tmp_path, "demo_app")
    result = project.create(tmp_path, "demo_app")

    assert (result.name, result.root, result.files, result.target) == (
        planned.name, planned.root, planned.files, planned.target,
    )
    assert result.commit == _git(result.root, "rev-parse", "HEAD")
    assert _git(result.root, "rev-list", "--count", "HEAD") == "1"
    assert set(_git(result.root, "ls-tree", "-r", "--name-only", "HEAD").splitlines()) == set(result.files)
    assert _git(result.root, "status", "--porcelain") == ""
    assert _git(result.root, "check-ignore", ".anaconda/ledger.db") == ".anaconda/ledger.db"
    for path in result.files:
        assert (result.root / path).read_text(encoding="utf-8") is not None

    env = _environment()
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    cli = subprocess.run(
        [sys.executable, "-m", "demo_app", "first", "second"], cwd=result.root, env=env,
        capture_output=True, text=True, timeout=30, check=True,
    )
    direct = subprocess.run(
        [sys.executable, "-c", "from demo_app.app import run; print(run(['first', 'second']))"],
        cwd=result.root, env=env, capture_output=True, text=True, timeout=30, check=True,
    )
    assert cli.stdout.strip() == "Project demo_app is ready!" and cli.stdout == direct.stdout
    readme = (result.root / "README.md").read_text(encoding="utf-8")
    assert "Run the application" in readme and "python -m demo_app" in readme
    assert "Run the tests" in readme and "python -m unittest discover -s tests" in readme
    assert "python -m pytest -q" in readme
    assert "demo_app package" in (result.root / "demo_app/__init__.py").read_text(encoding="utf-8")

    command = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
    completed = subprocess.run(command, cwd=result.root, env=env, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    pytest_run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests"], cwd=result.root, env=env,
        capture_output=True, text=True, timeout=30,
    )
    assert pytest_run.returncode == 0, pytest_run.stdout + pytest_run.stderr
    app = result.root / result.target
    app.write_text("def run(args: list[str]) -> str:\n    return 'a different message'\n", encoding="utf-8")
    completed = subprocess.run(command, cwd=result.root, env=env, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    app.write_text("def run(args: list[str]) -> str:\n    return 123\n", encoding="utf-8")
    completed = subprocess.run(command, cwd=result.root, env=env, capture_output=True, text=True, timeout=30)
    assert completed.returncode != 0


def test_create_isolated_from_parent_and_inherited_git_settings(tmp_path, monkeypatch):
    parent = tmp_path / "parent"
    parent.mkdir()
    _git(parent, "init", "-q", "--template=")
    (parent / "parent.txt").write_text("keep", encoding="utf-8")
    _git(parent, "add", "--", "parent.txt")
    _git(parent, "-c", "commit.gpgsign=false", "commit", "-qm", "parent")
    parent_commit = _git(parent, "rev-parse", "HEAD")
    parent_index = (parent / ".git" / "index").read_bytes()

    marker = tmp_path / "hook-ran"
    template_hooks = tmp_path / "template" / "hooks"
    template_hooks.mkdir(parents=True)
    (template_hooks / "pre-commit").write_text(f"#!/bin/sh\necho ran > '{marker.as_posix()}'\nexit 1\n", encoding="utf-8")
    (template_hooks / "pre-commit").chmod(0o755)
    config = tmp_path / "global-config"
    config.write_text("[commit]\n\tgpgsign = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_TEMPLATE_DIR", str(template_hooks.parent))
    monkeypatch.setenv("GIT_DIR", str(parent / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(parent))
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2025-01-01T00:00:00Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2025-01-01T00:00:00Z")

    result = project.create(parent, "child_app")

    assert result.commit == _git(result.root, "rev-parse", "HEAD")
    assert _git(parent, "rev-parse", "HEAD") == parent_commit
    assert (parent / ".git" / "index").read_bytes() == parent_index
    assert not marker.exists()
    assert not (result.root / ".git" / "hooks" / "pre-commit").exists()
    assert _git(result.root, "log", "-1", "--format=%an") != "Fixture"
    assert not _git(result.root, "log", "-1", "--format=%aI").startswith("2025-01-01")


def test_failed_git_initialization_removes_only_new_directory(tmp_path, monkeypatch):
    original = tmp_path / "existing.txt"
    original.write_text("keep", encoding="utf-8")

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ["git"])

    monkeypatch.setattr(project.subprocess, "run", fail)
    with pytest.raises((ValueError, OSError, subprocess.SubprocessError)):
        project.create(tmp_path, "demo")

    assert not (tmp_path / "demo").exists()
    assert original.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("step", ["init", "add", "commit", "rev-parse"])
@pytest.mark.parametrize("failure", [KeyboardInterrupt(), subprocess.CalledProcessError(128, ["git"])])
def test_a_project_left_halfway_can_be_created_again(tmp_path, monkeypatch, step, failure):
    real = subprocess.run

    def fail(command, **kwargs):
        done = real(command, **kwargs)
        if step in command:
            raise failure
        return done
    monkeypatch.setattr(project.subprocess, "run", fail)
    with pytest.raises((ValueError, KeyboardInterrupt)):
        project.create(tmp_path, "demo")
    assert not (tmp_path / "demo").exists()
    monkeypatch.setattr(project.subprocess, "run", real)
    assert project.create(tmp_path, "demo").commit


def test_a_full_disk_is_named_when_git_cannot_start(tmp_path, monkeypatch):
    monkeypatch.setattr(project.subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(subprocess.CalledProcessError(128, ["git"])))
    monkeypatch.setattr(project.shutil, "disk_usage", lambda path: type("Usage", (), {"free": 0}))
    with pytest.raises(OSError, match="No space left|space") as error:
        project.create(tmp_path, "demo")
    assert error.value.filename == str(tmp_path / "demo") and not (tmp_path / "demo").exists()


def test_failed_creation_preserves_files_added_by_another_actor(tmp_path, monkeypatch):
    def fail(command, **kwargs):
        (tmp_path / "demo" / "foreign.txt").write_text("do not remove", encoding="utf-8")
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(project.subprocess, "run", fail)
    with pytest.raises((ValueError, OSError, subprocess.SubprocessError)):
        project.create(tmp_path, "demo")
    assert (tmp_path / "demo" / "foreign.txt").read_text(encoding="utf-8") == "do not remove"


def test_git_directory_is_claimed_and_external_contents_are_preserved(tmp_path, monkeypatch):
    def fail(command, **kwargs):
        git_dir = tmp_path / "demo" / ".git"
        assert git_dir.is_dir() and not git_dir.is_symlink()
        (git_dir / "foreign").write_text("keep", encoding="utf-8")
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(project.subprocess, "run", fail)
    with pytest.raises(ValueError):
        project.create(tmp_path, "demo")
    assert (tmp_path / "demo" / ".git" / "foreign").read_text(encoding="utf-8") == "keep"


def test_initial_commit_excludes_files_added_by_another_actor(tmp_path, monkeypatch):
    real_run = subprocess.run

    def add_extra_after_init(command, **kwargs):
        result = real_run(command, **kwargs)
        if "init" in command:
            (tmp_path / "demo" / "foreign.txt").write_text("keep", encoding="utf-8")
        return result

    monkeypatch.setattr(project.subprocess, "run", add_extra_after_init)
    result = project.create(tmp_path, "demo")

    assert (result.root / "foreign.txt").read_text(encoding="utf-8") == "keep"
    assert set(_git(result.root, "ls-tree", "-r", "--name-only", "HEAD").splitlines()) == set(result.files)
