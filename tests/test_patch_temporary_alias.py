"""Patch recovery must work when the system temporary directory has an alias."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import tempfile

import pytest

from anaconda_harness import implementation, ledger, processes
from anaconda_harness.contained_files import regular_file
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import CALC, DIFF_CALC, FILES, git, validate
from tests.test_patch_preservation import _git_state, _tree
from tests.test_patch_undo_advice import _advice


NEW = "tests/test_soma_novo.py"
APPLIED = CALC.replace("a - b", "a + b").encode()
NOTE = b"unrelated local draft\r\n"


def _link_directory(target, alias):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(alias))
        assert alias.is_junction()
    else:
        alias.symlink_to(target, target_is_directory=True)
        assert alias.is_symlink()
    assert alias.resolve(strict=True) == target.resolve(strict=True)


def _remove_link(alias):
    if os.name == "nt":
        alias.rmdir()
    else:
        alias.unlink()


def test_changing_the_temp_alias_does_not_redirect_writes_or_cleanup(tmp_path, monkeypatch):
    parent, other, alias = (tmp_path / name for name in ("physical", "other", "alias"))
    parent.mkdir()
    other.mkdir()
    _link_directory(parent, alias)
    monkeypatch.setattr(tempfile, "tempdir", str(alias))
    try:
        with processes.temporary_workdir(prefix="anaconda-test-") as folder:
            directory = Path(folder)
            assert directory.parent == parent.resolve(strict=True)
            _remove_link(alias)
            _link_directory(other, alias)
            peer = other / directory.name
            peer.mkdir()
            (peer / "draft").write_bytes(NOTE)
            (directory / "work").write_bytes(b"owned")
            assert (parent / directory.name / "work").read_bytes() == b"owned"
        assert not directory.exists() and not list(parent.iterdir())
        assert list(peer.iterdir()) == [peer / "draft"] and (peer / "draft").read_bytes() == NOTE
    finally:
        if os.path.lexists(alias):
            _remove_link(alias)


@pytest.fixture(params=[False, True], ids=["physical-temp", "aliased-temp"])
def temporary(tmp_path, monkeypatch, request):
    base = tmp_path.resolve()
    physical = base / "physical-temp"
    physical.mkdir()
    alias = base / "temp-alias"
    try:
        if request.param:
            _link_directory(physical, alias)
        selected = alias if request.param else physical
        with monkeypatch.context() as isolated:
            isolated.setattr(tempfile, "tempdir", str(selected))
            for name in ("TEMP", "TMP", "TMPDIR"):
                isolated.setenv(name, str(selected))
            yield base, physical
        assert not list(physical.iterdir())
    finally:
        if request.param and os.path.lexists(alias):
            _remove_link(alias)
            assert not os.path.lexists(alias)
    physical.rmdir()
    assert not physical.exists()


@pytest.fixture
def proposal(temporary, monkeypatch):
    base, physical = temporary
    monkeypatch.chdir(base)
    repo, profile = base / "repo", base / "profile"
    fixture_repository(repo, FILES, "synthetic calculation")
    patch_id = validate(repo, profile)
    (repo / "tests/notes.txt").write_bytes(NOTE)
    real_worktree = implementation.with_worktree
    worktrees = []

    @contextmanager
    def observed_worktree(*args, **kwargs):
        with real_worktree(*args, **kwargs) as tree:
            resolved = Path(tree).resolve(strict=True)
            assert resolved.is_relative_to(physical)
            worktrees.append(resolved)
            yield tree

    monkeypatch.setattr(implementation, "with_worktree", observed_worktree)
    yield repo, profile, patch_id
    assert worktrees and all(not tree.exists() for tree in worktrees)
    assert git(repo, "worktree", "list").count("\n") == 1


def test_interrupted_application_restores_exact_tree_and_can_retry(proposal, monkeypatch):
    repo, profile, patch_id = proposal
    before = _git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)
    failure = sqlite3.OperationalError("synthetic interrupted ledger")

    def stop_after_write(*args, **kwargs):
        assert (repo / "calc.py").read_bytes() == APPLIED
        assert (repo / NEW).is_file()
        raise failure

    with monkeypatch.context() as interrupted:
        interrupted.setattr(implementation, "transition_patch", stop_after_write)
        with pytest.raises(sqlite3.OperationalError) as stopped:
            implementation.apply(profile, repo, patch_id)
    assert stopped.value is failure
    assert (_git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)) == before
    assert not (repo / NEW).exists()

    assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    assert (repo / "calc.py").read_bytes() == APPLIED
    assert (repo / NEW).is_file() and (repo / "tests/notes.txt").read_bytes() == NOTE
    assert _git_state(repo) == before[0]


def test_partial_application_is_recognized_and_completed(proposal):
    repo, profile, patch_id = proposal
    before = _git_state(repo)
    result = implementation._git(repo, ["apply", "--whitespace=nowarn", "-"], DIFF_CALC.format(op="+").encode())
    assert result.code == 0 and not result.timed_out, result.output
    assert (repo / "calc.py").read_bytes() == APPLIED and not (repo / NEW).exists()
    record = ledger.patch_record(profile, patch_id)
    assert implementation.files_to_write(repo, record, record["desfechos"]["diff"]) == ([], [NEW])

    assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    assert (repo / "calc.py").read_bytes() == APPLIED and (repo / NEW).is_file()
    assert (repo / "tests/notes.txt").read_bytes() == NOTE and _git_state(repo) == before


@pytest.mark.parametrize("changed", ["calc.py", NEW])
def test_undo_advice_requires_an_unchanged_application(proposal, capsys, changed):
    repo, profile, patch_id = proposal
    assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    intact = _git_state(repo), _tree(repo)
    output = _advice(repo, profile, "en", capsys)
    assert "git --literal-pathspecs restore -- calc.py" in output
    assert "manually remove" in output and NEW in output
    assert implementation.short_id(patch_id) in output and "tests/notes.txt" not in output
    assert (_git_state(repo), _tree(repo)) == intact

    target = repo / changed
    target.write_bytes(target.read_bytes() + NOTE)
    edited = _git_state(repo), _tree(repo)
    output = _advice(repo, profile, "en", capsys)
    assert "conflict" in output.lower() and changed in output
    assert "git --literal-pathspecs restore" not in output and "manually remove" not in output
    assert implementation.short_id(patch_id) in output
    assert (_git_state(repo), _tree(repo)) == edited


@pytest.mark.parametrize("kind", ["directory", "hardlink"])
def test_temporary_ancestor_does_not_authorize_nested_links(temporary, kind):
    _, physical = temporary
    owned, outside = physical / "owned", physical / "outside"
    owned.mkdir()
    outside.mkdir()
    target = outside / "sample.txt"
    target.write_bytes(b"original")
    link = owned / "redirected"
    try:
        if kind == "directory":
            _link_directory(outside, link)
            through_link = link / target.name
        else:
            os.link(target, link)
            assert target.stat().st_nlink == 2
            through_link = link
        with regular_file(target) as stream:
            assert stream.read() == b"original"
        with pytest.raises(OSError):
            with regular_file(through_link, single_link=True, update=True) as stream:
                stream.write(b"changed")
        assert target.read_bytes() == b"original"
    finally:
        if os.path.lexists(link):
            if kind == "directory":
                _remove_link(link)
            else:
                link.unlink()
        target.unlink()
        outside.rmdir()
        owned.rmdir()
