"""Compare synthetic fixtures with an independent Git-created repository."""
import os
from pathlib import Path
import subprocess
from unicodedata import normalize

import pytest

from anaconda_harness import experiment_data, snapshot


GIT_TIMEOUT = 10
FIXED_DATE = "2025-01-01T00:00:00Z"
MESSAGE = "Fixture sintética [skip ci]"


def git(executable, repo, env, *args):
    return subprocess.run(
        [executable, "-C", str(repo), *args], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=GIT_TIMEOUT,
    ).stdout


def reference_repository(repo, files, message, executable, env):
    repo.mkdir()
    git(executable, repo, env, "init", "-q", "--template=", "--object-format=sha1")
    for name, source in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.encode("utf-8"))
    git(executable, repo, env, "-c", "core.autocrlf=false", "add", "--", ".")
    git(executable, repo, env, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", message)
    return git(executable, repo, env, "rev-parse", "HEAD").strip().decode("ascii")


def fixture_with_short_timeout(repo, files, monkeypatch):
    def bounded(function):
        def call(*args, **kwargs):
            requested = kwargs.get("timeout")
            kwargs["timeout"] = min(requested, GIT_TIMEOUT) if requested is not None else GIT_TIMEOUT
            return function(*args, **kwargs)
        return call

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", bounded(subprocess.run))
        patch.setattr(subprocess, "check_output", bounded(subprocess.check_output))
        return experiment_data.fixture_repository(repo, files, MESSAGE)


def working_files(repo):
    result = {}
    for directory, folders, names in os.walk(repo):
        folders[:] = [folder for folder in folders if folder != ".git"]
        for name in names:
            path = Path(directory) / name
            result[normalize("NFC", path.relative_to(repo).as_posix())] = path.read_bytes()
    return result


def index_names(index):
    result = set()
    for entry in index.split(b"\0"):
        if not entry:
            continue
        metadata, separator, name = entry.partition(b"\t")
        assert separator
        mode, object_id, stage = metadata.split()
        assert mode == b"100644" and len(object_id) == 40 and stage == b"0"
        result.add(normalize("NFC", name.decode("utf-8")))
    return result


@pytest.mark.parametrize(("files", "tracked", "blobs"), [
    pytest.param(
        {"README.md": "fixture\n", "src/app.py": "value = 1\n"},
        {"README.md", "src/app.py"}, {}, id="regular",
    ),
    pytest.param(
        {"módulo preço/ação final.py": "nome = 'café'\n", "dados/Café com leite.txt": "Olá\n"},
        {"módulo preço/ação final.py", "dados/Café com leite.txt"}, {}, id="unicode-spaces",
    ),
    pytest.param(
        {"--leading.py": "value = 1\n", "literal/[a-z].txt": "brackets\n",
         "literal/UpperCase.PY": "UPPER = 1\n", "literal/!bang#file.txt": "literal\n"},
        {"--leading.py", "literal/[a-z].txt", "literal/UpperCase.PY", "literal/!bang#file.txt"},
        {}, id="literal-and-uppercase",
    ),
    pytest.param(
        {"data.txt": "\ufeffalpha\r\nbeta\r\n", "docs/empty": "", "docs/payload.dat": "x\0y"},
        {"data.txt", "docs/empty", "docs/payload.dat"},
        {"data.txt": b"\xef\xbb\xbfalpha\r\nbeta\r\n", "docs/empty": b"", "docs/payload.dat": b"x\0y"},
        id="plain-bom-crlf-empty-and-binary",
    ),
    pytest.param(
        {".gitattributes": "*.bin -text -ident -filter -working-tree-encoding\n",
         "payload.bin": "\ufeffalpha\r\nbeta\r\n", "docs/unix.txt": "one\ntwo\n"},
        {".gitattributes", "payload.bin", "docs/unix.txt"},
        {"payload.bin": b"\xef\xbb\xbfalpha\r\nbeta\r\n"}, id="crlf-bom",
    ),
    pytest.param(
        {".gitignore": "*.tmp\n!keep.tmp\ncache/\n", "discard.tmp": "ignored\n",
         "keep.tmp": "tracked\n", "cache/hidden.py": "ignored\n", "src/app.py": "tracked\n"},
        {".gitignore", "keep.tmp", "src/app.py"}, {}, id="root-ignore",
    ),
    pytest.param(
        {"pkg/.gitignore": "*.tmp\n!keep.tmp\ncache/\n", "pkg/discard.tmp": "ignored\n",
         "pkg/keep.tmp": "tracked\n", "pkg/cache/hidden.py": "ignored\n",
         "elsewhere/discard.tmp": "tracked\n"},
        {"pkg/.gitignore", "pkg/keep.tmp", "elsewhere/discard.tmp"}, {}, id="nested-ignore",
    ),
    pytest.param(
        {".gitattributes": "*.txt text eol=lf\n",
         "pkg/.gitattributes": "*.txt -text !eol\n*.md text eol=lf\n",
         "top.txt": "one\r\ntwo\r\n", "pkg/raw.txt": "one\r\ntwo\r\n",
         "pkg/normalized.md": "one\r\ntwo\r\n"},
        {".gitattributes", "pkg/.gitattributes", "top.txt", "pkg/raw.txt", "pkg/normalized.md"},
        {"top.txt": b"one\ntwo\n", "pkg/raw.txt": b"one\r\ntwo\r\n",
         "pkg/normalized.md": b"one\ntwo\n"}, id="nested-attributes",
    ),
])
def test_fixture_matches_independent_git_repository(tmp_path, monkeypatch, files, tracked, blobs):
    monkeypatch.chdir(tmp_path)
    for variable in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(variable, str(tmp_path))
    env = snapshot._environment()
    env.update(GIT_AUTHOR_DATE=FIXED_DATE, GIT_COMMITTER_DATE=FIXED_DATE)
    executable = snapshot._git_executable()
    reference, actual = tmp_path / "reference", tmp_path / "actual"

    expected_commit = reference_repository(reference, files, MESSAGE, executable, env)
    actual_commit = fixture_with_short_timeout(actual, files, monkeypatch)

    assert len(expected_commit) == 40 and all(char in "0123456789abcdef" for char in expected_commit)
    assert actual_commit == expected_commit
    assert git(executable, actual, env, "rev-parse", "HEAD").strip().decode("ascii") == expected_commit
    assert git(executable, actual, env, "ls-tree", "-r", "-z", "HEAD") == git(
        executable, reference, env, "ls-tree", "-r", "-z", "HEAD")
    actual_index = git(executable, actual, env, "ls-files", "--stage", "-z")
    reference_index = git(executable, reference, env, "ls-files", "--stage", "-z")
    assert actual_index == reference_index
    assert index_names(actual_index) == {normalize("NFC", name) for name in tracked}
    for repo in (reference, actual):
        assert git(executable, repo, env, "status", "--porcelain=v1", "-z", "--untracked-files=all") == b""
        for name, contents in blobs.items():
            assert git(executable, repo, env, "show", f"HEAD:{name}") == contents
    expected_working = {normalize("NFC", name): source.encode("utf-8") for name, source in files.items()}
    assert working_files(reference) == working_files(actual) == expected_working


@pytest.mark.skipif(os.name != "nt", reason="Windows reserved device name")
def test_reserved_name_never_results_in_a_partial_commit(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    with pytest.raises((ValueError, OSError)):
        fixture_with_short_timeout(root, {"app.py": "x = 1\n", "docs/nul.dat": "x\0y"}, monkeypatch)
    if (root / ".git").exists():
        result = subprocess.run([snapshot._git_executable(), "-C", str(root), "rev-parse", "--verify", "HEAD"],
                                env=snapshot._environment(), capture_output=True, timeout=GIT_TIMEOUT)
        assert result.returncode != 0 and not result.stdout


@pytest.mark.parametrize("files", [
    {"src/Price.py": "a = 1\n", "SRC/fee.py": "b = 2\n"},
    {"docs/Readme.md": "old\n", "docs/README.md": "new\n"},
    {"dáta/été.txt": "old\n", "da\u0301ta/e\u0301te\u0301.txt": "new\n"},
])
def test_filesystem_spelling_matches_git_discovery(tmp_path, monkeypatch, files):
    # Case folding and Unicode normalization depend on the actual volume.
    env = snapshot._environment()
    env.update(GIT_AUTHOR_DATE=FIXED_DATE, GIT_COMMITTER_DATE=FIXED_DATE)
    executable = snapshot._git_executable()
    reference, actual = tmp_path / "reference", tmp_path / "actual"
    expected = reference_repository(reference, files, MESSAGE, executable, env)
    observed = fixture_with_short_timeout(actual, files, monkeypatch)
    assert git(executable, actual, env, "ls-files", "--stage", "-z") == git(
        executable, reference, env, "ls-files", "--stage", "-z")
    assert observed == expected
    assert git(executable, actual, env, "status", "--porcelain=v1", "-z", "--untracked-files=all") == b""
