"""A shared history must recognize its old folder even when only normalized project names remain."""
from contextlib import closing
import os
import sqlite3

import pytest

from anaconda_harness import console_ui, moved_profile, policy
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger_store import profile_key


def _pair(parent, profile):
    parent.mkdir(exist_ok=True)
    result = {}
    for label, allow in (("Café", False), ("Norte", True)):
        repo = parent / label
        fixture_repository(repo, {"src/items.py": "n = 1\n"}, "example")
        result[label] = policy.set_policy(profile, repo, ["src"], [f"src/{label}"], allow)
    return result


def test_a_shared_profile_with_only_policies_can_move_more_than_once(tmp_path):
    parent = tmp_path / "LojaMista"
    expected = _pair(parent, parent / ".anaconda")
    for name in ("LojaNOVA", "CópiaFinal", "LojaMista"):
        original = parent.resolve()
        parent = parent.rename(tmp_path / name)
        profile = parent / ".anaconda"
        came = moved_profile.origin(profile)
        assert came is not None and os.path.normcase(came.base) == os.path.normcase(str(original))
        result = moved_profile.adopt(profile, came)
        assert result == {os.path.normcase(str(original / n)): os.path.normcase(str(parent.resolve() / n))
                          for n in expected}
        assert moved_profile.origin(profile) is None
        for n, decision in expected.items():
            assert policy.policy_for(profile, parent / n) == decision
        with closing(sqlite3.connect(profile / "review-ledger.sqlite3")) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("SELECT count(*) FROM anaconda_scope_policy").fetchone() == (2,)
            written = dict(conn.execute("SELECT key, value FROM ledger_meta"))
            assert written["profile_key"] == profile_key(str(profile.resolve()))
            assert not any(str(tmp_path).casefold() in value.casefold() for key, value in written.items()
                           if key != "anaconda_moved_from")


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_ambiguous_history_with_an_unknown_origin_cannot_change_owner(tmp_path, monkeypatch, capsys, lang):
    profile = tmp_path / "arquivo" / ".anaconda"
    projects = tmp_path / "lojas"
    choices = _pair(projects, profile)
    destination = profile.rename(projects / "Café" / ".anaconda")
    db = destination / "review-ledger.sqlite3"
    before = db.read_bytes()
    old = moved_profile.origin(destination)
    assert old and old.base == "" and len(old.repositories) == 2
    monkeypatch.setenv("ANACONDA_LANG", lang)
    monkeypatch.setattr(console_ui, "agreed", lambda _: True)
    moved_profile.offer(destination)
    out, err = capsys.readouterr()
    assert not err and ("Nada mudou" if lang == "pt" else "Nothing changed") in out
    assert ("destino" if lang == "pt" else "destination") in out
    assert db.read_bytes() == before
    assert moved_profile.origin(destination) == old
    destination.rename(profile)
    for n, decision in choices.items():
        assert policy.policy_for(profile, projects / n) == decision


@pytest.mark.parametrize("drive", ["C", "X"])
def test_previous_windows_profile_preserves_drive_identity_without_a_read_side_effect(tmp_path, drive):
    """Earlier Windows sessions kept lowercase policy paths and an exact ledger identity."""
    profile = tmp_path / ".anaconda"
    _pair(tmp_path / "real", profile)
    old = drive + r":\work\stores"
    db = profile / "review-ledger.sqlite3"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM ledger_meta WHERE key LIKE 'anaconda_%'")
        conn.execute("UPDATE ledger_meta SET value=? WHERE key='profile_key'", (profile_key(old + r"\.anaconda"),))
        for name, allow in (("south", 0), ("north", 1)):
            conn.execute("UPDATE anaconda_scope_policy SET repository=? WHERE allow_send=?",
                         (old.lower() + "\\" + name, allow))
    before = db.read_bytes()
    came = moved_profile.origin(profile)
    assert came and came.base == old
    assert set(came.repositories) == {old.lower() + "\\" + side for side in ("south", "north")}
    assert db.read_bytes() == before
