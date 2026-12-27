"""Verify the repository and saved decisions together when a reviewed application stops."""
from __future__ import annotations

import os
import sqlite3
import stat

import pytest

from anaconda_harness import i18n, implementation, ledger
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import CALC, DIFF_CALC, DIFF_TEST, FILES, console, git, response, unique_patch

_OLD = "legacy.py"
_DELETE = ("diff --git a/legacy.py b/legacy.py\ndeleted file mode 100644\n"
           "--- a/legacy.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-LEGACY = 1\n")
_NEW = "tests/test_soma_novo.py"
_EXPECTED = CALC.replace("a - b", "a + b").encode()
_TEST = b"from calc import soma\n\n\ndef test_soma():\n    assert soma(2, 3) == 5\n"
_NOTE = b"local draft\r\n"


@pytest.fixture
def proposal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {**FILES, _OLD: "LEGACY = 1\n"}, "simple addition")
    answer = response(_DELETE + DIFF_CALC.format(op="+") + DIFF_TEST).replace(
        '["calc.py"]', '["legacy.py", "calc.py"]')
    code, _, err, sends = console(repo, profile, [
        "/implementar --alvo=calc.py --alvo=legacy.py corrigir a soma", "sim", "/sair"], text=answer)
    assert code == 0 and len(sends) == 1, err
    before = unique_patch(profile)
    assert before["estado"] == "VALIDADO" and before["arquivos"] == [_OLD, "calc.py", _NEW]
    (repo / "notes.txt").write_bytes(_NOTE)
    return repo, profile, before


def _check_once(repo, profile, before):
    after = unique_patch(profile)
    assert after["id"] == before["id"]
    assert after["transicoes"][:-1] == before["transicoes"]
    assert after["estado"] == after["transicoes"][-1]["estado"] == "APLICADO"
    assert ledger.verify_patch(after)["status"] == "verified"
    assert not (repo / _OLD).exists()
    assert (repo / "calc.py").read_bytes() == _EXPECTED
    assert (repo / _NEW).read_bytes() == _TEST
    assert (repo / "notes.txt").read_bytes() == _NOTE
    assert git(repo, "rev-parse", "HEAD").strip() == before["commit_base"]
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert git(repo, "worktree", "list").count("\n") == 1
    with pytest.raises(ValueError, match="já foi aplicado"):
        implementation.apply(profile, repo, before["id"])
    assert unique_patch(profile) == after


@pytest.mark.parametrize("failure", [SystemExit(7), OSError("late close"), sqlite3.OperationalError("late write")])
def test_a_failure_after_the_record_cannot_undo_a_completed_application(proposal, monkeypatch, failure):
    repo, profile, before = proposal
    transition = implementation.transition_patch

    def stop_after_record(*args, **kwargs):
        assert transition(*args, **kwargs)["estado"] == "APLICADO"
        raise failure

    monkeypatch.setattr(implementation, "transition_patch", stop_after_record)
    with pytest.raises(type(failure)) as stopped:
        implementation.apply(profile, repo, before["id"])
    assert stopped.value is failure
    _check_once(repo, profile, before)


@pytest.mark.parametrize("all_done", [False, True])
def test_review_after_an_interrupted_deletion_completes_only_missing_files(proposal, monkeypatch, all_done):
    repo, profile, before = proposal
    patch_id = before["id"]
    written = before["desfechos"]["diff"] if all_done else _DELETE
    assert implementation._git(repo, ["apply", "-"], written.encode()).code == 0
    assert not (repo / _OLD).exists()
    original = implementation._git
    writes = []

    def count_writes(root, args, stdin=None):
        if root == repo and "apply" in args and "--check" not in args:
            writes.append(stdin)
        return original(root, args, stdin)

    monkeypatch.setattr(implementation, "_git", count_writes)
    code, out, err, sends = console(repo, profile, [f"/apply {patch_id}", "", "/exit"])
    assert code == 0 and not sends, err
    assert "already have its changes: legacy.py" in " ".join(out.split())
    assert not writes and unique_patch(profile) == before
    assert not (repo / _OLD).exists()
    assert (repo / "calc.py").read_bytes() == (_EXPECTED if all_done else CALC.encode())
    assert (repo / _NEW).exists() == all_done

    code, out, err, sends = console(repo, profile, [f"/aplicar {patch_id}", "sim", patch_id[6:14], "/sair"])
    assert code == 0 and not sends and "APPLIED" in out, err
    assert writes == ([] if all_done else [(DIFF_CALC.format(op="+") + DIFF_TEST).encode()])
    outcomes = unique_patch(profile)["desfechos"]
    assert outcomes["testes_base"]["codigo"] == 1 and outcomes["testes"]["codigo"] == 0
    _check_once(repo, profile, before)


@pytest.mark.parametrize("other_change", [None, b"", b"# local draft\n"])
def test_an_unrelated_edit_or_removal_still_stops_recovery(proposal, other_change):
    repo, profile, before = proposal
    (repo / _OLD).unlink()
    calc = repo / "calc.py"
    if other_change is None:
        calc.unlink()
    else:
        calc.write_bytes(other_change)
    with pytest.raises(ValueError, match="alterações locais.*calc.py"):
        implementation.apply(profile, repo, before["id"])
    assert (calc.read_bytes() if calc.exists() else None) == other_change
    assert not (repo / _OLD).exists() and not (repo / _NEW).exists()
    assert unique_patch(profile) == before


@pytest.mark.parametrize("committed", [False, True])
def test_ambiguous_decision_is_reported_and_preserved_until_it_can_be_read(proposal, monkeypatch, committed):
    repo, profile, before = proposal
    transition = implementation.transition_patch

    def unavailable(*args):
        raise OSError("cannot read local history")

    def interruption(*args, **kwargs):
        if committed:
            assert transition(*args, **kwargs)["estado"] == "APLICADO"
        patched.setattr(implementation, "patch_record", unavailable)
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(implementation, "transition_patch", interruption)
        with pytest.raises(ValueError, match="git diff.*/patches") as failure:
            try:
                implementation.apply(profile, repo, before["id"])
            except KeyboardInterrupt:
                pytest.fail("The patch decision was not checked before reporting cancellation.")
        assert isinstance(failure.value.__cause__, KeyboardInterrupt)
        assert before["id"] in str(failure.value)
        with i18n.using("en"):
            assert f"Check git diff and /patches {before['id']}." in i18n.tr(str(failure.value))
    assert not (repo / _OLD).exists()
    assert (repo / "calc.py").read_bytes() == _EXPECTED and (repo / _NEW).read_bytes() == _TEST
    if not committed:
        assert unique_patch(profile) == before
        assert implementation.apply(profile, repo, before["id"])["estado"] == "APLICADO"
    _check_once(repo, profile, before)


@pytest.mark.parametrize("whitespace", ["fix", "error-all"])
def test_retry_compares_the_exact_reviewed_spaces_despite_git_settings(tmp_path, monkeypatch, whitespace):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, FILES, "simple addition")
    test_diff = DIFF_TEST.replace("== 5\n", "== 5   \n")
    console(repo, profile, ["/implement correct the sum", "yes", "/exit"],
            text=response(DIFF_CALC.format(op="+") + test_diff))
    before = unique_patch(profile)
    assert before["estado"] == "VALIDADO"
    git(repo, "config", "apply.whitespace", whitespace)
    assert implementation._git(repo, ["apply", "--whitespace=nowarn", "-"], test_diff.encode()).code == 0
    expected = _TEST.replace(b"== 5\n", b"== 5   \n")
    assert (repo / _NEW).read_bytes() == expected
    assert implementation.apply(profile, repo, before["id"])["estado"] == "APLICADO"
    assert (repo / _NEW).read_bytes() == expected and (repo / "calc.py").read_bytes() == _EXPECTED
    assert len(unique_patch(profile)["transicoes"]) == 3


@pytest.mark.skipif(os.name != "posix", reason="Git executable permissions require a POSIX worktree")
@pytest.mark.parametrize("path", ["calc.py", _NEW])
def test_bytes_alone_cannot_prove_a_reviewed_write_after_local_chmod(proposal, path):
    repo, profile, before = proposal
    target = repo / path
    target.parent.mkdir(exist_ok=True)
    expected = _EXPECTED if path == "calc.py" else _TEST
    target.write_bytes(expected)
    original = target.stat().st_mode
    assert not original & stat.S_IXUSR
    target.chmod(original | stat.S_IXUSR)
    mode = target.stat().st_mode
    assert mode & stat.S_IXUSR
    with pytest.raises(ValueError, match="alterações locais|já existem") as conflict:
        implementation.apply(profile, repo, before["id"])
    assert path in str(conflict.value)
    assert target.stat().st_mode == mode and target.read_bytes() == expected
    assert (repo / _OLD).read_bytes() == b"LEGACY = 1\n"
    assert (repo / "notes.txt").read_bytes() == _NOTE
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert unique_patch(profile) == before

    # With the original Git permissions restored, a retry must complete the other two changes.
    target.chmod(original)
    implementation.apply(profile, repo, before["id"])
    assert target.stat().st_mode == original
    _check_once(repo, profile, before)


def test_an_empty_file_is_not_a_completed_deletion(proposal):
    repo, profile, before = proposal
    (repo / _OLD).write_bytes(b"")
    with pytest.raises(ValueError, match=r"alterações locais.*legacy\.py"):
        implementation.apply(profile, repo, before["id"])
    assert (repo / _OLD).read_bytes() == b""
    assert (repo / "calc.py").read_bytes() == CALC.encode() and not (repo / _NEW).exists()
    assert unique_patch(profile) == before


def test_interrupted_retest_keeps_the_last_receipt_and_the_pending_patch(proposal, monkeypatch):
    repo, profile, before = proposal
    patch_id = before["id"]
    code, out, err, sends = console(repo, profile, [f"/test {patch_id}", "yes", patch_id[6:14], "/exit"])
    assert code == 0 and not sends and "without applying" in out, err
    checked = unique_patch(profile)
    assert checked["estado"] == "VALIDADO" and checked["transicoes"] == before["transicoes"]
    receipt = checked["desfechos"]["ultima_verificacao"]
    assert receipt["base"] == 1 and receipt["candidato"] == 0
    assert checked["desfechos"] == {**before["desfechos"], "ultima_verificacao": receipt}
    assert checked["selo"] != before["selo"]
    (repo / _OLD).unlink()

    def interrupt_review(command, worktree, *args, **kwargs):
        assert worktree != repo and (worktree / _OLD).read_bytes() == b"LEGACY = 1\n"
        assert (worktree / _NEW).read_bytes() == _TEST
        raise KeyboardInterrupt

    monkeypatch.setattr(implementation, "execute", interrupt_review)
    with pytest.raises(KeyboardInterrupt):
        implementation.verify_after_review(profile, repo, patch_id, test_only=True)
    assert unique_patch(profile) == implementation.pending_patch(profile, repo) == checked
    assert not (repo / _OLD).exists() and not (repo / _NEW).exists()
    assert (repo / "calc.py").read_bytes() == CALC.encode() and (repo / "notes.txt").read_bytes() == _NOTE
    assert git(repo, "worktree", "list").count("\n") == 1
    assert git(repo, "diff", "--cached", "--name-only") == ""
