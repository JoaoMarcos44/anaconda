"""Case-aware checkpoints restore local metadata without starting any work."""
from __future__ import annotations

import subprocess

import pytest

from anaconda_harness import investigations
from anaconda_harness.ledger import _store
from anaconda_harness.policy import set_policy
from anaconda_harness.session_state import checkpoint, resume
from anaconda_harness.terminal import Session


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("value = 1\n", encoding="utf-8")
    git(repo, "add", "src/a.py")
    git(repo, "commit", "-qm", "fixture")
    return repo, tmp_path / "profile"


def case_for(project):
    repo, profile = project
    return investigations.create(profile, repo, "src", authorized=True, hypothesis="h", contract="c")


def test_checkpoint_round_trips_case_and_rejects_scope_expansion(project):
    repo, profile = project
    case = case_for(project)
    saved = checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=case["id"])
    assert saved["investigation_id"] == case["id"]
    restored = resume(profile, repo)
    assert restored["investigation_id"] == case["id"]
    assert restored["investigation_status"] == "active" and restored["investigation_stale"] is False
    with pytest.raises(ValueError, match="scope|escopo"):
        checkpoint(profile, repo, ".", "fixture-model", 100, investigation_id=case["id"])
    with pytest.raises(ValueError, match="authoriz"):
        checkpoint(profile, repo / "src", "src", "fixture-model", 100, investigation_id=case["id"])
    assert resume(profile, repo)["investigation_id"] == case["id"]


def test_legacy_checkpoint_without_case_column_migrates_on_save(project):
    repo, profile = project
    old = checkpoint(profile, repo, "src", "fixture-model", 100)
    with _store(profile).connect() as conn:
        conn.execute("ALTER TABLE anaconda_session_state DROP COLUMN investigation_id")
    assert resume(profile, repo) == {**old, "current_commit": old["commit"], "stale": False}
    case = case_for(project)
    checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=case["id"])
    assert resume(profile, repo)["investigation_id"] == case["id"]
    checkpoint(profile, repo, "src", "fixture-model", 100)
    assert "investigation_id" not in resume(profile, repo)


@pytest.mark.parametrize("drift", ["policy", "commit"])
def test_restored_console_displays_stale_case_without_rebasing_or_starting_review(project, capsys, monkeypatch, drift):
    repo, profile = project
    case = case_for(project)
    iid = case["id"]
    investigations.update(profile, repo, iid,
        {"type": "pause", "stop_reason": "Awaiting checks", "next_action": "Inspect caller"}, request_id="pause")
    session = Session(repo=repo, scope="src", data_dir=profile, model="fixture-model")
    session.investigation_id = iid
    session.execute("/checkpoint")
    original = investigations.get(profile, iid)
    if drift == "policy":
        set_policy(profile, repo, ["src"], [], False)
    else:
        (repo / "src" / "a.py").write_text("value = 2\n", encoding="utf-8")
        git(repo, "add", "src/a.py")
        git(repo, "commit", "-qm", "changed")
    monkeypatch.setattr(Session, "audit", lambda *args, **kwargs: pytest.fail("unexpected audit"))
    monkeypatch.setattr(investigations, "update", lambda *args, **kwargs: pytest.fail("unexpected case update"))
    restored = Session(repo=repo, scope="src", data_dir=profile, model="other-model")
    restored.execute("/retomar")
    output = capsys.readouterr().out.casefold()
    assert restored.investigation_id == iid and restored.model == "fixture-model"
    assert iid.casefold() in output and "paused" in output and "desatualizado" in output
    assert investigations.resume(profile, repo, iid)["stale"] is True
    assert investigations.get(profile, iid)["revisions"] == original["revisions"]


def test_checkpoint_rejects_missing_or_invalid_case_reference(project):
    repo, profile = project
    with pytest.raises(ValueError, match="investigation|case|ID"):
        checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id="investigation_missing")
    case = case_for(project)
    checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=case["id"])
    with _store(profile).connect() as conn:
        conn.execute("UPDATE anaconda_session_state SET investigation_id=?", ("investigation_missing",))
    with pytest.raises(ValueError, match="investigation|case|ID"):
        resume(profile, repo)


def test_case_list_includes_next_action(project):
    repo, profile = project
    case = case_for(project)
    investigations.update(profile, repo, case["id"],
                          {"type": "set", "fields": {"next_action": "Inspect caller"}}, request_id="next")
    assert investigations.list_for_repo(profile, repo)[0]["next_action"] == "Inspect caller"
