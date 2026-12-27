"""Offline profile lookups must neither migrate a shared history nor create an empty replacement."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest
from review_ledger.models import LedgerError
from review_ledger.storage import SCHEMA_VERSION

from anaconda_harness import cli, inspection, investigations, ledger, moved_profile, policy, session_state, workflow
from anaconda_harness.experiment_data import fixture_repository


DB = "review-ledger.sqlite3"


def _report(root):
    return {"repository": str(root.resolve()), "model": "fixture", "commit": "a" * 40, "scope": ".",
            "findings": [{"path": "item.py", "line": 1, "quote": "count = 5", "observation": "Count",
                          "recommendation": "Check the size."}]}


def _legacy(profile):
    store = ledger._store(profile)
    profile.mkdir()
    with closing(sqlite3.connect(store.path)) as conn, conn:
        for version in range(1, SCHEMA_VERSION):
            store._migration(conn, version)
        conn.execute("INSERT INTO ledger_meta VALUES ('profile_key',?)", (store.profile_key,))
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION - 1}")


@pytest.mark.parametrize("readonly", [True, False])
def test_consulting_a_previous_release_does_not_upgrade_it(tmp_path, monkeypatch, capsys, readonly):
    root, shared = tmp_path / "repo", tmp_path / "memória"
    fixture_repository(root, {"item.py": "count = 5\n"}, "legacy")
    _legacy(shared)
    file = shared / DB
    initial = file.read_bytes()
    with monkeypatch.context() as patch:
        if readonly:
            real = sqlite3.connect

            def read_only(database, **kw):
                if isinstance(database, Path):
                    assert database == file
                    return real(file.as_uri() + "?mode=ro", uri=True, **kw)
                return real(database, **kw)

            patch.setattr(sqlite3, "connect", read_only)
        assert not policy.policy_for(shared, root).configured
        assert file.read_bytes() == initial
        assert cli.main(["--attempts", "--ledger-dir", str(shared)]) == 0
        out, err = capsys.readouterr()
        assert not err and json.loads(out) == {"attempts": []}
        assert file.read_bytes() == initial
        assert inspection.history(shared, root) == [] and ledger.patches(shared) == []
        assert workflow.prior_coverage(shared, str(root)) == {}
        assert investigations.list_for_repo(shared, root) == []
        assert moved_profile.moves_of(shared) == {}
        assert file.read_bytes() == initial and list(shared.iterdir()) == [file]
    stored = ledger.save(shared, _report(root))
    assert ledger.load(shared, stored["audit_id"]) == stored
    with closing(sqlite3.connect(file)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("query", [
    "history", "report", "attempts", "patches", "labels", "finding", "coverage", "blobs", "cases",
    "moves", "policy", "resume",
])
def test_a_profile_removed_between_lookup_and_open_is_never_recreated(tmp_path, monkeypatch, query):
    root, profile = tmp_path / "repo", tmp_path / "memória"
    fixture_repository(root, {"item.py": "count = 5\n"}, "base")
    report = ledger.save(profile, _report(root))
    policy.set_policy(profile, root, ["."], [], False)
    session_state.checkpoint(profile, root, ".", "fixture", 1000)
    fid = report["findings"][0]["finding_id"]
    operations = {
        "history": lambda: inspection.history(profile, root),
        "report": lambda: ledger.load(profile, report["audit_id"]),
        "attempts": lambda: ledger.recent_attempts(profile),
        "patches": lambda: ledger.patches(profile),
        "labels": lambda: ledger.finding_classes(profile, fid),
        "finding": lambda: workflow.status(profile, fid),
        "coverage": lambda: workflow.prior_coverage(profile, str(root)),
        "blobs": lambda: workflow.prior_git_blobs(profile, str(root), ["item.py"]),
        "cases": lambda: investigations.list_for_repo(profile, root),
        "moves": lambda: moved_profile.moves_of(profile),
        "policy": lambda: policy.policy_for(profile, root),
        "resume": lambda: session_state.resume(profile, root),
    }
    get = operations[query]
    expected = get()
    db = profile / DB
    initial = db.read_bytes()
    backup = tmp_path / "reserva.sqlite3"
    real = sqlite3.connect

    def move_file(database, *args, **kwargs):
        if str(database).split("?")[0] in (str(db), db.as_uri()):
            db.rename(backup)
        return real(database, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", move_file)
        with pytest.raises(LedgerError) as error:
            get()
        assert error.value.code == "storage_error"
        assert "abrir" in str(error.value) and "gravado" not in str(error.value)
    assert backup.read_bytes() == initial and not db.exists() and not list(profile.iterdir())
    backup.rename(db)
    assert get() == expected and db.read_bytes() == initial


@pytest.mark.parametrize("query", ["history", "attempts", "report"])
def test_script_query_does_not_write_to_a_moved_default_profile(tmp_path, monkeypatch, capsys, query):
    root = tmp_path / "loja"
    fixture_repository(root, {"item.py": "count = 5\n"}, "base")
    profile = root / ".anaconda"
    saved = ledger.save(profile, _report(root))
    (profile / ".gitignore").unlink()
    old_file = (profile / DB).read_bytes()
    new = root.rename(tmp_path / "loja nova")
    monkeypatch.chdir(new)
    args = {"history": ["history"], "attempts": ["--attempts"], "report": ["--report", saved["audit_id"]]}
    assert cli.main(args[query]) == 1
    out, err = capsys.readouterr()
    assert not out and "responda sim" in err
    moved = new / ".anaconda"
    assert list(moved.iterdir()) == [moved / DB]
    assert (moved / DB).read_bytes() == old_file


@pytest.mark.parametrize("lang", ["en", "pt"])
@pytest.mark.parametrize("action", ["policy", "history", "resume", "attempts"])
def test_a_zero_byte_profile_is_not_a_new_unrestricted_history(tmp_path, monkeypatch, capsys, lang, action):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {"item.py": "count = 5\n"}, "base")
    policy.set_policy(profile, repo, ["."], [], False)
    session_state.checkpoint(profile, repo, ".", "fixture", 1000)
    db = profile / DB
    original = db.read_bytes()
    db.write_bytes(b"")
    monkeypatch.setenv("ANACONDA_LANG", lang)
    where = ["--repo", str(repo)]
    args = {"policy": ["--policy", "--authorized", *where], "history": ["history", *where],
            "resume": ["resume", *where], "attempts": ["--attempts"]}[action]
    assert cli.main([*args, "--ledger-dir", str(profile)]) == 1
    out, err = capsys.readouterr()
    assert not out and ("danificado" if lang == "pt" else "damaged") in err
    assert list(profile.iterdir()) == [db] and db.read_bytes() == b""
    db.write_bytes(original)
    assert not policy.policy_for(profile, repo).allow_send
    assert not session_state.resume(profile, repo)["stale"]
