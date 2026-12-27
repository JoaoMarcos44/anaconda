"""A repository that cannot be read says which kind it is, and what to do."""
import shutil
import subprocess

import pytest

from anaconda_harness import cli, display, snapshot
from anaconda_harness.experiment_data import fixture_repository


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "protocol.file.allow=always", "-c", "user.name=F", "-c", "user.email=f@example.invalid", "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origem"
    fixture_repository(repo, {"a.py": "def a():\n    return 1\n"}, "base")
    git(repo, "config", "uploadpack.allowFilter", "true")
    return repo


def test_a_partial_clone_names_the_command_that_completes_it(tmp_path, origin, monkeypatch, capsys):
    git(tmp_path, "clone", "-q", "--filter=blob:none", "--no-checkout", origin.as_uri(), "parcial")
    repo = tmp_path / "parcial"
    monkeypatch.chdir(repo)
    options = ["--ledger-dir", str(tmp_path / "perfil")]
    assert cli.main(["analisar", *options]) == 1 and "git fetch --refetch --no-filter" in capsys.readouterr().err
    git(repo, "fetch", "-q", "--refetch", "--no-filter")
    assert cli.main(["analisar", *options]) == 0 and "a.py:1" in capsys.readouterr().out


def test_a_bare_repository_asks_for_a_clone(tmp_path, origin, monkeypatch, capsys):
    git(tmp_path, "clone", "-q", "--bare", str(origin), "nu.git")
    monkeypatch.chdir(tmp_path / "nu.git")
    assert cli.main(["analisar", "--ledger-dir", str(tmp_path / "perfil")]) == 1 and "repositório bare" in capsys.readouterr().err


def test_the_other_kinds_keep_their_message(tmp_path, origin, monkeypatch, capsys):
    assert snapshot.incomplete_kind(origin, "repo") is None and display.repository_hint(origin, console=True) is None
    empty = tmp_path / "vazia"
    empty.mkdir()
    for folder, words in ((empty, "não é um repositório Git"), (None, "ainda não tem commits")):
        if folder is None:
            git(empty, "init", "-q")
        monkeypatch.chdir(empty)
        assert cli.main(["analisar", "--ledger-dir", str(tmp_path / "perfil")]) == 1 and words in capsys.readouterr().err
    (origin / ".git" / "config").unlink()
    assert snapshot.incomplete_kind(origin, "repo") is None
    monkeypatch.chdir(tmp_path)  # Windows keeps the process's working directory open.
    shutil.rmtree(empty)
    assert snapshot.incomplete_kind(empty, "none") is None and snapshot.incomplete_kind(empty, None) is None
