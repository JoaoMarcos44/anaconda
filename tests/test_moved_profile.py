"""The local history continues after the project folder was moved, renamed or copied, and only with the person's yes."""
import ntpath
import os
import shutil

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import cli, console_ui, inspection, ledger, moved_profile, policy, session_state, workflow
from anaconda_harness.experiment_data import fixture_repository

FILES = {"src/a.py": "def a():\n    return 1\n"}


def report(repo):
    return {"repository": str(repo.resolve()), "commit": "a" * 40, "scope": ".", "model": "m", "coverage": {"digests": {"src/a.py": "a" * 64}},
            "findings": [{"path": "src/a.py", "line": 2, "quote": "return 1", "observation": "x", "recommendation": "y"}]}


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "antigo"
    fixture_repository(repo, FILES, "base")
    profile = repo / ".anaconda"
    saved = ledger.save(profile, report(repo))
    session_state.checkpoint(profile, repo, ".", "gpt-6.2-astra", 32000)
    policy.set_policy(profile, repo, [], ["segredo/*"], True)
    return repo, saved


def moved(repo, to):
    shutil.move(repo, to)
    return to, to / ".anaconda"


def test_the_history_the_policy_and_the_session_follow_the_project(tmp_path, project):
    old, saved = project
    new, profile = moved(old, tmp_path / "novo nome")
    for action in (lambda: policy.policy_for(profile, new), lambda: inspection.history(profile, new), lambda: session_state._read(profile, new)):
        with pytest.raises(LedgerError, match="foi criado em outra pasta") as error:
            action()
        assert error.value.code == "profile_mismatch"
    came = moved_profile.origin(profile)
    assert came.base == str(old.resolve())
    assert moved_profile.adopt(profile, came) == {os.path.normcase(str(old.resolve())): os.path.normcase(str(new.resolve()))}
    assert moved_profile.origin(profile) is None and policy.policy_for(profile, new).deny == ("segredo/*",)
    assert [row["audit_id"] for row in inspection.history(profile, new)] == [saved["audit_id"]]
    assert inspection.repository_report(profile, new, saved["audit_id"], directory=new) == saved  # the sealed report keeps the old path
    finding = saved["findings"][0]["finding_id"]
    assert workflow.resolve_finding_id(profile, finding[8:16], repository=new) == finding and workflow.status(profile, finding, repository=new)["state"] == "HYPOTHESIS"
    assert workflow.prior_coverage(profile, str(new)) == {"src/a.py": "a" * 64} and session_state._read(profile, new)["model"] == "gpt-6.2-astra"
    other = tmp_path / "outro"
    fixture_repository(other, FILES, "base")
    assert inspection.history(profile, other) == []
    with pytest.raises(ValueError, match="repositório"):
        inspection.repository_report(profile, other, saved["audit_id"], directory=other)


def test_a_second_move_keeps_the_first_reports(tmp_path, project):
    old, saved = project
    for name in ("segundo", "terceiro"):
        old, profile = moved(old, tmp_path / name)
        moved_profile.adopt(profile, moved_profile.origin(profile))
        ledger.save(profile, report(old))
    listed = [row["audit_id"] for row in inspection.history(profile, old)]
    assert len(listed) == 3 and listed[-1] == saved["audit_id"] and policy.policy_for(profile, old).deny == ("segredo/*",)


def test_a_copy_on_the_same_computer_does_not_change_the_original(tmp_path, project):
    old, _ = project
    copy = tmp_path / "copia"
    shutil.copytree(old, copy)
    moved_profile.adopt(copy / ".anaconda", moved_profile.origin(copy / ".anaconda"))
    policy.set_policy(copy / ".anaconda", copy, [], [], False)
    assert policy.policy_for(old / ".anaconda", old).deny == ("segredo/*",) and moved_profile.origin(old / ".anaconda") is None


def test_a_history_inside_a_folder_of_the_project_or_above_it(tmp_path):
    repo = tmp_path / "antigo"
    fixture_repository(repo, FILES, "base")
    for place, target in ((repo / "src" / ".anaconda", "src/.anaconda"), (tmp_path / "pasta" / ".anaconda", None)):
        if target is None:
            os.mkdir(tmp_path / "pasta")
            repo, _ = moved(tmp_path / "novo", tmp_path / "pasta" / "loja")
        ledger.save(place, report(repo))
        policy.set_policy(place, repo, [], ["x/*"], True)
        if target:
            new, _ = moved(repo, tmp_path / "novo")
            profile = new / target
        else:
            pasta, profile = moved(tmp_path / "pasta", tmp_path / "pasta nova")
            new = pasta / "loja"
        came = moved_profile.origin(profile)
        assert came.base and moved_profile.adopt(profile, came)
        assert policy.policy_for(profile, new).deny == ("x/*",) and len(inspection.history(profile, new)) == 1


def test_a_history_without_the_name_of_the_project_says_that_the_policy_needs_a_look(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "antigo"
    fixture_repository(repo, FILES, "base")
    with ledger.conversation_receipt(repo / ".anaconda", provider="codex", model="m", commit=None, selection_id=None):
        pass
    new, profile = moved(repo, tmp_path / "novo")
    assert moved_profile.origin(profile) == moved_profile.Origin("", ())
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    moved_profile.offer(profile)
    out = capsys.readouterr().out
    assert "Pasta anterior" not in out and "Confira em /politica" in out and len(ledger.recent_attempts(profile)) == 1


def test_only_a_yes_changes_anything(tmp_path, project, monkeypatch, capsys):
    old, _ = project
    new, profile = moved(old, tmp_path / "novo")
    before = (profile / "review-ledger.sqlite3").read_bytes()
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: False)
    moved_profile.offer(profile)
    out = capsys.readouterr().out
    assert str(old) in out.replace("\n", "") and "Nada mudou" in out and (profile / "review-ledger.sqlite3").read_bytes() == before
    monkeypatch.chdir(new)
    assert cli.main(["historico", "--repo", str(new), "--ledger-dir", str(profile)]) == 1  # a script is never asked, and never adopts
    assert "responda sim" in capsys.readouterr().err and moved_profile.origin(profile) is not None


def test_nothing_is_asked_about_a_normal_missing_or_damaged_history(tmp_path, project, monkeypatch):
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: pytest.fail("asked"))
    repo, _ = project
    broken = tmp_path / "quebrado"
    broken.mkdir()
    (broken / "review-ledger.sqlite3").write_bytes(b"SQLite format 3\0" + b"x" * 4000)
    for profile in (repo / ".anaconda", tmp_path / "ausente", broken):
        moved_profile.offer(profile)


def test_a_history_in_use_changes_nothing(tmp_path, project, monkeypatch, capsys):
    import sqlite3
    old, _ = project
    _, profile = moved(old, tmp_path / "novo")
    holder = sqlite3.connect(profile / "review-ledger.sqlite3", isolation_level=None)
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: holder.execute("BEGIN IMMEDIATE") or True)
    real = sqlite3.connect
    monkeypatch.setattr(moved_profile.sqlite3, "connect", lambda *args, **options: real(*args, **{**options, "timeout": 0.05}))
    moved_profile.offer(profile)
    holder.close()
    assert "Nada mudou" in capsys.readouterr().out and moved_profile.origin(profile) is not None


@pytest.mark.parametrize("path, base, expected", [
    ("C:\\projetos\\loja", "C:\\projetos\\loja", "/aqui"), ("c:\\projetos\\loja", "C:\\Projetos\\Loja", "/aqui"), ("C:\\projetos\\loja\\sub\\Um", "C:\\projetos\\loja", "/aqui/sub/Um"),
    ("C:\\projetos", "C:\\projetos\\loja", "/"), ("D:\\outra", "C:\\projetos\\loja", ""), ("C:\\projetos\\lojaria", "C:\\projetos\\loja", ""),
    ("/a/loja", "/a/loja", "/aqui"), ("/a/loja/b", "/a/loja", "/aqui/b"), ("/a", "/a/loja", "/"), ("/a/outra", "/a/loja", "")])
def test_the_new_place_of_each_project(path, base, expected):
    assert moved_profile._destination(path, base, "/aqui").replace("\\", "/") == expected
    assert moved_profile._flavor(path) is (ntpath if ":" in path else moved_profile.posixpath)


def test_an_altered_list_of_moves_is_ignored(tmp_path, project):
    old, _ = project
    new, profile = moved(old, tmp_path / "novo")
    moved_profile.adopt(profile, moved_profile.origin(profile))
    store = ledger._store(profile)
    for value in ("{", "[]", "3"):
        with store.connect() as conn, store.transaction(conn):
            conn.execute("UPDATE ledger_meta SET value=? WHERE key=?", (value, moved_profile._MOVES))
        assert moved_profile.moves_of(profile) == {} and inspection.history(profile, new) == []


def _private_name():
    from uuid import uuid4
    return "gh" + "p_" + "Yx34" + uuid4().hex


def _check_private_move(profile, *markers):
    files = [entry.read_bytes() for entry in profile.rglob("*") if entry.is_file()]
    assert files
    moves = moved_profile.moves_of(profile)
    for name in markers:
        assert all(name.lower().encode() not in contents.lower() for contents in files)
        assert name.casefold() not in str(moves).casefold()


@pytest.mark.parametrize("destination", ["public", "protected"])
def test_adopting_two_moves_protects_the_destination_and_preserves_history(
    tmp_path, project, monkeypatch, capsys, destination,
):
    from anaconda_harness import terminal

    repo, saved = project
    hidden, first, second = _private_name(), _private_name(), _private_name()
    final = second if destination == "protected" else "loja"
    expected = policy.set_policy(repo / ".anaconda", repo, ["src"], ["src/" + hidden], False)
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    for name in (first, final):
        repo, profile = moved(repo, tmp_path / name)
        moved_profile.offer(profile)
        terminal.Session(repo=repo, data_dir=profile).execute("/politica")
        out, err = capsys.readouterr()
        assert not err and all(marker.casefold() not in out.casefold() for marker in (first, second, hidden))
        assert "Envio permitido: não" in out and "[caminho oculto]" in out
        assert moved_profile.origin(profile) is None
        restored = policy.policy_for(profile, repo)
        assert restored == expected and not restored.includes("src/" + hidden + "/module.py")
        assert restored.includes("src/a.py") and not restored.includes("src2/a.py")
        assert inspection.repository_report(profile, repo, saved["audit_id"], directory=repo) == saved
        assert [row["audit_id"] for row in inspection.history(profile, repo)] == [saved["audit_id"]]
        assert inspection.history(profile, tmp_path / "other") == []
        finding = saved["findings"][0]["finding_id"]
        assert workflow.resolve_finding_id(profile, finding[8:16], repository=repo) == finding
        assert workflow.status(profile, finding, repository=repo)["state"] == "HYPOTHESIS"
        assert workflow.prior_coverage(profile, str(repo)) == {"src/a.py": "a" * 64}
        assert workflow.prior_git_blobs(profile, str(repo), ["src/a.py"]) == {"src/a.py": None}
        assert session_state._read(profile, repo)["model"] == "gpt-6.2-astra"
        _check_private_move(profile, first, second, hidden)


@pytest.mark.parametrize("private_destination", [False, True])
def test_adoption_with_conflicting_policy_preserves_both_choices_and_the_profile(
    tmp_path, project, monkeypatch, capsys, private_destination,
):
    repo, _ = project
    destination = tmp_path / (_private_name() if private_destination else "nova")
    profile = repo / ".anaconda"
    source = policy.set_policy(profile, repo, ["src"], [], True)
    other = policy.set_policy(profile, destination, ["docs"], [], False)
    _, profile = moved(repo, destination)
    before = (profile / "review-ledger.sqlite3").read_bytes()
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    moved_profile.offer(profile)
    out, err = capsys.readouterr()
    assert not err and "Nada mudou" in out and "O histórico agora" not in out
    assert (profile / "review-ledger.sqlite3").read_bytes() == before
    assert moved_profile.origin(profile) is not None
    repo, profile = moved(destination, repo)
    assert policy.policy_for(profile, repo) == source
    assert policy.policy_for(profile, destination) == other


@pytest.mark.parametrize("other_policy", [False, True])
def test_a_hidden_source_requires_an_unambiguous_choice_before_moving(
    tmp_path, capsys, monkeypatch, other_policy,
):
    from contextlib import chdir
    import json

    monkeypatch.setenv("ANACONDA_LANG", "en")
    old_name, new_name, private_rule = _private_name(), _private_name(), _private_name()
    repo = tmp_path / old_name
    fixture_repository(repo, FILES, "base")
    profile, destination = repo / ".anaconda", tmp_path / new_name
    base = ["--repo", ".", "--ledger-dir", ".anaconda", "--authorized"]
    with chdir(repo):
        assert cli.main([*base, "--set-policy", "--allow-path", "src", "--deny-path",
                         "src/" + private_rule, "--send-mode", "deny"]) == 0
    out, err = capsys.readouterr()
    expected = json.loads(out)
    assert not err and expected["repository"] == "[caminho oculto]"
    assert expected["policy"] == {"configured": True, "allow_send": False,
                                  "allow": ["src"], "deny": ["[caminho oculto]"]}
    if other_policy:
        policy.set_policy(profile, destination, ["docs"], [], True)
    before = (profile / "review-ledger.sqlite3").read_bytes()
    repo, profile = moved(repo, destination)
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    moved_profile.offer(profile)
    out, err = capsys.readouterr()
    assert not err and all(name.casefold() not in out.casefold() for name in (old_name, new_name, private_rule))
    if other_policy:
        assert "Nothing changed" in out and (profile / "review-ledger.sqlite3").read_bytes() == before
        assert moved_profile.origin(profile) is not None
        return
    assert "The history now belongs to this folder" in out
    with chdir(repo):
        assert cli.main([*base, "--policy"]) == 0
    out, err = capsys.readouterr()
    assert not err and json.loads(out) == expected
    restored = policy.policy_for(profile, repo)
    assert restored.includes("src/a.py") and not restored.includes("src/" + private_rule + "/b.py")
    _check_private_move(profile, old_name, new_name, private_rule)


def test_an_investigation_alone_identifies_the_original_project_without_rewriting_the_case(tmp_path):
    from anaconda_harness import investigations

    def saved_case(profile):
        with ledger._store(profile).connect() as conn:
            return tuple(conn.execute("SELECT repository, state_json FROM anaconda_investigations").fetchone())

    repo = tmp_path / "loja"
    fixture_repository(repo, FILES, "base")
    profile = repo / ".anaconda"
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="Verify sum", contract="Sum")
    original = case["repository"]
    initial = saved_case(profile)
    assert initial[0] == original
    hidden = _private_name()
    for name in (hidden, "loja nova"):
        repo, profile = moved(repo, tmp_path / name)
        came = moved_profile.origin(profile)
        assert len(came.repositories) == 1
        assert moved_profile.adopt(profile, came)
        assert moved_profile.moves_of(profile)[original] == policy.repository_key(str(repo.resolve()))
        assert saved_case(profile) == initial
        _check_private_move(profile, hidden)


def test_a_public_sibling_cannot_identify_the_relative_position_of_a_hidden_project(
    tmp_path, capsys, monkeypatch,
):
    base, destination = tmp_path / "origem", tmp_path / "destino"
    base.mkdir()
    private_name = _private_name()
    public, private, profile = base / "loja", base / private_name, base / ".anaconda"
    for repo in (public, private):
        fixture_repository(repo, FILES, "base")
    ledger.save(profile, report(public))
    visible = policy.set_policy(profile, public, ["src"], [], True)
    hidden = policy.set_policy(profile, private, ["src"], ["src/a.py"], False)
    before = (profile / "review-ledger.sqlite3").read_bytes()
    _, profile = moved(base, destination)
    came = moved_profile.origin(profile)
    assert os.path.normcase(came.base) == os.path.normcase(str(base.resolve()))
    assert any(key.startswith("sha256:") for key in came.repositories)
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    moved_profile.offer(profile)
    out, err = capsys.readouterr()
    assert not err and "Nada mudou" in out and "O histórico agora" not in out
    assert private_name.casefold() not in out.casefold()
    assert (profile / "review-ledger.sqlite3").read_bytes() == before
    assert moved_profile.origin(profile) == came
    _, profile = moved(destination, base)
    assert policy.policy_for(profile, public) == visible
    assert policy.policy_for(profile, private) == hidden
    _check_private_move(profile, private_name)
