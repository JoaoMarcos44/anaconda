"""Plan and create a small, independent local Python project."""

from contextlib import suppress
from dataclasses import dataclass, replace
import errno
import keyword
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .snapshot import _environment, _git_executable


_NAME = re.compile(r"[a-z_][a-z0-9_]{0,47}\Z", re.ASCII)
_OF_GIT = {"HEAD", "config", "description", "index", "COMMIT_EDITMSG", "branches", "hooks", "info", "logs", "objects", "refs"}
_ROOM = 256 * 1024  # a new repository needs less than this
_RESERVED = {
    "test", "tests", "anaconda_harness", "__pycache__", "__main__",
    # The generated package is on sys.path when running python -m pytest.
    "pytest", "_pytest", "pluggy", "py", "pygments", "iniconfig",
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


@dataclass(frozen=True)
class ProjectPlan:
    name: str
    root: Path
    files: tuple[str, ...]
    target: str
    commit: str | None = None


def plan(parent: Path, name: str) -> ProjectPlan:
    """Validate a proposed destination without creating files or invoking Git."""
    if not isinstance(name, str) or not _NAME.fullmatch(name) or keyword.iskeyword(name):
        raise ValueError("Use a Python identifier of up to 48 characters with lowercase ASCII letters, digits and _.")
    if name in sys.stdlib_module_names or name in _RESERVED:
        raise ValueError(f"The name '{name}' is reserved. Choose a different project name.")
    try:
        base = Path(parent).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("Choose an existing parent directory for the project.") from None
    if not base.is_dir():
        raise ValueError("Choose an existing parent directory for the project.")
    root = base / name
    if os.path.lexists(root):
        raise FileExistsError(f"The project destination already exists: {root}")
    return ProjectPlan(
        name=name,
        root=root,
        files=(f"{name}/__init__.py", f"{name}/__main__.py", f"{name}/app.py",
               "tests/test_app.py", "README.md", ".gitignore"),
        target=f"{name}/app.py",
    )


def initial_source(name: str) -> str:
    return f'def run(args: list[str]) -> str:\n    return "Project {name} is ready!"\n'


def _is(path: Path, identity: os.stat_result | None) -> bool:
    """Whether the path is still the folder that was created here."""
    try:
        return identity is not None and os.path.samestat(path.lstat(), identity)
    except OSError:
        return False


def _writable_first(function, path, _error) -> None:
    """Git marks its objects as read-only, and Windows does not remove such a file."""
    with suppress(OSError):
        os.chmod(path, 0o700)
        function(path)


def create(parent: Path, name: str) -> ProjectPlan:
    """Create a fresh project and commit only its template in a new Git repository."""
    planned = plan(parent, name)
    executable = _git_executable(planned.root)
    env = _environment()
    env.update(
        GIT_AUTHOR_NAME="Anaconda CLI", GIT_AUTHOR_EMAIL="anaconda@localhost",
        GIT_COMMITTER_NAME="Anaconda CLI", GIT_COMMITTER_EMAIL="anaconda@localhost",
    )

    def git(*args: str) -> str:
        try:
            result = subprocess.run(
                [executable, "--no-pager", "-C", str(planned.root), *args],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=30, check=True,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("Git timed out after 30 seconds.") from None
        except (OSError, subprocess.SubprocessError):
            if shutil.disk_usage(planned.root).free < _ROOM:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(planned.root)) from None
            raise ValueError("Git could not initialize the project.") from None
        return result.stdout.decode("utf-8").strip()

    sources = (
        f'"""The {name} package."""\n',
        "import sys\n\nfrom .app import run\n\n\nif __name__ == \"__main__\":\n    print(run(sys.argv[1:]))\n",
        initial_source(name),
        f"import unittest\n\nfrom {name}.app import run\n\n\n"
        "class RunTest(unittest.TestCase):\n"
        "    def test_run_returns_string(self):\n"
        "        self.assertIsInstance(run([]), str)\n",
        f"# {name}\n\n## Run the application\n\n```sh\npython -m {name}\n```\n\n"
        "## Run the tests\n\n```sh\npython -m unittest discover -s tests\n```\n\n"
        "To include pytest tests, run `python -m pytest -q` with pytest installed.\n",
        "__pycache__/\n*.py[cod]\n.venv/\n.pytest_cache/\n.anaconda/\n",
    )

    planned.root.mkdir(mode=0o700)
    root_identity = planned.root.stat()
    git_dir = planned.root / ".git"
    git_identity = None
    try:
        # Claim this path before running Git so it cannot initialize an already
        # existing .git file or link injected into the new worktree.
        git_dir.mkdir(mode=0o700)
        git_identity = git_dir.stat()
        git("init", "-q", "--template=")
        (planned.root / name).mkdir()
        (planned.root / "tests").mkdir()
        for relative, source in zip(planned.files, sources, strict=True):
            with (planned.root / relative).open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(source)
        git("--literal-pathspecs", "-c", "core.autocrlf=false", "add", "--", *planned.files)
        git("-c", "commit.gpgsign=false", "commit", "-qm", "Initial project")
        return replace(planned, commit=git("rev-parse", "HEAD"))
    except BaseException:
        # A project left halfway would refuse the next attempt with the same name.
        if _is(planned.root, root_identity):
            if _is(git_dir, git_identity) and all(entry.name.removesuffix(".lock") in _OF_GIT for entry in git_dir.iterdir()):
                shutil.rmtree(git_dir, onexc=_writable_first)
            for relative, source in zip(planned.files, sources, strict=True):
                with suppress(OSError):
                    if source.encode("utf-8").startswith((planned.root / relative).read_bytes()):  # anything else is of another program
                        (planned.root / relative).unlink()
            for folder in (planned.root / name, planned.root / "tests", planned.root):
                with suppress(OSError):
                    folder.rmdir()
        raise
