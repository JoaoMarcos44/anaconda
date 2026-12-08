"""The update command identifies the verified revision without new lookups."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import updater


OFFICIAL = "a" * 40
LOCAL = "b" * 40


@pytest.fixture
def common(monkeypatch):
    upstream = Mock(return_value=OFFICIAL)
    monkeypatch.setattr(updater, "_upstream", upstream)
    monkeypatch.setattr(updater, "_environment", lambda: {})
    monkeypatch.setattr(updater, "_git_executable", lambda: "git")
    monkeypatch.setattr(updater, "_scripts_present", lambda dist: True)
    return upstream


@pytest.mark.parametrize("needs_update", [False, True], ids=["already-current", "same-version-update"])
def test_vcs_success_identifies_official_revision(common, monkeypatch, capsys, needs_update):
    def distribution(commit):
        return {"url": updater.OFFICIAL_REPOSITORY, "vcs_info": {"vcs": "git", "commit_id": commit}}

    installed = distribution(LOCAL if needs_update else OFFICIAL)
    verified = distribution(OFFICIAL)
    monkeypatch.setattr(updater, "_distribution", Mock(side_effect=[installed, verified, verified]))
    monkeypatch.setattr(updater, "_direct_url", lambda dist: dist)
    monkeypatch.setattr(updater, "_editable_checkout", lambda direct: None)
    install = Mock()
    monkeypatch.setattr(updater, "_install", install)

    assert updater.update_package() == 0
    output = capsys.readouterr()
    assert f"Revisão oficial verificada: {OFFICIAL}" in output.out.splitlines()
    assert output.err == ""
    assert common.call_count == 1
    assert install.call_count == int(needs_update)


@pytest.fixture
def editable(tmp_path, monkeypatch, common):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    config = SimpleNamespace(head=OFFICIAL, dirty=False, ahead=False, metadata_current=True, branch="main")
    monkeypatch.setattr(updater, "_distribution", lambda: object())
    monkeypatch.setattr(updater, "_direct_url", lambda dist: {})
    monkeypatch.setattr(updater, "_editable_checkout", lambda direct: checkout)
    monkeypatch.setattr(updater, "_checkout_project", lambda *args: {})
    monkeypatch.setattr(updater, "_metadata_matches", lambda *args: config.metadata_current)
    monkeypatch.setattr(updater, "_install", Mock())
    monkeypatch.setattr(updater, "_verify_editable", Mock())
    monkeypatch.setattr(updater, "_import_official_commit", Mock())

    def git(git_executable, cwd, env, *args, allow_failure=False):
        if args == ("rev-parse", "--show-toplevel"):
            return SimpleNamespace(stdout=str(checkout), returncode=0)
        if args == ("branch", "--show-current"):
            return SimpleNamespace(stdout=config.branch, returncode=0)
        if args == ("rev-parse", "HEAD"):
            return SimpleNamespace(stdout=config.head, returncode=0)
        if args == ("status", "--porcelain", "--untracked-files=normal"):
            return SimpleNamespace(stdout="?? local.txt\n" if config.dirty else "", returncode=0)
        if args == ("merge-base", "--is-ancestor", OFFICIAL, config.head):
            return SimpleNamespace(stdout="", returncode=0 if config.ahead else 1)
        if args == ("merge-base", "--is-ancestor", config.head, OFFICIAL):
            return SimpleNamespace(stdout="", returncode=0)
        if args == ("merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", OFFICIAL):
            return SimpleNamespace(stdout="", returncode=0)
        raise AssertionError(f"Comando Git inesperado: {args!r}")

    monkeypatch.setattr(updater, "_git", git)
    return config


@pytest.mark.parametrize(
    "head,dirty,ahead,metadata_current,local_required",
    [
        (OFFICIAL, False, False, True, False),
        (OFFICIAL, True, False, True, True),
        (OFFICIAL, False, False, False, False),
        (LOCAL, False, False, True, False),
        (LOCAL, False, True, True, True),
        (LOCAL, True, True, True, True),
    ],
    ids=["current", "local-edits", "metadata-repair", "fast-forward", "ahead", "ahead-with-edits"],
)
def test_editable_success_identifies_official_and_local_revisions(
        common, editable, capsys, head, dirty, ahead, metadata_current, local_required):
    editable.head = head
    editable.dirty = dirty
    editable.ahead = ahead
    editable.metadata_current = metadata_current

    assert updater.update_package() == 0
    output = capsys.readouterr()
    assert f"Revisão oficial verificada: {OFFICIAL}" in output.out.splitlines()
    local_lines = [line for line in output.out.splitlines() if line.startswith("Revisão do checkout: ")]
    if local_required:
        suffix = " (com alterações locais não commitadas)" if dirty else ""
        assert local_lines == [f"Revisão do checkout: {head}{suffix}"]
    else:
        assert not local_lines
    assert output.err == ""
    assert common.call_count == 1


@pytest.mark.parametrize(
    "branch,head,dirty,message",
    [
        ("feature", OFFICIAL, False, "A instalação editável precisa estar na branch main para atualizar."),
        ("main", LOCAL, True, "O checkout tem alterações locais; preserve-as antes de atualizar."),
    ],
    ids=["wrong-branch", "dirty-behind"],
)
def test_editable_errors_do_not_claim_success(common, editable, capsys, branch, head, dirty, message):
    editable.branch = branch
    editable.head = head
    editable.dirty = dirty

    with pytest.raises(updater.UpdateError, match=message.replace(".", r"\.")) as error:
        updater.update_package()
    assert error.value.returncode == 1
    assert capsys.readouterr().out == ""
    assert common.call_count == 1
