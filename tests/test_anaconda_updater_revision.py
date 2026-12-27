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
@pytest.mark.parametrize("language, message", [
    (None, "Official revision verified"), ("pt", "Revisão oficial verificada"),
])
def test_vcs_success_identifies_official_revision(common, monkeypatch, capsys, needs_update, language, message):
    if language is None:
        monkeypatch.delenv("ANACONDA_LANG", raising=False)
        monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    else:
        monkeypatch.setenv("ANACONDA_LANG", language)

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
    assert f"{message}: {OFFICIAL}" in output.out.splitlines()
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

    def merge(command, *, cwd, whole, **_):
        assert command[0] == "git" and command[-5:] == ["merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", OFFICIAL] and cwd == checkout and whole
    monkeypatch.setattr(updater, "_apart", merge)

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


def _remote(monkeypatch, **heads):
    asked = []

    def git(executable, cwd, env, *args, allow_failure=False):
        asked.append(args)
        rows = "".join(f"{commit}\trefs/heads/{name}\n" for name, commit in heads.items() if f"refs/heads/{name}" in args)
        return SimpleNamespace(stdout=rows, returncode=0)

    monkeypatch.setattr(updater, "_git", git)
    return asked


@pytest.mark.parametrize("channel, heads, expected, branch", [
    ("stable", {"main": LOCAL, "stable": OFFICIAL}, OFFICIAL, "stable"),
    ("stable", {"main": OFFICIAL}, OFFICIAL, "main"),
    ("main", {"main": OFFICIAL, "stable": LOCAL}, OFFICIAL, "main"),
])
def test_update_follows_stable_and_falls_back_to_main_until_it_exists(
        monkeypatch, tmp_path, capsys, channel, heads, expected, branch):
    asked = _remote(monkeypatch, **heads)
    assert updater._upstream("git", tmp_path, {}, channel) == expected
    assert capsys.readouterr().out == f"Canal de atualização: {branch}\n"
    (args,) = asked
    assert args[:4] == ("ls-remote", "--exit-code", "--refs", updater.OFFICIAL_REPOSITORY)


@pytest.mark.parametrize("heads", [{}, {"stable": OFFICIAL}, {"main": OFFICIAL, "stable": "z" * 40}, {"main": "short"}])
def test_an_unexpected_answer_never_selects_a_revision(monkeypatch, tmp_path, heads):
    _remote(monkeypatch, **heads)
    with pytest.raises(updater.UpdateError, match="revisão oficial"):
        updater._upstream("git", tmp_path, {})


@pytest.mark.parametrize("branch", ["main", "stable"])
@pytest.mark.parametrize("length", [39, 40, 41, 63, 64, 65])
def test_only_complete_git_object_ids_can_identify_update_revisions(monkeypatch, tmp_path, branch, length):
    commit = "a" * length
    _remote(monkeypatch, **{"main": LOCAL, branch: commit})
    if length in (40, 64):
        assert updater._upstream("git", tmp_path, {}) == commit
    else:
        with pytest.raises(updater.UpdateError, match="revisão oficial"):
            updater._upstream("git", tmp_path, {})


def test_an_unknown_channel_is_refused_before_any_work(monkeypatch):
    monkeypatch.setattr(updater, "_distribution", Mock(side_effect=AssertionError("started")))
    with pytest.raises(updater.UpdateError, match="anaconda update main"):
        updater.update_package("beta")


@pytest.mark.parametrize("words, channel", [(["update"], ()), (["update", "main"], ("main",)), (["/UPDATE", "Main"], ("main",))])
def test_the_command_line_chooses_the_channel(monkeypatch, words, channel):
    from anaconda_harness import launcher

    update = Mock(return_value=0)
    monkeypatch.setattr(updater, "update_package", update)
    monkeypatch.setattr("sys.argv", ["anaconda", *words])
    assert launcher.main() == 0
    update.assert_called_once_with(*channel)


@pytest.mark.parametrize("line", ["/update main", "anaconda update main", "update main"])
def test_the_console_chooses_the_channel(monkeypatch, tmp_path, line):
    from anaconda_harness import terminal

    update = Mock(return_value=0)
    monkeypatch.setattr(updater, "update_package", update)
    monkeypatch.chdir(tmp_path)
    assert terminal.Session().execute(line) is False
    update.assert_called_once_with("main")


def test_the_console_refuses_another_channel(monkeypatch, tmp_path):
    from anaconda_harness import terminal

    monkeypatch.setattr(updater, "update_package", Mock(side_effect=AssertionError("started")))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="anaconda update main"):
        terminal.Session().execute("/update beta")
