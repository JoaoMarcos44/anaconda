"""Sources come from the commit. The screens say when the file on disk is already different."""
import os
import subprocess

import pytest

from anaconda_harness import snapshot, terminal
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal_chat import show_sources
from anaconda_harness.worktree import uncommitted

FILES = {"a.py": "def total():\n    return 1\n", "pasta/b.py": "x = 1\n", "c.py": "y = 2\n"}


@pytest.fixture
def project(tmp_path):
    fixture_repository(tmp_path / "repo", FILES, "Três arquivos")
    return tmp_path / "repo", snapshot.repository_revision(tmp_path / "repo")[1]


def test_only_edited_and_deleted_files_are_named(project):
    repo, commit = project
    assert uncommitted(repo, commit, list(FILES)) == []
    (repo / "a.py").write_text("def total():\n    return 2\n", encoding="utf-8")
    (repo / "c.py").unlink()
    assert uncommitted(repo, commit, list(FILES)) == ["a.py", "c.py"]
    assert uncommitted(repo, commit, ["pasta/b.py", "fora.py", "../a.py"]) == [] == uncommitted(repo, commit, [])


def test_line_endings_of_the_checkout_are_not_a_change(project):
    repo, commit = project
    (repo / "a.py").write_bytes(FILES["a.py"].replace("\n", "\r\n").encode())
    assert uncommitted(repo, commit, ["a.py"]) == []


@pytest.mark.skipif(os.name == "nt", reason="links simbólicos exigem privilégio")
def test_links_and_special_files_are_never_followed(project, tmp_path):
    repo, commit = project
    outside = tmp_path / "fora"
    outside.mkdir()
    (outside / "b.py").write_text("segredo\n", encoding="utf-8")
    (repo / "pasta/b.py").unlink()
    (repo / "pasta").rmdir()
    (repo / "pasta").symlink_to(outside)
    (repo / "a.py").unlink()
    (repo / "a.py").symlink_to(outside / "b.py")
    (repo / "c.py").unlink()
    os.mkfifo(repo / "c.py")
    assert uncommitted(repo, commit, list(FILES)) == []


def test_filters_configured_in_the_repository_do_not_run(project, tmp_path):
    repo, commit = project
    mark = tmp_path / "executou"
    (repo / ".gitattributes").write_text("*.py filter=mau\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "config", "filter.mau.clean", f"touch {mark}; cat"], check=True)
    (repo / "a.py").write_text("def total():\n    return 9\n", encoding="utf-8")
    assert uncommitted(repo, commit, ["a.py"]) == ["a.py"] and not mark.exists()


def test_damaged_repository_gives_no_warning(project):
    repo, _ = project
    assert uncommitted(repo, "0" * 40, ["a.py"]) == []


def test_screens_warn_before_and_after_the_question(project, tmp_path, monkeypatch, capsys):
    repo, _ = project
    session = terminal.Session(repo=repo, data_dir=tmp_path / "perfil", use_sources=True)
    chat = Conversation()
    chat._prepare("O que faz total()?", ChatSettings(), GitScope(repo, ".", tmp_path / "perfil"))
    show_sources(session, chat.context)
    session.execute("/orcamento prever O que faz total()?")
    assert "without a commit" not in capsys.readouterr().out
    (repo / "a.py").write_text("def total():\n    return 2\n", encoding="utf-8")
    show_sources(session, chat.context)
    session.execute("/orcamento prever O que faz total()?")
    shown = " ".join(capsys.readouterr().out.split())
    assert shown.count("Changes without a commit in 1 file are not sent: a.py. Commit them to include them.") == 2
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    show_sources(session, chat.context)
    assert "As alterações sem commit em 1 arquivo não são enviadas: a.py." in " ".join(capsys.readouterr().out.split())


def test_the_listing_of_the_question_serves_the_comparison(project, monkeypatch):
    from anaconda_harness import git_cache
    repo, commit = project
    (repo / "a.py").write_text("def total():\n    return 2\n", encoding="utf-8")
    with git_cache.during(git_cache.GitCache()):
        snapshot.inventory(repo, ".")
        monkeypatch.setattr(snapshot, "_run", lambda *_: pytest.fail("Git started again"))
        assert uncommitted(repo, commit, list(FILES)) == ["a.py"] and uncommitted(repo, commit, ["pasta/b.py", "fora.py", "pasta"]) == []
