"""A new timestamp on a file is not a local change, and a real change is never taken for one."""
from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from anaconda_harness import implementation, ledger, sandbox_git
from tests.test_implementation import CALC, console, environment as environment, git, validate

_OLD = 1_577_836_800


def _index(repo):
    return (repo / ".git/index").read_bytes()


def _touch(repo, name="calc.py"):
    os.utime(repo / name, (_OLD, _OLD))


@pytest.mark.parametrize("refresh", [None, "false", "true"])
def test_a_file_with_only_a_new_timestamp_takes_the_patch(environment, refresh):
    repo, profile = environment
    pid = validate(repo, profile)
    if refresh:
        git(repo, "config", "diff.autoRefreshIndex", refresh)
    _touch(repo)
    before = _index(repo)
    assert implementation.apply(profile, repo, pid)["estado"] == "APLICADO"
    assert (repo / "calc.py").read_text("utf-8") == CALC.replace("a - b", "a + b")
    assert _index(repo) == before


def test_the_console_applies_a_patch_after_an_editor_saves_the_same_text(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    _touch(repo)
    _, out, err, _ = console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert "alterações locais" not in out + err
    assert ledger.patch_record(profile, pid)["estado"] == "APLICADO"


def test_a_linked_worktree_uses_its_own_index(environment, tmp_path):
    repo, profile = environment
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "--detach", str(linked))
    pid = validate(linked, profile)
    _touch(linked)
    (repo / "calc.py").write_text("# another folder\n", "utf-8")
    assert implementation.apply(profile, linked, pid)["estado"] == "APLICADO"
    assert (repo / "calc.py").read_text("utf-8") == "# another folder\n"


@pytest.mark.parametrize("change", ["text", "deleted", "same-size-and-time"])
def test_a_real_change_is_still_refused(environment, change):
    repo, profile = environment
    pid = validate(repo, profile)
    target = repo / "calc.py"
    if change == "text":
        target.write_bytes(CALC.replace("a - b", "a - b  # mine").encode())
        _touch(repo)
    elif change == "deleted":
        target.unlink()
    else:
        # The size and the time that Git recorded are the same, and the index is not newer. Git then compares the contents.
        git(repo, "config", "core.trustctime", "false")
        _touch(repo)
        git(repo, "update-index", "--refresh")
        target.write_bytes(CALC.replace("a - b", "a * b").encode())
        _touch(repo)
        _touch(repo, ".git/index")
    content, before = target.read_bytes() if target.exists() else None, _index(repo)
    with pytest.raises(ValueError, match=r"alterações locais suas: calc\.py"):
        implementation.apply(profile, repo, pid)
    assert (target.read_bytes() if target.exists() else None) == content
    assert _index(repo) == before and ledger.patch_record(profile, pid)["estado"] == "VALIDADO"
    assert not (repo / "tests/test_soma_novo.py").exists()


@pytest.mark.parametrize("failure", ["copy", "locate"])
def test_nothing_is_written_if_the_index_cannot_be_checked(environment, failure):
    repo, profile = environment
    pid = validate(repo, profile)
    (repo / "calc.py").write_bytes(CALC.replace("a - b", "a - b  # mine").encode())
    before = _index(repo)
    real = sandbox_git._git

    def refused(root, args, stdin=None):
        return sandbox_git.Outcome(128, "", 0.0, False) if "--git-path" in args else real(root, args, stdin)

    stopped = (patch.object(sandbox_git.shutil, "copy2", side_effect=PermissionError("held")) if failure == "copy"
               else patch.object(sandbox_git, "_git", refused))
    with stopped, pytest.raises(ValueError, match="Não foi possível conferir alterações locais"):
        implementation.apply(profile, repo, pid)
    assert _index(repo) == before and ledger.patch_record(profile, pid)["estado"] == "VALIDADO"
    assert "INDEX" not in "".join(sandbox_git._environment()) and sandbox_git._INDEX_COPY.get() is None
