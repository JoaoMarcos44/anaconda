"""A sibling checkout may still be registering when Git enumerates worktrees."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from anaconda_harness import sandbox_git as git
from tests.test_sandbox_git import repository, _worktrees


RACE = "fatal: failed to read .git/worktrees/wt1/commondir: No such file or directory"
OTHER = "fatal: not a valid object name: missing"


@pytest.fixture
def registration(tmp_path, monkeypatch):
    calls, pauses = [], []
    states = []
    def command(repo, args, stdin=None):
        calls.append(list(args))
        if args[:2] != ["worktree", "add"]:
            return git.Outcome(0, "", 0, False)
        assert repo == tmp_path and stdin is None
        assert args[:4] == ["worktree", "add", "--no-checkout", "--detach"]
        return states.pop(0)(Path(args[4]))

    def outcome(output=RACE, code=128, timed_out=False):
        return lambda _: git.Outcome(code, output, 0, timed_out)

    def check():
        with git.with_worktree(tmp_path, "a" * 40) as path:
            assert path.parent.is_dir()
            return str(path)

    monkeypatch.setattr(git, "_git_executable", lambda repo: "git")
    monkeypatch.setattr(git, "_git", command)
    monkeypatch.setattr(git, "_materialize_commit", lambda *args: None)
    monkeypatch.setattr(git, "time", SimpleNamespace(sleep=pauses.append))
    return SimpleNamespace(calls=calls, pauses=pauses, states=states, outcome=outcome, check=check)


def adds(sample):
    return [args for args in sample.calls if args[:2] == ["worktree", "add"]]


@pytest.mark.parametrize("diagnostic", [
    RACE, RACE.split(": No such")[0] + ": Success",
    r"fatal: failed to read C:\repo with spaces\.git\worktrees\wt 2\commondir: No such file or directory",
    "fatal: erro ao ler /repo/raiz/worktrees/peer/commondir: arquivo ausente",
], ids=["missing", "empty", "windows", "translated"])
@pytest.mark.parametrize("count", [1, 3])
def test_partial_sibling_metadata_is_retried_without_changing_target(registration, count, diagnostic):
    sample = registration
    sample.states.extend([sample.outcome(diagnostic)] * count + [sample.outcome("", 0)])
    path = sample.check()
    requests = adds(sample)
    assert len(requests) == count + 1 and all(a == requests[0] for a in requests)
    assert requests[0][-2:] == [path, "a" * 40]
    assert len(sample.pauses) == count and 0 < sum(sample.pauses) <= 0.15
    assert sample.calls[-2:] == [["worktree", "remove", "--force", path], ["worktree", "prune"]]
    assert not Path(path).parent.exists()


@pytest.mark.parametrize("diagnostic,code,timeout", [
    (OTHER, 128, False), (RACE, 1, False), (RACE, 128, True), ("", -1, True),
    ("fatal: cannot access .git/commondir: missing", 128, False),
    ("fatal: cannot read .git/worktrees/wt/logs/commondir: missing", 128, False),
    ("fatal: failed to read .git/worktrees/wt/commondir.lock: missing", 128, False),
], ids=["bad-commit", "other-status", "expired-race", "expired", "root", "nested", "suffix"])
def test_unrelated_errors_are_not_retried(registration, diagnostic, code, timeout):
    sample = registration
    sample.states.append(sample.outcome(diagnostic, code, timeout))
    with pytest.raises(ValueError):
        sample.check()
    assert len(adds(sample)) == 1 and not sample.pauses
    assert sample.calls[-1] == ["worktree", "prune"]


def test_never_overwrite_a_destination_created_during_failure(registration):
    sample = registration

    def partial(path):
        path.mkdir()
        (path / "owned").write_text("do not retry", encoding="utf-8")
        return git.Outcome(128, RACE, 0, False)

    sample.states.append(partial)
    with pytest.raises(ValueError, match="commondir"):
        sample.check()
    assert len(adds(sample)) == 1 and not sample.pauses


def test_exhaustion_preserves_the_last_error_and_removes_the_workspace(registration):
    sample = registration
    sample.states.extend(sample.outcome(RACE + f" attempt {i}") for i in range(1, 5))
    with pytest.raises(ValueError, match="attempt 4"):
        sample.check()
    assert len(adds(sample)) == 4 and len(sample.pauses) == 3
    assert not Path(adds(sample)[-1][-2]).parent.exists()
    assert sample.calls[-1] == ["worktree", "prune"]


def test_second_permanent_error_stops_retries(registration):
    sample = registration
    sample.states.extend([sample.outcome(), sample.outcome(OTHER)])
    with pytest.raises(ValueError, match="not a valid object name"):
        sample.check()
    assert len(adds(sample)) == 2 and len(sample.pauses) == 1


def test_deadline_interrupts_backoff_but_allows_cleanup(registration):
    sample = registration
    sample.states.append(sample.outcome())

    def expired():
        raise git.DeadlineReached

    with git.git_time_budget(expired), pytest.raises(git.DeadlineReached):
        sample.check()
    assert len(adds(sample)) == 1 and not sample.pauses
    assert sample.calls[-1] == ["worktree", "prune"]


def test_backoff_never_exceeds_shared_budget(registration):
    sample = registration
    sample.states.extend([sample.outcome(), sample.outcome("", 0)])
    with git.git_time_budget(lambda: 0.001):
        sample.check()
    assert sample.pauses == [0.001]


def test_recovered_worktree_has_requested_head_and_leaves_sibling_untouched(repository, monkeypatch):
    repo, commit = repository
    real = git._git
    attempts = []
    with git.with_worktree(repo, commit) as sibling:
        (sibling / "owned").write_bytes(b"other worker")
        def race(location, args, stdin=None):
            if args[:2] == ["worktree", "add"]:
                attempts.append(args[-2])
                if len(attempts) == 1:
                    return git.Outcome(128, RACE, 0, False)
            return real(location, args, stdin)

        monkeypatch.setattr(git, "_git", race)
        with git.with_worktree(repo, commit) as current:
            assert current != sibling and (current / "valor.py").read_bytes() == b"VALOR = 1\n"
            assert real(current, ["rev-parse", "HEAD"]).output.strip() == commit
            assert attempts == [str(current)] * 2
        assert _worktrees(repo) == [repo.resolve(), sibling.resolve()]
        assert (sibling / "owned").read_bytes() == b"other worker"
    assert _worktrees(repo) == [repo.resolve()]
