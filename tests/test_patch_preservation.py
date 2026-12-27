"""Exercise a real index separately from the working tree during apply and recovery."""
from __future__ import annotations

import os
import sqlite3
import stat

import pytest

from anaconda_harness import apply_answer, i18n, implementation, ledger, terminal
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import CALC, DIFF_CALC, DIFF_TEST, FILES, console, git, response, unique_patch, validate

_NEW = "tests/test_soma_novo.py"
_SIBLING = "tests/test_base.py"
_NOTE = "tests/notes.txt"
_APPLIED = CALC.replace("a - b", "a + b").encode()
_TEST = b"from calc import soma\n\n\ndef test_soma():\n    assert soma(2, 3) == 5\n"


def _git_state(repo):
    return git(repo, "rev-parse", "HEAD"), git(repo, "ls-files", "--stage", "-z"), (repo / ".git/index").read_bytes()


def _tree(repo):
    return {p.relative_to(repo).as_posix(): (p.read_bytes(), p.stat().st_mode)
            for p in repo.rglob("*") if ".git" not in p.parts and p.is_file()}


def _edit_sibling(repo, version):
    staged = f"version = {version}\n"
    draft = f"# draft {version}\r\n".encode()
    sibling = repo / _SIBLING
    sibling.write_bytes(staged.encode())
    git(repo, "add", "--", _SIBLING)
    sibling.write_bytes(draft)
    assert git(repo, "show", f":{_SIBLING}") == staged
    assert git(repo, "show", f"HEAD:{_SIBLING}") == FILES[_SIBLING]
    assert len({FILES[_SIBLING].encode(), staged.encode(), sibling.read_bytes()}) == 3
    (repo / _NOTE).write_bytes(draft + b"untracked")


@pytest.fixture
def proposal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, FILES, "simple addition")
    patch_id = validate(repo, profile)
    _edit_sibling(repo, 1)
    return repo, profile, patch_id


@pytest.mark.parametrize("kind", ["third-version", "reversed", "already-written", "mode", "absent", "intent"])
def test_staged_changes_conflict_even_when_the_worktree_matches_head_or_the_patch(proposal, kind):
    repo, profile, patch_id = proposal
    name = _NEW if kind in ("absent", "intent") else "calc.py"
    target = repo / name
    if kind == "mode":
        git(repo, "update-index", "--chmod=+x", "--", name)
        assert git(repo, "ls-files", "--stage", "--", name).startswith("100755 ")
    else:
        target.write_bytes(b"# staged\n")
        git(repo, "add", *(["-N"] if kind == "intent" else []), "--", name)
        if name == _NEW:
            target.unlink()
        else:
            target.write_bytes({"third-version": b"# draft\r\n", "reversed": CALC.encode(),
                                "already-written": _APPLIED}[kind])
            assert git(repo, "show", f":{name}") == "# staged\n"
    before = _git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)
    with pytest.raises(ValueError, match="alterações locais") as conflict:
        implementation.apply(profile, repo, patch_id)
    assert name in str(conflict.value)
    assert (_git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)) == before


@pytest.mark.parametrize("interrupt", [False, True])
def test_parallel_edits_in_a_sibling_survive_apply_rollback_and_retry(proposal, monkeypatch, interrupt):
    repo, profile, patch_id = proposal
    target = repo / "calc.py"
    if os.name == "posix":
        target.chmod(target.stat().st_mode ^ stat.S_IRGRP)
    before, expected = _git_state(repo), _tree(repo)
    transition = implementation.transition_patch
    updated = []

    def edit_during_record(*args, **kwargs):
        assert _git_state(repo) == before
        _edit_sibling(repo, 2)
        sibling = repo / _SIBLING
        sibling.chmod(stat.S_IREAD if os.name == "nt" else sibling.stat().st_mode | stat.S_IXUSR)
        updated.append(_git_state(repo))
        expected.update({name: _tree(repo)[name] for name in (_SIBLING, _NOTE)})
        if interrupt:
            raise sqlite3.OperationalError("record interrupted")
        return transition(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(implementation, "transition_patch", edit_during_record)
        if interrupt:
            with pytest.raises(sqlite3.OperationalError, match="record interrupted"):
                implementation.apply(profile, repo, patch_id)
            assert _tree(repo) == expected and _git_state(repo) == updated[0]
            assert ledger.patch_record(profile, patch_id)["estado"] == "VALIDADO"
        else:
            assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    if interrupt:
        assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    assert _git_state(repo) == updated[0] != before
    expected["calc.py"] = _APPLIED, expected["calc.py"][1]
    expected[_NEW] = _TEST, expected[_NOTE][1]
    assert _tree(repo) == expected


def _change_permissions(path):
    original = path.stat().st_mode
    path.chmod(stat.S_IREAD if os.name == "nt" else original ^ stat.S_IXUSR)
    assert path.stat().st_mode != original
    return original


@pytest.mark.parametrize("path", ["calc.py", _NEW])
@pytest.mark.parametrize("action", ["chmod", "stage"])
def test_rollback_only_reverts_files_without_later_changes(proposal, monkeypatch, path, action):
    repo, profile, patch_id = proposal
    expected = _tree(repo)
    before = ledger.patch_record(profile, patch_id)
    saved = []

    def edit_before_failure(*args, **kwargs):
        assert (repo / "calc.py").read_bytes() == _APPLIED and (repo / _NEW).read_bytes() == _TEST
        if action == "chmod":
            _change_permissions(repo / path)
        else:
            git(repo, "add", "--", path)
        expected[path] = _tree(repo)[path]
        saved.append(_git_state(repo))
        raise sqlite3.OperationalError("record interrupted")

    with monkeypatch.context() as patched:
        patched.setattr(implementation, "transition_patch", edit_before_failure)
        with pytest.raises(ValueError) as conflict:
            implementation.apply(profile, repo, patch_id)
    assert path in str(conflict.value) and isinstance(conflict.value.__cause__, sqlite3.OperationalError)
    assert _git_state(repo) == saved[0] and _tree(repo) == expected
    assert ledger.patch_record(profile, patch_id) == before
    if action == "chmod":
        os.chmod(repo / path, expected[_NOTE][1])
        assert (repo / path).stat().st_mode == expected[_NOTE][1]
    else:
        git(repo, "restore", "--staged", "--", path)
    pending = _git_state(repo)
    assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    expected["calc.py"] = _APPLIED, expected[_NOTE][1]
    expected[_NEW] = _TEST, expected[_NOTE][1]
    assert _git_state(repo) == pending and _tree(repo) == expected


@pytest.mark.parametrize("lang", ["pt", "en"])
@pytest.mark.parametrize("path", ["calc.py", _NEW])
def test_undo_advice_respects_permission_only_changes(proposal, capsys, lang, path):
    repo, profile, patch_id = proposal
    assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    _change_permissions(repo / path)
    before = _git_state(repo), _tree(repo)
    capsys.readouterr()
    with i18n.using(lang):
        terminal.Session(repo=repo, data_dir=profile).execute("undo" if lang == "en" else "desfaça")
    output = " ".join(capsys.readouterr().out.split())
    assert "git --literal-pathspecs restore" not in output
    assert "manually remove" not in output and "apague os caminhos" not in output
    assert path in output and ("conflict" if lang == "en" else "conflito") in output.lower()
    assert (_git_state(repo), _tree(repo)) == before


def test_direct_answer_and_undo_preserve_distinct_staged_and_worktree_edits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    name = "shop.ts"
    base = "export function price() { return 1; }\n"
    fixture_repository(repo, {**FILES, name: base}, "prices")
    target = repo / name
    target.write_bytes((base + "// staged\n").encode())
    git(repo, "add", "--", name)
    target.write_bytes((base + "// draft\n").replace("\n", "\r\n").encode())
    assert git(repo, "show", f":{name}") == base + "// staged\n"
    assert git(repo, "show", f"HEAD:{name}") == base
    session = terminal.Session(repo=repo, data_dir=profile, last_answer="```ts\nexport function price() { return 2; }\n```")
    state, tree = _git_state(repo), _tree(repo)
    planned = apply_answer.plan(session, path=name)
    assert planned.files and not planned.refused
    apply_answer.write(session, repo, planned)
    changed = tree[name][0].replace(b"return 1", b"return 2"), tree[name][1]
    assert _git_state(repo) == state and _tree(repo) == {**tree, name: changed}
    _edit_sibling(repo, 3)
    state, expected = _git_state(repo), _tree(repo)
    assert apply_answer.undo(session)
    assert _git_state(repo) == state and _tree(repo) == {**expected, name: tree[name]}


def test_read_only_target_is_not_left_writable_or_partially_applied(proposal, monkeypatch):
    repo, profile, patch_id = proposal
    target = repo / "calc.py"
    original = target.stat().st_mode
    target.chmod(stat.S_IREAD)
    before = _git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("interrupted ledger")

    try:
        with monkeypatch.context() as patched:
            patched.setattr(implementation, "transition_patch", unavailable)
            with pytest.raises((ValueError, sqlite3.OperationalError)) as failure:
                implementation.apply(profile, repo, patch_id)
        if isinstance(failure.value, ValueError):
            assert os.name == "nt" and "git apply recusou" in str(failure.value)
        else:
            assert str(failure.value) == "interrupted ledger"
        assert (_git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)) == before
    finally:
        os.chmod(target, original)
        assert target.stat().st_mode == original


def test_stage_while_git_checks_the_patch_is_preserved(proposal, monkeypatch):
    repo, profile, patch_id = proposal
    target = repo / "calc.py"
    git_command, saved = implementation._git, []

    def stage_during_check(root, args, stdin=None):
        result = git_command(root, args, stdin)
        if root == repo and "apply" in args and "--check" in args:
            assert result.code == 0
            target.write_bytes(b"# staged now\n")
            git(repo, "add", "--", "calc.py")
            target.write_bytes(CALC.encode())
            saved.append((_git_state(repo), _tree(repo)))
        return result

    monkeypatch.setattr(implementation, "_git", stage_during_check)
    with pytest.raises(ValueError, match=r"alterações locais.*calc\.py"):
        implementation.apply(profile, repo, patch_id)
    assert saved == [(_git_state(repo), _tree(repo))]
    assert ledger.patch_record(profile, patch_id)["estado"] == "VALIDADO"


def test_mode_returned_to_git_default_by_the_user_is_not_ours_to_restore(proposal, monkeypatch):
    repo, profile, patch_id = proposal
    target = repo / "calc.py"
    original = target.stat().st_mode
    if os.name == "posix":
        target.chmod(original ^ stat.S_IRGRP)
    before = _tree(repo)
    state = _git_state(repo)

    def change_after_apply(*args, **kwargs):
        assert _tree(repo)["calc.py"] == (_APPLIED, before["calc.py"][1])
        target.chmod(stat.S_IREAD if os.name == "nt" else original)
        before["calc.py"] = _tree(repo)["calc.py"]
        raise sqlite3.OperationalError("interrupted ledger")

    with monkeypatch.context() as patched:
        patched.setattr(implementation, "transition_patch", change_after_apply)
        with pytest.raises(ValueError, match=r"calc\.py") as conflict:
            implementation.apply(profile, repo, patch_id)
    assert isinstance(conflict.value.__cause__, sqlite3.OperationalError)
    assert _git_state(repo) == state and _tree(repo) == before
    assert ledger.patch_record(profile, patch_id)["estado"] == "VALIDADO"


@pytest.mark.parametrize("lang, command, text", [
    ("pt", "/aplicar", "alterações locais suas"),
    ("en", "/apply", "local changes of yours"),
])
def test_the_console_reports_the_staged_target_before_review(proposal, monkeypatch, lang, command, text):
    repo, profile, patch_id = proposal
    target = repo / "calc.py"
    target.write_bytes(b"# staged\n")
    git(repo, "add", "--", target.name)
    target.write_bytes(CALC.encode())
    before = _git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)
    monkeypatch.setenv("ANACONDA_LANG", lang)
    code, out, error, sends = console(repo, profile, [f"{command} {patch_id}", "/exit"])
    assert code == 0 and not sends, error
    assert text in " ".join(out.split()) and "calc.py" in out
    assert "Review the diff above" not in out and "Confira o diff acima" not in out
    assert (_git_state(repo), _tree(repo), ledger.patch_record(profile, patch_id)) == before


def test_a_stage_between_crlf_and_lf_writes_rolls_back_only_the_first_part(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {**FILES, "util.py": "RATE = 1\n"}, "mixed endings")
    diff = "diff --git a/util.py b/util.py\n--- a/util.py\n+++ b/util.py\n@@ -1 +1 @@\n-RATE = 1\n+RATE = 2\n"
    answer = response(DIFF_CALC.format(op="+") + diff + DIFF_TEST).replace('["calc.py"]', '["calc.py", "util.py"]')
    code, _, error, sends = console(repo, profile, [
        "/implementar --alvo=calc.py --alvo=util.py corrigir a soma", "sim", "/sair"], text=answer)
    assert code == 0 and len(sends) == 1, error
    before = unique_patch(profile)
    assert before["estado"] == "VALIDADO"
    _edit_sibling(repo, 1)
    (repo / "calc.py").write_bytes(CALC.replace("\n", "\r\n").encode())
    tree, saved = _tree(repo), []
    git_command = implementation._git

    def stage_next_file(root, args, stdin=None):
        result = git_command(root, args, stdin)
        if root == repo and "apply" in args and "--check" not in args and not saved:
            assert result.code == 0 and (repo / "calc.py").read_bytes() == _APPLIED.replace(b"\n", b"\r\n")
            assert (repo / _NEW).read_bytes() == _TEST.replace(b"\n", b"\r\n")
            target = repo / "util.py"
            target.write_bytes(b"RATE = 3\n")
            git(repo, "add", "--", target.name)
            target.write_bytes(tree[target.name][0])
            saved.append(_git_state(repo))
        return result

    monkeypatch.setattr(implementation, "_git", stage_next_file)
    with pytest.raises(ValueError, match=r"alterações locais.*util\.py"):
        implementation.apply(profile, repo, before["id"])
    assert saved == [_git_state(repo)] and _tree(repo) == tree
    assert unique_patch(profile) == before
