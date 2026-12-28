"""Move one profile without redirecting stored reports or policies to a different project."""
from contextlib import closing
import json
import ntpath
from pathlib import Path
import shutil
import sqlite3

import pytest

from anaconda_harness import cli, console_ui, inspection, ledger, ledger_schema, moved_profile, policy, session_state
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.integrity import seal
from anaconda_harness.ledger_store import WINDOWS_FOLDER, profile_key, windows_folder_key


FILES = {"src/item.py": "count = 5\n", "docs/notes.txt": "Count\n"}
DB = "review-ledger.sqlite3"


def _record(profile, root):
    return ledger.save(profile, {"repository": str(root), "model": "fixture", "scope": "src",
                                 "commit": "a" * 40, "findings": []})


def _adopted(tmp_path):
    source = tmp_path / "origem"
    fixture_repository(source, FILES, "base")
    profile = source / ".anaconda"
    stored = policy.set_policy(profile, source, ["src"], [], False)
    session_state.checkpoint(profile, source, "src", "fixture", 4096, objective="Ver o total", use_sources=False)
    saved = _record(profile, source)
    new = source.rename(tmp_path / "atual")
    profile = new / ".anaconda"
    moved_profile.adopt(profile, moved_profile.origin(profile))
    return source, new, profile, stored, saved


@pytest.mark.parametrize("operation", ["history", "report"])
def test_reopening_does_not_resolve_the_former_name_again(tmp_path, monkeypatch, operation):
    source, new, profile, stored, saved = _adopted(tmp_path)
    other = tmp_path / "outra"
    fixture_repository(other, FILES, "base")
    other_saved = _record(profile, other)
    before = (profile / DB).read_bytes()
    # Model a redirected directory also on Windows, where symlink privileges are optional.
    original = Path.resolve
    original_name = original(source)

    def resolve(path, *args, **kwargs):
        return original(other) if path == original_name else original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    if operation == "history":
        for root, expected in ((other, other_saved), (source, other_saved), (new, saved)):
            assert [item["audit_id"] for item in inspection.history(profile, root)] == [expected["audit_id"]]
    else:
        for root in (other, source):
            with pytest.raises(ValueError, match="repositório"):
                inspection.repository_report(profile, root, saved["audit_id"])
        assert inspection.repository_report(profile, new, saved["audit_id"]) == saved
        assert inspection.repository_report(profile, source, other_saved["audit_id"]) == other_saved
    assert policy.policy_for(profile, new) == stored
    assert session_state.resume(profile, new)["objective"] == "Ver o total"
    assert (profile / DB).read_bytes() == before


@pytest.mark.parametrize("operation", ["policy", "set-policy", "checkpoint", "record"])
@pytest.mark.parametrize("lang", ["pt", "en"])
def test_reuse_of_a_former_name_cannot_mix_profiles(tmp_path, monkeypatch, capsys, operation, lang):
    source, new, profile, stored, saved = _adopted(tmp_path)
    fixture_repository(source, FILES, "base")
    monkeypatch.setenv("ANACONDA_LANG", lang)
    db = profile / DB
    before = db.read_bytes()
    args = ["--repo", str(source), "--ledger-dir", str(profile), "--authorized"]
    if operation == "record":
        with pytest.raises(ValueError):
            _record(profile, source)
    else:
        action = {"policy": ["--policy"], "set-policy": ["--set-policy", "--allow-path", ".", "--send-mode", "allow"],
                  "checkpoint": ["checkpoint", "--scope", "src"]}[operation]
        assert cli.main([*args, *action]) == 1
        out, err = capsys.readouterr()
        assert not out and ("outro perfil" if lang == "pt" else "separate profile") in err
    assert db.read_bytes() == before
    assert inspection.history(profile, source) == []
    assert [item["audit_id"] for item in inspection.history(profile, new)] == [saved["audit_id"]]
    assert policy.policy_for(profile, new) == stored
    # The old location still works with an independent profile.
    independent = source / ".anaconda"
    second = _record(independent, source)
    assert inspection.repository_report(independent, source, second["audit_id"]) == second
    assert not policy.policy_for(independent, source).configured
    assert db.read_bytes() == before


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_an_external_profile_cannot_reassign_one_project_to_an_unrelated_one(tmp_path, monkeypatch, capsys, lang):
    one, two = tmp_path / "um", tmp_path / "dois"
    fixture_repository(one, FILES, "base")
    shutil.copytree(one, two)
    profile = tmp_path / "arquivo" / ".anaconda"
    stored = policy.set_policy(profile, one, ["src"], [], False)
    saved = _record(profile, one)
    session_state.checkpoint(profile, one, "src", "fixture", 8192, objective="Acompanhar o primeiro")
    before = (profile / DB).read_bytes()
    other = profile.rename(two / ".anaconda")
    assert moved_profile.origin(other).base == ""
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    monkeypatch.setenv("ANACONDA_LANG", lang)
    moved_profile.offer(other)
    out, err = capsys.readouterr()
    assert not err and ("Nada mudou" if lang == "pt" else "Nothing changed") in out
    assert ("destino" if lang == "pt" else "destination") in out
    assert (other / DB).read_bytes() == before
    other.rename(profile)
    assert policy.policy_for(profile, one) == stored and not policy.policy_for(profile, two).configured
    assert session_state.resume(profile, one)["objective"] == "Acompanhar o primeiro"
    assert inspection.history(profile, two) == []
    assert inspection.repository_report(profile, one, saved["audit_id"]) == saved


@pytest.mark.parametrize("original_name", [".anaconda", "custom"])
def test_renaming_the_profile_inside_the_same_project_preserves_settings(tmp_path, original_name):
    repo = tmp_path / "loja"
    fixture_repository(repo, FILES, "base")
    profile = repo / original_name
    choice = policy.set_policy(profile, repo, ["src"], [], False)
    saved = _record(profile, repo)
    profile = profile.rename(repo / "perfil renomeado")
    moved_profile.adopt(profile, moved_profile.origin(profile))
    assert policy.policy_for(profile, repo) == choice
    assert inspection.repository_report(profile, repo, saved["audit_id"]) == saved


def _windows_history(profile, origin, folders, *, normalized_only=False):
    """Write portable sealed rows with Windows repository spellings into a fresh synthetic profile."""
    store = ledger._store(profile)
    previous = ntpath.join(origin, profile.name)
    owner = profile_key(previous)
    reports = {}
    with store.connect() as conn, store.transaction(conn):
        ledger_schema.migrate(conn, "policy")
        ledger_schema.migrate(conn, "audits")
        for pos, label in enumerate(folders):
            canonical = ntpath.join(origin, label) if label else origin
            normalized = ntpath.normcase(canonical)
            conn.execute("INSERT INTO anaconda_scope_policy VALUES (?, ?, ?, ?)",
                         (normalized, '["src"]', json.dumps(["src/" + str(pos)]), pos % 2))
            aid = "audit_" + format(pos, "032x")
            report = {"repository": normalized if normalized_only else canonical, "model": "fixture",
                      "scope": "src", "commit": "a" * 40}
            report["evidence_seal"] = seal({**report, "audit_id": aid, "findings": []})
            conn.execute("INSERT INTO anaconda_audits VALUES (?, ?)", (aid, json.dumps(report)))
            conn.execute("INSERT INTO anaconda_audit_seals VALUES (?, ?)", (aid, report["evidence_seal"]["root"]))
            reports[label] = {**report, "audit_id": aid, "findings": []}
    # Keep the donor's metadata even when this fixture runs on Windows.
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE ledger_meta SET value=? WHERE key='profile_key'", (owner,))
        conn.execute("INSERT OR REPLACE INTO ledger_meta VALUES (?, ?)", (WINDOWS_FOLDER, windows_folder_key(owner, previous)))
    return reports


@pytest.mark.parametrize("origin", [r"C:\Trabalho\Café", r"D:\aÇão\Lojas"])
@pytest.mark.parametrize("folders", [("",), ("Café", "Norte")], ids=["root", "projects"])
@pytest.mark.parametrize("normalized_only", [False, True])
def test_a_profile_created_on_windows_keeps_its_policy_and_history_together(tmp_path, origin, folders, normalized_only):
    parent = tmp_path / "grupo"
    if folders[0]:
        parent.mkdir()
    for label in folders:
        fixture_repository(parent / label, FILES, "base")
    profile = parent / ".anaconda"
    reports = _windows_history(profile, origin, folders, normalized_only=normalized_only)
    for current in (parent, tmp_path / "segundo grupo"):
        if current != parent:
            parent.rename(current)
        profile = current / ".anaconda"
        before = (profile / DB).read_bytes()
        came = moved_profile.origin(profile)
        assert came and came.base and (profile / DB).read_bytes() == before
        moved_profile.adopt(profile, came)
        assert moved_profile.origin(profile) is None
        for pos, label in enumerate(folders):
            root = current / label
            expected = reports[label]
            decision = policy.policy_for(profile, root)
            assert decision.configured and decision.allow_send == bool(pos % 2)
            assert decision.allow == ("src",) and decision.deny == ("src/" + str(pos),)
            assert [row["audit_id"] for row in inspection.history(profile, root)] == [expected["audit_id"]]
            assert inspection.repository_report(profile, root, expected["audit_id"]) == expected
            assert ledger.load(profile, expected["audit_id"]) == expected


@pytest.mark.parametrize("path,base,expected", [
    ("/work/box\\/child", "/work/box\\", "/new/child"),
    ("/work/box/neighbor", "/work/box\\", ""),
    ("/work/Box/child", "/work/box", ""),
    (r"C:\mix\İtem", r"c:\MIX", "/new/İtem"),
    (r"C:\mix\İtem\alt", r"c:\MIX\İtem", "/new/alt"),
    (r"D:\mix\new", r"C:\mix", ""),
])
def test_relative_positions_respect_the_original_platform(path, base, expected):
    assert moved_profile._destination(path, base, "/new").replace("\\", "/") == expected


def test_independent_projects_keep_distinct_settings_after_two_moves(tmp_path):
    group = tmp_path / "origem"
    group.mkdir()
    profile = group / ".anaconda"
    # Case sensitivity is a property of the volume, including on macOS.
    alias = tmp_path / "ORIGEM"
    labels = ("Loja", "Lojas") if alias.exists() and alias.samefile(group) else ("Loja", "loja")
    expected = {}
    for pos, label in enumerate(labels):
        root = group / label
        fixture_repository(root, FILES, "base")
        expected[label] = policy.set_policy(profile, root, ["src"], ["src/" + str(pos)], bool(pos)), _record(profile, root)
        session_state.checkpoint(profile, root, "src", "fixture", 1024 * (pos + 1), objective=label,
                                 include_config=bool(pos), use_sources=bool(pos), sources_declined=not pos)
    for name in ("pasta nova", "origem"):
        group = group.rename(tmp_path / name)
        assert not (group / labels[0]).samefile(group / labels[1])
        profile = group / ".anaconda"
        moved_profile.adopt(profile, moved_profile.origin(profile))
        before = (profile / DB).read_bytes()
        for pos, label in enumerate(labels):
            root = group / label
            choice, report = expected[label]
            assert policy.policy_for(profile, root) == choice
            state = session_state.resume(profile, root)
            assert (state["objective"], state["budget_tokens"]) == (label, 1024 * (pos + 1))
            assert state.get("include_config", False) is bool(pos)
            assert state["use_sources"] is bool(pos) and state.get("sources_declined", False) is (not pos)
            assert [item["audit_id"] for item in inspection.history(profile, root)] == [report["audit_id"]]
            assert inspection.repository_report(profile, root, report["audit_id"]) == report
        assert (profile / DB).read_bytes() == before


def test_import_uses_a_unique_folder_or_leaves_the_whole_profile_untouched(tmp_path, monkeypatch, capsys):
    parent = tmp_path / "grupo"
    parent.mkdir()
    actual, lower = parent / "Norte", parent / "norte"
    fixture_repository(actual, FILES, "base")
    if not lower.exists():
        fixture_repository(lower, FILES, "base")
    profile = parent / ".anaconda"
    reports = _windows_history(profile, r"C:\origem", ("norte",), normalized_only=True)
    before = (profile / DB).read_bytes()
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    moved_profile.offer(profile)
    out, err = capsys.readouterr()
    assert not err
    if actual.samefile(lower):
        assert "O histórico agora" in out
        assert not policy.policy_for(profile, actual).allow_send
        assert inspection.repository_report(profile, actual, reports["norte"]["audit_id"]) == reports["norte"]
    else:
        assert "Nada mudou" in out and "O histórico agora" not in out
        assert moved_profile.origin(profile) is not None
        assert (profile / DB).read_bytes() == before
