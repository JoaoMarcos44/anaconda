"""One console session starts Git once for what does not change, and notices at once what does."""
import os
import subprocess
import time
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace

import pytest

from anaconda_harness import git_cache, policy, snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session

FILES = {"loja/caixa.py": "def total(itens):\n    return sum(itens)\n", "loja/uso.py": "from loja.caixa import total\n\n\ndef usar():\n    return total([1])\n", "README.md": "# Loja\n"}


def git(repo, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@a", *args], env=env, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def settle(repo, seconds=60):
    """The dates of a repository that nobody touched for a while."""
    past = time.time() - seconds
    git = repo / ".git"
    # Objects are immutable and may be read-only on Windows. Only metadata
    # and references decide which commit the cache can reuse.
    for path in (*git.glob("*"), *(git / "refs").rglob("*")):
        if path.is_file():
            os.utime(path, (past, past))


@pytest.fixture
def repo(tmp_path):
    fixture_repository(tmp_path / "repo", FILES, "Projeto")
    settle(tmp_path / "repo")
    return tmp_path / "repo"


@pytest.fixture
def started(monkeypatch):
    calls, real = [], subprocess.Popen.__init__

    def spy(self, args, *rest, **options):
        calls.append([str(arg) for arg in args])
        return real(self, args, *rest, **options)
    monkeypatch.setattr(subprocess.Popen, "__init__", spy)
    return calls


def read(repo, scope="."):
    index = snapshot.inventory(repo, scope, permits=lambda path: True)
    return index, snapshot.read_inventory(index, list(index.entries)).files


def test_the_second_reading_starts_nothing(repo, started):
    plain = read(repo)
    alone = len(started)
    with git_cache.during(git_cache.GitCache()):
        first = read(repo)
        used = len(started)
        assert read(repo) == first == plain and len(started) == used
    assert alone >= 4 and used - alone <= alone
    read(repo)
    assert len(started) == used + alone  # outside a command, Git answers as before


def test_the_contents_leave_with_the_command_and_the_names_stay(repo, started):
    cache = git_cache.GitCache()
    with git_cache.during(cache):
        read(repo)
        assert cache.texts and cache.text_bytes == sum(map(len, cache.texts.values()))
    assert not cache.texts and not cache.text_bytes and cache.trees and cache.sizes
    with pytest.raises(RuntimeError), git_cache.during(cache):
        read(repo)
        raise RuntimeError
    assert not cache.texts and git_cache.current() is None
    started.clear()
    with git_cache.during(cache):
        read(repo)
    assert [call for call in started if "cat-file" in call and "--batch" in call] and len(started) == 1


@pytest.mark.parametrize("change", ["commit", "branch", "reset", "packed", "detach"])
def test_a_new_commit_is_seen_at_once(repo, change):
    cache = git_cache.GitCache()
    if change in {"reset", "packed"}:
        (repo / "loja/caixa.py").write_text("def total(itens):\n    return 0\n", encoding="utf-8", newline="\n")
        git(repo, "commit", "-qam", "antes")
        settle(repo)
    with git_cache.during(cache):
        before = read(repo)
    old = before[0].commit
    if change == "commit":
        (repo / "loja/caixa.py").write_text("def total(itens):\n    return 1\n", encoding="utf-8", newline="\n")
        git(repo, "commit", "-qam", "novo")
    elif change == "branch":
        git(repo, "checkout", "-qb", "outra")
        (repo / "novo.py").write_text("A = 1\n", encoding="utf-8", newline="\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "novo")
    elif change == "reset":
        git(repo, "reset", "-q", "--hard", "HEAD~1")
    elif change == "packed":
        git(repo, "pack-refs", "--all")
        git(repo, "update-ref", "HEAD", "HEAD~1")
    else:
        git(repo, "commit", "-q", "--allow-empty", "-m", "vazio")
        git(repo, "checkout", "-q", "--detach", "HEAD")
    with git_cache.during(cache):
        after = read(repo)
    assert after[0].commit == git(repo, "rev-parse", "HEAD") != old
    assert after == read(repo)


def test_two_commits_in_the_same_instant_are_told_apart(repo):
    """The date of the reference may not move, so a recent one is never trusted."""
    cache = git_cache.GitCache()
    for number in range(4):
        (repo / "loja/caixa.py").write_text(f"def total(itens):\n    return {number}\n", encoding="utf-8", newline="\n")
        git(repo, "commit", "-qam", str(number))
        with git_cache.during(cache):
            assert f"return {number}" in read(repo)[1]["loja/caixa.py"]


@pytest.mark.parametrize("change", ["include", "commondir", "reftable", "gitfile", "absent", "recent"])
def test_what_only_git_can_tell_is_not_remembered(repo, tmp_path, change):
    assert git_cache.head_state(repo) is not None and git_cache.head_state(repo / "loja") is not None
    folder = repo / ".git"
    if change == "include":
        with (folder / "config").open("a", encoding="utf-8") as stream:
            stream.write("[include]\n\tpath = outro\n")
        settle(repo)
    elif change == "commondir":
        (folder / "commondir").write_text("..", encoding="utf-8")
    elif change == "reftable":
        (folder / "reftable").mkdir()
    elif change == "gitfile":
        folder.rename(tmp_path / "fora")
        folder.write_text(f"gitdir: {tmp_path / 'fora'}\n", encoding="utf-8")
    elif change == "absent":
        folder.rename(tmp_path / "fora")
    else:
        os.utime(folder / "HEAD")
    assert git_cache.head_state(repo) is None


def test_a_subfolder_and_a_repository_inside_another(repo, started):
    cache = git_cache.GitCache()
    with git_cache.during(cache):
        assert snapshot.repository_root(repo / "loja") == repo.resolve()
        started.clear()
        assert snapshot.repository_root(repo / "loja") == repo.resolve() and not started
        fixture_repository(repo / "loja" / "dentro", {"x.py": "X = 1\n"}, "Outro")
        assert snapshot.repository_root(repo / "loja" / "dentro") == (repo / "loja" / "dentro").resolve()
        git(repo / "loja", "init", "-q")
        assert snapshot.repository_root(repo / "loja") == (repo / "loja").resolve()


def test_the_limits_of_the_cache():
    cache = git_cache.GitCache()
    for number in range(20):
        cache.keep_tree(("r", str(number), ".", False), [b"x" * 100])
    assert len(cache.trees) == git_cache._MOST_TREES and cache.tree_bytes == 100 * git_cache._MOST_TREES
    cache.keep_tree(("r", "big", ".", False), [b"x" * (git_cache._MOST_TREE_BYTES + 1)])
    assert ("r", "big", ".", False) not in cache.trees
    cache.keep_text(b"a", b"x" * (git_cache._LONGEST_TEXT + 1))
    assert not cache.texts
    for number in range(80):
        cache.keep_text(str(number).encode(), bytes(git_cache._LONGEST_TEXT))
    assert cache.text_bytes <= git_cache._MOST_TEXT_BYTES and len(cache.texts) == 64


def test_the_console_asks_git_less_and_answers_the_same(repo, tmp_path, started, capsys):
    lines = ["/buscar total", "/ler loja/caixa.py", "/buscar defs:total", "/arquitetura loja/caixa.py", "/indexar", "/escopo loja", "/escopo ."]
    session = Session(repo=repo, data_dir=tmp_path / "p")
    counts, shown = [], []
    for _ in range(2):
        started.clear()
        for line in lines:
            session.execute(line)
        counts.append(len(started))
        shown.append(capsys.readouterr().out)
    plain = Session(repo=repo, data_dir=tmp_path / "q")
    for line in lines:
        plain._execute(line)
    assert shown[0] == shown[1] == capsys.readouterr().out
    assert counts[1] <= 8


def test_standalone_trace_reads_the_tree_once_and_sees_the_next_commit(repo, tmp_path, started):
    source = GitScope(repo, ".", tmp_path / "profile")
    question = "Erro em usar (loja/uso.py:4:5)"
    prompts = []

    def count(text):
        assert git_cache.current() is None
        prompts.append(text)
        return 0

    def preview():
        started.clear()
        view = Conversation().preview(question, ChatSettings(), source, count_tokens=count)
        assert sum("ls-tree" in call for call in started) == 1
        assert git_cache.current() is None
        return view.commit

    first = preview()
    path = repo / "loja/uso.py"
    path.write_text(FILES["loja/uso.py"].replace("[1]", "[235]"), encoding="utf-8")
    git(repo, "commit", "-qam", "novo")
    path.write_text("raise RuntimeError('uncommitted')\n", encoding="utf-8")
    assert preview() != first
    assert "total([1])" in prompts[0] and "total([235])" in prompts[1]
    assert "uncommitted" not in prompts[1]


def test_a_question_forgets_the_contents_before_the_confirmation(repo, tmp_path):
    seen = []

    def confirm(context):
        seen.append((bool(context.paths), dict(git_cache.current().texts)))
        return False
    with git_cache.during(git_cache.GitCache()), pytest.raises(ValueError, match="Cancelado"):
        Conversation().ask("o que faz loja/caixa.py?", ChatSettings(), GitScope(repo, ".", Path(tmp_path / "p")), confirm=confirm)
    assert seen == [(True, {})]


def test_a_copied_context_cannot_reactivate_a_previous_command():
    cache = git_cache.GitCache()
    with git_cache.during(cache):
        saved = copy_context()
        assert saved.run(git_cache.current) is cache
        with git_cache.during(git_cache.GitCache()) as inner:
            nested = copy_context()
            assert nested.run(git_cache.current) is inner
        assert nested.run(git_cache.current) is None and git_cache.current() is cache
    with git_cache.during(cache):
        cache.keep_text(b"new", b"next turn")
        assert saved.run(git_cache.current) is None
        saved.run(git_cache.forget_texts)
        assert cache.texts == {b"new": b"next turn"}


@pytest.mark.parametrize("windows", [False, True])
def test_a_history_that_enters_git_is_refused_at_once(repo, started, monkeypatch, windows):
    if windows:
        monkeypatch.setattr(policy, "os", SimpleNamespace(name="nt", path=os.path, read=os.read))
    data = repo / ".anaconda"
    policy.set_policy(data, repo, ["loja"], [], True)
    settle(repo)
    cache = git_cache.GitCache()
    with git_cache.during(cache):
        first = policy.policy_for(data, repo)
        assert first.allow == ("loja",)
        started.clear()
        assert policy.policy_for(data, repo) == first and not started
        git(repo, "add", "-f", ".anaconda")
        with pytest.raises(ValueError, match="tracked ledger"):
            policy.policy_for(data, repo)
        git(repo, "commit", "-qm", "banco")
        settle(repo)
        with pytest.raises(ValueError, match="tracked ledger"):
            policy.policy_for(data, repo)
        git(repo, "rm", "-q", "-r", "--cached", ".anaconda")
        with pytest.raises(ValueError, match="tracked ledger"):
            policy.policy_for(data, repo)  # still in the commit
        git(repo, "commit", "-qm", "sem banco")
        assert policy.policy_for(data, repo) == first


@pytest.mark.parametrize("packed", [False, True])
def test_a_branch_that_is_another_name_for_one_is_never_old(repo, packed):
    """`main` as an alias of `master`: a commit only writes the file of `master`."""
    branch = git(repo, "symbolic-ref", "--short", "HEAD")
    git(repo, "symbolic-ref", "refs/heads/apelido", f"refs/heads/{branch}")
    git(repo, "symbolic-ref", "HEAD", "refs/heads/apelido")
    if packed:
        git(repo, "pack-refs", "--all")
    settle(repo)
    cache = git_cache.GitCache()
    with git_cache.during(cache):
        assert "sum(itens)" in read(repo)[1]["loja/caixa.py"]
    (repo / "loja/caixa.py").write_text("def total(itens):\n    return 77\n", encoding="utf-8", newline="\n")
    git(repo, "commit", "-qam", "novo")
    with git_cache.during(cache):
        assert read(repo)[0].commit == git(repo, "rev-parse", "HEAD") and "return 77" in read(repo)[1]["loja/caixa.py"]
