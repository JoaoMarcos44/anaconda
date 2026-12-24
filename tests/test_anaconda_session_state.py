"""Operator checkpoints are local, scoped and independent of review execution."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from anaconda_harness import policy, snapshot
from anaconda_harness.ledger import _store
from anaconda_harness.policy import set_policy
from anaconda_harness.session_state import checkpoint, resume
from review_ledger.models import LedgerError


@pytest.fixture
def git_state(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "other").mkdir()
    head = {"commit": "a" * 40, "paths": {"src", "src/a.py", "other"}}
    commands = []

    def run(location, args, env, deadline, data=None):
        commands.append(args)
        if args == ["rev-parse", "--show-toplevel"]:
            if location != repo and not location.is_relative_to(repo):
                raise ValueError("not a Git repository")
            return (str(repo) + "\n").encode("utf-8")
        if args == ["rev-parse", "--verify", "HEAD^{commit}"]:
            return (head["commit"] + "\n").encode("ascii")
        if args[:2] == ["cat-file", "-e"]:
            commit, path = args[2].split(":", 1)
            if commit == head["commit"] and path in head["paths"]:
                return b""
            raise ValueError("scope is absent from HEAD")
        raise AssertionError(f"unexpected Git command: {args}")

    monkeypatch.setattr(snapshot, "_run", run)
    return repo, tmp_path / "profile", head, commands


def test_checkpoint_roundtrip_is_local_and_uses_utc(git_state):
    repo, profile, head, commands = git_state
    stored = checkpoint(profile, repo / ".", "./src//", "fixture-model", 32000,
                        audit_id="audit_example", blue=True, use_sources=False)
    assert stored == {
        "commit": head["commit"], "scope": "src", "model": "fixture-model",
        "budget_tokens": 32000, "audit_id": "audit_example", "updated_at": stored["updated_at"],
        "blue": True, "provider": "codex", "skill": None, "use_sources": False,
    }
    stamp = datetime.fromisoformat(stored["updated_at"])
    assert stamp.utcoffset() == timedelta(0)
    restored = resume(profile, repo)
    assert restored == {**stored, "current_commit": head["commit"], "stale": False}
    assert all(command[0] in {"rev-parse", "cat-file"} for command in commands)
    with _store(profile).connect() as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "anaconda_audits" not in names
    assert "anaconda_findings" not in names


def test_resume_detects_moved_head_and_does_not_overwrite_the_fixed_commit(git_state):
    repo, profile, head, _ = git_state
    saved = checkpoint(profile, repo, "src", "fixture-model", 5000)
    head["commit"] = "b" * 40
    restored = resume(profile, repo)
    assert restored["commit"] == saved["commit"] == "a" * 40
    assert restored["current_commit"] == "b" * 40
    assert restored["stale"] is True
    assert restored["audit_id"] is None
    assert restored["blue"] is False
    assert resume(profile, repo)["commit"] == "a" * 40


def test_resume_missing_profile_does_not_create_directory_or_database(git_state):
    repo, profile, _, _ = git_state
    with pytest.raises(ValueError, match="session|checkpoint"):
        resume(profile, repo)
    assert not profile.exists()
    profile.mkdir()
    with pytest.raises(ValueError, match="session|checkpoint"):
        resume(profile, repo)
    assert list(profile.iterdir()) == []


def test_resume_rechecks_scope_policy_and_absence(git_state):
    repo, profile, head, _ = git_state
    checkpoint(profile, repo, "src", "fixture-model", 5000)
    set_policy(profile, repo, ["other"], [], True)
    with pytest.raises(ValueError, match="policy"):
        resume(profile, repo)
    set_policy(profile, repo, ["src"], [], False)
    assert resume(profile, repo)["scope"] == "src"
    head["paths"].remove("src")
    with pytest.raises(ValueError, match="escopo"):
        resume(profile, repo)


def test_session_does_not_expand_scope_of_nested_repo_argument(git_state):
    repo, profile, _, _ = git_state
    with pytest.raises(ValueError, match="scope|escopo"):
        checkpoint(profile, repo / "other", "src", "fixture-model", 5000)
    assert not profile.exists()
    checkpoint(profile, repo, "src", "fixture-model", 5000)
    with pytest.raises(ValueError, match="scope|escopo"):
        resume(profile, repo / "other")
    assert resume(profile, repo / "src")["scope"] == "src"


@pytest.mark.parametrize("scope,model,budget,audit_id", [
    ("../outside", "model", 1, None), ("src", "", 1, None),
    ("src", "model with spaces", 1, None), ("src", "model", -1, None),
    ("src", "model", True, None), ("src", "model", 2**63, None),
    ("src", "model", 1, ""), ("src", "model", 1, "x" * 129),
    ("missing", "model", 1, None),
])
def test_invalid_checkpoint_does_not_create_storage(git_state, scope, model, budget, audit_id):
    repo, profile, _, _ = git_state
    with pytest.raises(ValueError):
        checkpoint(profile, repo, scope, model, budget, audit_id=audit_id)
    assert not profile.exists()


def test_checkpoint_replaces_only_this_repository_session(git_state):
    repo, profile, head, _ = git_state
    first = checkpoint(profile, repo, "src", "first-model", 100)
    head["commit"] = "c" * 40
    second = checkpoint(profile, repo, "other", "second-model", 200, audit_id="audit_second")
    assert first["commit"] == "a" * 40
    assert resume(profile, repo) == {**second, "current_commit": "c" * 40, "stale": False}
    with _store(profile).connect() as conn:
        assert conn.execute("SELECT count(*) FROM anaconda_session_state").fetchone()[0] == 1


def test_legacy_checkpoint_resumes_and_migrates_on_next_save(git_state):
    repo, profile, _, _ = git_state
    saved = checkpoint(profile, repo, "src", "fixture-model", 100)
    with _store(profile).connect() as conn:
        for column in ("blue", "provider", "skill", "slice_line", "use_sources"):
            conn.execute(f"ALTER TABLE anaconda_session_state DROP COLUMN {column}")
        conn.execute("DROP TABLE anaconda_schema_versions")  # Older releases did not write it.
    assert resume(profile, repo) == {**saved, "blue": False, "use_sources": True, "current_commit": "a" * 40,
                                     "stale": False}
    checkpoint(profile, repo, "src", "another-model", 100, provider="claude-code", skill="evidence-review",
               use_sources=False)
    restored = resume(profile, repo)
    assert restored["use_sources"] is False
    assert (restored["provider"], restored["skill"], restored["blue"]) == ("claude-code", "evidence-review", False)
    with _store(profile).connect() as conn:
        conn.execute("UPDATE anaconda_session_state SET provider='claude'")
    assert resume(profile, repo)["provider"] == "claude"
    with pytest.raises(ValueError, match="retirado"):
        checkpoint(profile, repo, "src", "fixture", 100, provider="claude")


@pytest.mark.parametrize("blue", [None, 0, 1, "true"])
def test_checkpoint_rejects_non_boolean_blue_without_creating_storage(git_state, blue):
    repo, profile, _, _ = git_state
    with pytest.raises(ValueError, match="blue"):
        checkpoint(profile, repo, "src", "fixture-model", 100, blue=blue)
    assert not profile.exists()


@pytest.mark.parametrize("value", [None, 0, 1, "off"])
def test_checkpoint_rejects_non_boolean_source_preference(git_state, value):
    repo, profile, _, _ = git_state
    with pytest.raises(ValueError, match="use_sources"):
        checkpoint(profile, repo, "src", "fixture-model", 100, use_sources=value)
    assert not profile.exists()


def test_resume_rejects_invalid_stored_source_preference(git_state):
    repo, profile, _, _ = git_state
    checkpoint(profile, repo, "src", "fixture-model", 100)
    with _store(profile).connect() as conn:
        conn.execute("UPDATE anaconda_session_state SET use_sources = 2")
    with pytest.raises(ValueError, match="use_sources"):
        resume(profile, repo)


def test_different_repository_has_an_independent_checkpoint(git_state, tmp_path, monkeypatch):
    repo, profile, _, _ = git_state
    other = tmp_path / "second-repo"
    other.mkdir()
    first = checkpoint(profile, repo, "src", "first-model", 100)
    run = snapshot._run

    def both_repos(location, args, env, deadline, data=None):
        if location == other:
            if args == ["rev-parse", "--show-toplevel"]:
                return (str(other) + "\n").encode("utf-8")
            if args == ["rev-parse", "--verify", "HEAD^{commit}"]:
                return b"b" * 40 + b"\n"
        return run(location, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", both_repos)
    with pytest.raises(ValueError, match="session|checkpoint"):
        resume(profile, other)
    second = checkpoint(profile, other, ".", "second-model", 200)
    assert resume(profile, repo)["commit"] == first["commit"]
    assert resume(profile, other)["commit"] == second["commit"]
    with _store(profile).connect() as conn:
        assert conn.execute("SELECT count(*) FROM anaconda_session_state").fetchone()[0] == 2


def test_checkpoint_rechecks_policy_after_acquiring_write_lock(git_state, monkeypatch):
    repo, profile, _, _ = git_state
    saved = checkpoint(profile, repo, "src", "first-model", 100)
    original_policy_for = policy.policy_for
    calls = 0

    def revoke_before_write(data_dir, root):
        nonlocal calls
        current = original_policy_for(data_dir, root)
        calls += 1
        if calls == 1:
            set_policy(profile, repo, ["other"], [], True)
        return current

    with monkeypatch.context() as context:
        context.setattr(policy, "policy_for", revoke_before_write)
        with pytest.raises(ValueError, match="policy"):
            checkpoint(profile, repo, "src", "second-model", 200)
    set_policy(profile, repo, ["src"], [], True)
    assert resume(profile, repo)["model"] == saved["model"]


def test_resume_checks_native_profile_fence(git_state):
    repo, profile, _, _ = git_state
    checkpoint(profile, repo, "src", "fixture-model", 5000)
    with _store(profile).connect() as conn:
        conn.execute("PRAGMA user_version = 6")
    with pytest.raises(LedgerError) as exc:
        resume(profile, repo)
    assert exc.value.code == "schema_too_new"


def test_config_capture_opt_in_round_trips_and_defaults_off(git_state):
    repo, profile, _, _ = git_state
    checkpoint(profile, repo, "src", "fixture-model", 100, include_config=True)
    assert resume(profile, repo)["include_config"] is True
    checkpoint(profile, repo, "src", "fixture-model", 100)
    assert resume(profile, repo).get("include_config", False) is False
