"""Scope policies are literal, profile-local, and bound to a repository root."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from anaconda_harness import policy as policy_module
from anaconda_harness.ledger import _store
from anaconda_harness.policy import ScopePolicy, policy_for, set_policy
from review_ledger.models import LedgerError


def test_policy_git_processes_use_the_selected_absolute_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    executable = str(tmp_path / "trusted" / "git.exe")
    calls = []

    class SeenCommand(Exception):
        pass

    def process(command, **kwargs):
        calls.append(command)
        raise SeenCommand

    monkeypatch.setattr(policy_module, "_git_executable", lambda repo: executable, raising=False)
    monkeypatch.setattr(subprocess, "run", process)
    monkeypatch.setattr(subprocess, "Popen", process)

    with pytest.raises(SeenCommand):
        policy_module._windows_tracked(str(repo), ["ls-files"], "ledger", {})
    store = SimpleNamespace(path=repo / "local-ledger" / "review-ledger.sqlite3")
    with pytest.raises(SeenCommand):
        policy_module._ensure_untracked(store, str(repo))
    assert len(calls) == 2
    assert all(command[0] == executable for command in calls)


def test_missing_policy_is_compatible_and_does_not_create_a_profile(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    repo = tmp_path / "repo"
    repo.mkdir()

    policy = policy_for(profile, repo)

    assert policy.as_dict() == {
        "allow": ["."], "deny": [], "allow_send": True, "configured": False,
    }
    assert policy.includes(".")
    assert policy.includes("src/main.py")
    assert not profile.exists()

    profile.mkdir()
    assert policy_for(profile, repo) == policy
    assert list(profile.iterdir()) == []


def test_existing_ledger_without_policy_table_is_not_configured(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    repo = tmp_path / "repo"
    repo.mkdir()
    with _store(profile).connect() as conn:
        assert conn.execute("SELECT count(*) FROM reviews").fetchone()[0] == 0

    assert policy_for(profile, repo).as_dict() == {
        "allow": ["."], "deny": [], "allow_send": True, "configured": False,
    }
    with _store(profile).connect() as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='anaconda_scope_policy'"
        ).fetchone() is None


def test_query_does_not_recreate_a_database_removed_during_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = tmp_path / "profile"
    repo = tmp_path / "repo"
    repo.mkdir()
    set_policy(profile, repo, ["src"], [], False)
    store = _store(profile)
    connect = sqlite3.connect

    def remove_before_open(*args, **kwargs):
        store.path.unlink()
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", remove_before_open)
    with pytest.raises(LedgerError):
        policy_for(profile, repo)
    assert not store.path.exists()


def test_rules_match_whole_components_and_deny_takes_precedence(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    repo = tmp_path / "repo"
    repo.mkdir()
    policy = set_policy(profile, repo, ["./src//", "doc/*.md"], ["src/private"], False)

    assert policy.as_dict() == {
        "allow": ["src", "doc/*.md"], "deny": ["src/private"],
        "allow_send": False, "configured": True,
    }
    assert policy.includes("src")
    assert policy.includes("./src//public.py")
    assert not policy.includes("src/private")
    assert not policy.includes("src/private/key.py")
    assert not policy.includes("src2/main.py")
    assert policy.includes("doc/*.md")
    assert not policy.includes("doc/readme.md")
    assert not policy.includes(".")
    assert policy_for(profile, repo) == policy


def test_empty_allow_and_root_deny_each_exclude_all_paths(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    repo = tmp_path / "repo"
    repo.mkdir()
    assert not set_policy(profile, repo, [], [], True).includes("src/a.py")
    assert not set_policy(profile, repo, ["."], ["."], True).includes("src/a.py")


def test_as_dict_does_not_expose_mutable_policy_state() -> None:
    policy = ScopePolicy(allow=("src",), deny=("src/private",), allow_send=False, configured=True)
    result = policy.as_dict()
    result["allow"].append(".")
    result["deny"].clear()
    assert policy.includes("src/a.py")
    assert not policy.includes("other.py")
    assert not policy.includes("src/private/a.py")


@pytest.mark.parametrize("path", [
    "", "/etc/file.py", "//host/share", "C:/private", "C:relative", "\\\\host\\share",
    "src\\file.py", "../outside", "src/../outside", "src/file\x00.py", "\ud800",
])
def test_invalid_paths_are_rejected_on_query_and_before_writing(tmp_path: Path, path: str) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    profile = tmp_path / "profile"
    with pytest.raises(ValueError):
        ScopePolicy().includes(path)
    for allow, deny in (([path], []), (["."], [path])):
        with pytest.raises(ValueError):
            set_policy(profile, repo, allow, deny, True)
        assert not profile.exists()


@pytest.mark.parametrize("allow,deny,allow_send", [
    ("src", [], True), (["."], "src", True), ([None], [], True),
    (["."], [], 1), (["."], [], "false"),
])
def test_invalid_policy_types_do_not_create_a_profile(
    tmp_path: Path, allow, deny, allow_send,
) -> None:
    with pytest.raises(ValueError):
        set_policy(tmp_path / "profile", tmp_path / "repo", allow, deny, allow_send)
    assert not (tmp_path / "profile").exists()


def test_policy_is_canonical_per_repository_and_isolated_per_profile(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    other = tmp_path / "other"
    repo.mkdir()
    other.mkdir()
    profile = tmp_path / "profile"
    first = set_policy(profile, repo / ".." / "repo", ["src"], [], False)
    second = set_policy(profile, other, ["docs"], ["docs/private"], True)

    assert policy_for(profile, repo) == first
    assert policy_for(profile, other) == second
    assert not policy_for(tmp_path / "another-profile", repo).configured
    updated = set_policy(profile, repo, ["."], ["private"], True)
    assert policy_for(profile, repo) == updated
    assert policy_for(profile, other) == second


def test_failed_update_rolls_back_the_previous_policy(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    profile = tmp_path / "profile"
    original = set_policy(profile, repo, ["src"], [], False)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("""CREATE TRIGGER fail_scope_update BEFORE UPDATE ON anaconda_scope_policy
            BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")

    with pytest.raises(LedgerError):
        set_policy(profile, repo, ["."], [], True)
    assert policy_for(profile, repo) == original


def test_invalid_stored_rules_are_rejected_without_falling_back_to_defaults(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    profile = tmp_path / "profile"
    set_policy(profile, repo, ["src"], [], False)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_scope_policy SET deny_json = ?", ('["../outside"]',))

    with pytest.raises(ValueError):
        policy_for(profile, repo)


def test_policy_respects_ledger_schema_and_profile_fences(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    profile = tmp_path / "profile"
    set_policy(profile, repo, ["src"], [], False)
    with _store(profile).connect() as conn:
        conn.execute("PRAGMA user_version=6")
    for operation in (
        lambda: policy_for(profile, repo),
        lambda: set_policy(profile, repo, ["."], [], True),
    ):
        with pytest.raises(LedgerError) as error:
            operation()
        assert error.value.code == "schema_too_new"


def test_repository_policy_files_are_never_loaded(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in (".anaconda-policy.json", "anaconda-policy.json", "policy.json"):
        (repo / name).write_text('{"allow": ["."], "allow_send": true}', encoding="utf-8")
    assert not policy_for(tmp_path / "profile", repo).configured


def test_tracked_ledger_cannot_supply_or_update_a_policy(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env)
    profile = repo / "local-ledger"
    set_policy(profile, repo, ["src"], [], False)
    subprocess.run(
        ["git", "-C", str(repo), "add", "-f", "local-ledger/review-ledger.sqlite3"],
        check=True, env=env,
    )

    with pytest.raises(ValueError, match="tracked"):
        policy_for(profile, repo)
    with pytest.raises(ValueError, match="tracked"):
        set_policy(profile, repo, ["."], [], True)


def test_hardlinked_ledger_cannot_supply_or_update_a_policy(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env)
    profile = tmp_path / "profile"
    set_policy(profile, repo, ["src"], [], False)
    os.link(profile / "review-ledger.sqlite3", repo / "tracked.sqlite3")
    subprocess.run(["git", "-C", str(repo), "add", "tracked.sqlite3"], check=True, env=env)

    with pytest.raises(ValueError, match="hard-linked"):
        policy_for(profile, repo)
    with pytest.raises(ValueError, match="hard-linked"):
        set_policy(profile, repo, ["."], [], True)


def test_ledger_tracked_in_head_is_rejected_even_if_removed_from_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env)
    profile = repo / "local-ledger"
    set_policy(profile, repo, ["src"], [], False)
    subprocess.run(["git", "-C", str(repo), "add", "-f", "local-ledger/review-ledger.sqlite3"], check=True, env=env)
    subprocess.run([
        "git", "-C", str(repo), "-c", "user.name=Synthetic Test",
        "-c", "user.email=synthetic@example.invalid", "commit", "-qm", "test ledger",
    ], check=True, env=env)
    subprocess.run([
        "git", "-C", str(repo), "update-index", "--force-remove", "local-ledger/review-ledger.sqlite3",
    ], check=True, env=env)

    with pytest.raises(ValueError, match="tracked"):
        policy_for(profile, repo)
    monkeypatch.setattr(policy_module, "os", SimpleNamespace(name="posix", path=os.path))
    with pytest.raises(ValueError, match="tracked"):
        policy_for(profile, repo)


@pytest.mark.skipif(os.name != "nt", reason="Windows paths are case-insensitive")
@pytest.mark.parametrize("folder,tracked_folder", [("local-ledger", "LOCAL-LEDGER"), ("lédger", "LÉDGER")])
def test_tracked_ledger_name_with_different_case_is_rejected_on_windows(
    tmp_path: Path, folder: str, tracked_folder: str,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env)
    profile = repo / folder
    set_policy(profile, repo, ["src"], [], False)
    oid = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", f"{folder}/review-ledger.sqlite3"],
        check=True, env=env, stdout=subprocess.PIPE,
    ).stdout.decode("ascii").strip()
    subprocess.run([
        "git", "-C", str(repo), "update-index", "--add", "--cacheinfo",
        f"100644,{oid},{tracked_folder}/REVIEW-LEDGER.SQLITE3",
    ], check=True, env=env)

    with pytest.raises(ValueError, match="tracked"):
        policy_for(profile, repo)

    subprocess.run([
        "git", "-C", str(repo), "-c", "user.name=Synthetic Test",
        "-c", "user.email=synthetic@example.invalid", "commit", "-qm", "test ledger",
    ], check=True, env=env)
    subprocess.run([
        "git", "-C", str(repo), "update-index", "--force-remove", f"{tracked_folder}/REVIEW-LEDGER.SQLITE3",
    ], check=True, env=env)
    with pytest.raises(ValueError, match="tracked"):
        policy_for(profile, repo)


@pytest.mark.skipif(os.name != "nt", reason="Windows inventory is bounded")
def test_windows_tracked_inventory_rejects_an_excessive_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env)
    profile = repo / "local-ledger"
    set_policy(profile, repo, ["src"], [], False)
    (repo / "one.py").write_text("one", encoding="utf-8")
    (repo / "two.py").write_text("two", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "one.py", "two.py"], check=True, env=env)
    monkeypatch.setattr(policy_module, "MAX_TREE_ENTRIES", 1)

    with pytest.raises(ValueError, match="could not verify"):
        policy_for(profile, repo)
