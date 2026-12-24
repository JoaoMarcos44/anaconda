"""Git fixtures with a committed filename that cannot be checked out on Windows."""
import subprocess
from pathlib import Path

from anaconda_harness import snapshot
from anaconda_harness.experiment_data import fixture_repository


def fixture_with_git_path(repo: Path, files: dict[str, str], message: str, path: str, source: str) -> None:
    """Add one file at the root or in a new subtree, without writing its name to disk."""
    original = fixture_repository(repo, files, message)
    env = snapshot._environment()
    executable = snapshot._git_executable(repo)

    def git(*args, data=b""):
        return subprocess.run([executable, "-C", str(repo), *args], env=env, input=data, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30).stdout.strip()

    *folders, name = path.split("/")
    blob = git("hash-object", "-w", "--stdin", data=source.encode())
    entry = b"100644 blob " + blob + b"\t" + name.encode() + b"\0"
    for folder in reversed(folders):
        entry = b"040000 tree " + git("mktree", "-z", data=entry) + b"\t" + folder.encode() + b"\0"
    tree = git("mktree", "-z", data=git("ls-tree", "-z", original) + entry)
    revision = git("-c", "user.name=Synthetic Test", "-c", "user.email=test@example.invalid",
                   "-c", "commit.gpgsign=false", "commit-tree", tree.decode(), "-p", original,
                   "-m", "fixture with untrusted path").decode()
    git("update-ref", "HEAD", revision, original)
