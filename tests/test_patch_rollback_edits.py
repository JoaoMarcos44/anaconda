"""A failed application may roll back its own writes only."""
from __future__ import annotations

import sqlite3

import pytest

from anaconda_harness import implementation, ledger
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.sandbox_git import Outcome
from tests.test_implementation import CALC, DIFF_CALC, DIFF_TEST, FILES, git, validate

_NEW = "tests/test_soma_novo.py"
_LOCAL = b"# rascunho local\r\n"
_APPLIED = CALC.replace("a - b", "a + b").encode()


@pytest.fixture
def proposal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, FILES, "synthetic calculation")
    patch_id = validate(repo, profile)
    (repo / "tests/notes.txt").write_bytes(_LOCAL)
    return repo, profile, patch_id


def _assert_pending(repo, profile, patch_id):
    record = ledger.patch_record(profile, patch_id)
    assert record["estado"] == "VALIDADO"
    assert git(repo, "rev-parse", "HEAD").strip() == record["commit_base"]
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert (repo / "tests/notes.txt").read_bytes() == _LOCAL


@pytest.mark.parametrize("same_bytes", [False, True])
@pytest.mark.parametrize("step", ["check", "apply"])
@pytest.mark.parametrize("path", ["calc.py", _NEW])
def test_git_refusal_does_not_revert_a_concurrent_save(proposal, monkeypatch, step, path, same_bytes):
    repo, profile, patch_id = proposal
    git_command = implementation._git
    ran = []

    def save_before_git(root, args, stdin=None):
        if root == repo and "apply" in args and ("--check" in args) == (step == "check"):
            if same_bytes:
                own = DIFF_TEST if path == _NEW else DIFF_CALC.format(op="+")
                assert git_command(root, ["apply", "-"], own.encode()).code == 0
            else:
                (root / path).write_bytes(_LOCAL)
            ran.append((step, (root / path).read_bytes()))
        return git_command(root, args, stdin)

    monkeypatch.setattr(implementation, "_git", save_before_git)
    with pytest.raises(ValueError) as failure:
        implementation.apply(profile, repo, patch_id)
    assert [phase for phase, _ in ran] == [step]
    assert (repo / path).read_bytes() == ran[0][1]
    assert path in str(failure.value)
    if path == _NEW:
        assert (repo / "calc.py").read_bytes() == CALC.encode()
    else:
        assert not (repo / _NEW).exists()
    _assert_pending(repo, profile, patch_id)


@pytest.mark.parametrize("path", ["calc.py", _NEW])
@pytest.mark.parametrize("crlf", [False, True])
@pytest.mark.parametrize("edit", ["append", "prefix"])
def test_rollback_preserves_an_edit_after_git_and_restores_the_other_file(proposal, monkeypatch, path, crlf, edit):
    repo, profile, patch_id = proposal
    original = CALC.replace("\n", "\r\n" if crlf else "\n").encode()
    (repo / "calc.py").write_bytes(original)
    edited = []

    def edited_before_record(*args, **kwargs):
        assert (repo / "calc.py").read_bytes().replace(b"\r\n", b"\n") == _APPLIED
        assert (repo / _NEW).is_file()
        written = (repo / path).read_bytes()
        edited.append(written + _LOCAL if edit == "append" else written.splitlines(keepends=True)[0])
        (repo / path).write_bytes(edited[0])
        raise sqlite3.OperationalError("interrupted ledger")

    monkeypatch.setattr(implementation, "transition_patch", edited_before_record)
    with pytest.raises(ValueError) as failure:
        implementation.apply(profile, repo, patch_id)
    assert (repo / path).read_bytes() == edited[0]
    assert path in str(failure.value)
    assert isinstance(failure.value.__cause__, sqlite3.OperationalError)
    if path == _NEW:
        assert (repo / "calc.py").read_bytes() == original
    else:
        assert not (repo / _NEW).exists()
    _assert_pending(repo, profile, patch_id)


def test_clean_rollback_can_be_retried_without_touching_untracked_files(proposal, monkeypatch):
    repo, profile, patch_id = proposal

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("interrupted ledger")

    with monkeypatch.context() as patched:
        patched.setattr(implementation, "transition_patch", unavailable)
        with pytest.raises(sqlite3.OperationalError, match="interrupted ledger"):
            implementation.apply(profile, repo, patch_id)
    assert (repo / "calc.py").read_bytes() == CALC.encode()
    assert not (repo / _NEW).exists()
    _assert_pending(repo, profile, patch_id)
    assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    assert (repo / "calc.py").read_bytes() == _APPLIED
    assert b"assert soma(2, 3) == 5" in (repo / _NEW).read_bytes()
    assert (repo / "tests/notes.txt").read_bytes() == _LOCAL


@pytest.mark.parametrize("code", [-25, 128])
def test_fatal_git_write_restores_a_tracked_prefix_and_preserves_an_uncertain_new_file(proposal, monkeypatch, code):
    repo, profile, patch_id = proposal
    git_command = implementation._git
    first_line = b"from calc import soma\n"

    def partial_write(root, args, stdin=None):
        if root == repo and "apply" in args and "--check" not in args:
            (root / "calc.py").write_bytes(_APPLIED[:-2])
            (root / _NEW).write_bytes(first_line)
            return Outcome(code, "interrupted while writing", 0, False)
        return git_command(root, args, stdin)

    monkeypatch.setattr(implementation, "_git", partial_write)
    with pytest.raises(ValueError) as failure:
        implementation.apply(profile, repo, patch_id)
    assert (repo / "calc.py").read_bytes() == CALC.encode()
    assert (repo / _NEW).read_bytes() == first_line
    assert _NEW in str(failure.value) and "calc.py" not in str(failure.value)
    _assert_pending(repo, profile, patch_id)


def test_user_prefix_saved_during_recovery_is_not_a_partial_git_write(proposal, monkeypatch):
    repo, profile, patch_id = proposal
    original_git, disposable = implementation._git, implementation.with_worktree
    target = repo / "calc.py"
    prefix = _APPLIED.splitlines(keepends=True)[0]

    def interrupted(root, args, stdin=None):
        result = original_git(root, args, stdin)
        if root == repo and "apply" in args and "--check" not in args:
            assert result.code == 0 and target.read_bytes() == _APPLIED
            raise OSError("interrupted after writing")
        return result

    def edit_during_recovery(*args):
        target.write_bytes(prefix)
        return disposable(*args)

    monkeypatch.setattr(implementation, "_git", interrupted)
    monkeypatch.setattr(implementation, "with_worktree", edit_during_recovery)
    with pytest.raises(ValueError) as failure:
        implementation.apply(profile, repo, patch_id)
    assert target.read_bytes() == prefix
    assert target.name in str(failure.value) and isinstance(failure.value.__cause__, OSError)
    assert not (repo / _NEW).exists()
    _assert_pending(repo, profile, patch_id)
