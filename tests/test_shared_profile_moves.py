"""Independent projects can share a profile. Relocating one must never replace another."""
from contextlib import closing
import json
import os
import shutil
import sqlite3
from uuid import uuid4

import pytest

from anaconda_harness import cli, console_ui, inspection, ledger, locking, moved_profile, policy, session_state, workflow
from anaconda_harness.experiment_data import fixture_repository


DATABASE = "review-ledger.sqlite3"
FILES = {"src/app.py": "value = 10\n"}
LANGS = ["pt", "en"]


def _report(profile, root, letter="a", *, coverage=True):
    report = {"repository": str(root.resolve()), "scope": "src", "model": "fixture",
              "commit": letter * 40, "findings": []}
    if coverage:
        report["coverage"] = {"digests": {"src/app.py": letter * 64}, "git_blobs": {"src/app.py": letter * 40}}
    return ledger.save(profile, report)


def _write(profile, sql, values=()):
    with closing(sqlite3.connect(profile / DATABASE)) as conn, conn:
        conn.execute(sql, values)


def _snapshot(profile):
    return {path.name: path.read_bytes() for path in profile.iterdir() if path.is_file()}


def _refused(profile, lang, monkeypatch, capsys, reason, *, agree=lambda prompt: True):
    monkeypatch.setenv("ANACONDA_LANG", lang)
    monkeypatch.setattr(console_ui, "agreed", agree)
    before = _snapshot(profile)
    moved_profile.offer(profile)
    out, err = capsys.readouterr()
    assert not err and "Traceback" not in out
    assert ("Nada mudou" if lang == "pt" else "Nothing changed") in out
    assert reason[0 if lang == "pt" else 1] in out
    assert "O histórico agora" not in out and "The history now belongs" not in out
    assert _snapshot(profile) == before
    return out


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("record", ["checkpoint", "coverage", "report"])
def test_profile_relocation_never_merges_independent_projects(tmp_path, monkeypatch, capsys, lang, record):
    source, other = tmp_path / "origem", tmp_path / "destino"
    fixture_repository(source, FILES, "same commit")
    shutil.copytree(source, other)
    profile = source / ".anaconda"
    expected = policy.set_policy(profile, source, ["src"], [], False)
    if record == "checkpoint":
        for root, budget in ((source, 1000), (other, 2000)):
            session_state.checkpoint(profile, root, "src", "fixture", budget, objective=root.name)
    else:
        first, second = (_report(profile, root, letter, coverage=record == "coverage")
                         for root, letter in ((source, "a"), (other, "b")))
    moved = profile.rename(other / ".anaconda")
    _refused(moved, lang, monkeypatch, capsys, ("destino", "destination"))
    assert moved_profile.origin(moved) is not None
    moved.rename(profile)
    assert policy.policy_for(profile, source) == expected
    assert not policy.policy_for(profile, other).configured
    if record == "checkpoint":
        for root, budget in ((source, 1000), (other, 2000)):
            restored = session_state.resume(profile, root)
            assert (restored["objective"], restored["budget_tokens"]) == (root.name, budget)
    else:
        for root, saved, letter in ((source, first, "a"), (other, second, "b")):
            assert inspection.repository_report(profile, root, saved["audit_id"]) == saved
            assert [entry["audit_id"] for entry in inspection.history(profile, root)] == [saved["audit_id"]]
            if record == "coverage":
                assert workflow.prior_coverage(profile, str(root)) == {"src/app.py": letter * 64}
                assert workflow.prior_git_blobs(profile, str(root), ["src/app.py"]) == {"src/app.py": letter * 40}


def test_a_shared_profile_moves_its_children_and_keeps_unrelated_projects(tmp_path, monkeypatch, capsys):
    parent, new = tmp_path / "grupo", tmp_path / "renomeado"
    parent.mkdir()
    one, two, outside = parent / "um", parent / "dois", tmp_path / "externo"
    fixture_repository(one, FILES, "one")
    shutil.copytree(one, two)
    shutil.copytree(one, outside)
    profile = parent / ".anaconda"
    projects = [(one, False), (two, True), (outside, False)]
    saved = []
    for root, allow in projects:
        choice = policy.set_policy(profile, root, ["src"], ["src/" + root.name], allow)
        session_state.checkpoint(profile, root, "src", "fixture", 1000, objective=root.name)
        saved.append((root, choice, _report(profile, root)))
    parent.rename(new)
    profile = new / ".anaconda"
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: True)
    for destination in (new, parent):
        if destination == parent:
            new.rename(parent)
            profile = parent / ".anaconda"
        moved_profile.offer(profile)
        out, err = capsys.readouterr()
        assert not err and "O histórico agora é desta pasta" in out
        assert moved_profile.origin(profile) is None
        for old, choice, report in saved:
            root = destination / old.name if old != outside else outside
            assert policy.policy_for(profile, root) == choice
            assert session_state.resume(profile, root)["objective"] == root.name
            assert [row["audit_id"] for row in inspection.history(profile, root)] == [report["audit_id"]]
            assert inspection.repository_report(profile, root, report["audit_id"]) == report


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("damage", ["invalid", "array", "nested", "duplicate", "relative", "digest", "unpaired"])
def test_invalid_move_maps_are_ignored_on_read_but_never_overwritten(tmp_path, monkeypatch, capsys, lang, damage):
    source = tmp_path / "origem"
    profile = source / ".anaconda"
    saved = _report(profile, source)
    middle = source.rename(tmp_path / "meio")
    profile = middle / ".anaconda"
    moved_profile.adopt(profile, moved_profile.origin(profile))
    original = os.path.normcase(saved["repository"])
    key = json.dumps(original)
    hidden = uuid4().hex
    target = json.dumps(os.path.normcase(str(middle.resolve())))
    broken = {
        "invalid": "{", "array": "[]", "nested": f'{{{key}:["{hidden}"]}}',
        "duplicate": f'{{{key}:"/{hidden}",{key}:{target}}}',
        "relative": f'{{{key}:"{hidden}"}}', "digest": f'{{{key}:"sha256:{hidden}"}}',
        "unpaired": f'{{{key}:"/\\ud800"}}',
    }[damage]
    _write(profile, "UPDATE ledger_meta SET value=? WHERE key='anaconda_moved_from'", (broken,))
    before = _snapshot(profile)
    assert moved_profile.moves_of(profile) == {}
    assert inspection.history(profile, middle) == []
    assert _snapshot(profile) == before
    final = middle.rename(tmp_path / "fim")
    out = _refused(final / ".anaconda", lang, monkeypatch, capsys, ("danificado", "damaged"))
    assert hidden not in out


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("kind", ["future-native", "future-session", "damaged-lineage", "bad-version"])
def test_schema_checks_also_apply_to_a_confirmed_move(tmp_path, monkeypatch, capsys, lang, kind):
    source = tmp_path / "origem"
    fixture_repository(source, FILES, "base")
    profile = source / ".anaconda"
    session_state.checkpoint(profile, source, "src", "fixture", 1000, objective="Retomar")
    sql = {
        "future-native": "PRAGMA user_version=999",
        "future-session": "UPDATE anaconda_schema_versions SET version=999 WHERE component='session'",
        "damaged-lineage": "DELETE FROM ledger_meta WHERE key='schema_lineage'",
        "bad-version": "UPDATE anaconda_schema_versions SET version='invalid' WHERE component='session'",
    }[kind]
    _write(profile, sql)
    new = source.rename(tmp_path / "destino")
    reason = ("mais nova", "newer") if kind.startswith("future") else ("danificado", "damaged")
    _refused(new / ".anaconda", lang, monkeypatch, capsys, reason)


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("version", [0.5, "invalid"])
def test_noninteger_component_version_cannot_replace_policy(tmp_path, monkeypatch, capsys, lang, version):
    root = tmp_path / "repo"
    fixture_repository(root, FILES, "base")
    profile = tmp_path / "profile"
    expected = policy.set_policy(profile, root, ["src"], [], False)
    with locking.audit_lock(profile):
        pass
    _write(profile, "UPDATE anaconda_schema_versions SET version=? WHERE component='policy'", (version,))
    before = _snapshot(profile)
    monkeypatch.setenv("ANACONDA_LANG", lang)
    args = ["--repo", str(root), "--ledger-dir", str(profile), "--authorized",
            "--set-policy", "--allow-path", "src", "--send-mode", "allow"]
    assert cli.main(args) == 1
    out, err = capsys.readouterr()
    assert not out and ("danificado" if lang == "pt" else "damaged") in err and "Traceback" not in err
    assert _snapshot(profile) == before and policy.policy_for(profile, root) == expected


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("replacement", ["missing", "partial", "binary"])
def test_missing_or_malformed_profile_key_cannot_be_adopted(tmp_path, monkeypatch, capsys, lang, replacement):
    source = tmp_path / "origem"
    profile = source / ".anaconda"
    _report(profile, source)
    if replacement == "missing":
        _write(profile, "DELETE FROM ledger_meta WHERE key='profile_key'")
    else:
        value = "a" * 63 if replacement == "partial" else b"a" * 64
        _write(profile, "UPDATE ledger_meta SET value=? WHERE key='profile_key'", (value,))
    dest = source.rename(tmp_path / "destino")
    profile = dest / ".anaconda"
    before = _snapshot(profile)
    monkeypatch.setenv("ANACONDA_LANG", lang)
    monkeypatch.setattr(console_ui, "agreed", lambda prompt: pytest.fail("invalid identity offered"))
    moved_profile.offer(profile)
    assert cli.main(["--ledger-dir", str(profile), "--attempts"]) == 1
    out, err = capsys.readouterr()
    assert ("danificado" if lang == "pt" else "damaged") in err
    assert "responda sim" not in err and "answer yes" not in err and "Traceback" not in out + err
    assert _snapshot(profile) == before


def test_move_consent_does_not_create_a_missing_database(tmp_path, monkeypatch, capsys):
    old = tmp_path / "origem"
    _report(old / ".anaconda", old)
    profile = old.rename(tmp_path / "nova") / ".anaconda"
    db = profile / DATABASE
    before = db.read_bytes()
    backup = tmp_path / "cópia.sqlite3"

    def consent(prompt):
        db.rename(backup)
        return True

    monkeypatch.setattr(console_ui, "agreed", consent)
    moved_profile.offer(profile)
    assert not db.exists() and backup.read_bytes() == before
    assert "Nada mudou" in capsys.readouterr().out


def test_profile_already_adopted_by_another_console_is_untouched(tmp_path, monkeypatch, capsys):
    old = tmp_path / "antiga"
    saved = _report(old / ".anaconda", old)
    root = old.rename(tmp_path / "nova")
    profile = root / ".anaconda"
    winner = []

    def other_console(prompt):
        moved_profile.adopt(profile, moved_profile.origin(profile))
        winner.append(_snapshot(profile))
        return True

    monkeypatch.setattr(console_ui, "agreed", other_console)
    moved_profile.offer(profile)
    out, err = capsys.readouterr()
    assert not err and "Nada mudou" in out and "O histórico agora" not in out
    assert winner == [_snapshot(profile)]
    assert inspection.repository_report(profile, root, saved["audit_id"]) == saved


def test_every_persisted_policy_moves_even_in_large_shared_profiles(tmp_path):
    source = tmp_path / "origem"
    source.mkdir()
    root = source / "z-final"
    fixture_repository(root, FILES, "base")
    profile = source / ".anaconda"
    saved = policy.set_policy(profile, root, ["src"], [], False)
    with closing(sqlite3.connect(profile / DATABASE)) as conn, conn:
        others = [(os.path.normcase(str((source / f"other-{number}").resolve())),) for number in range(220)]
        conn.executemany("""INSERT INTO anaconda_scope_policy VALUES (?, '["src"]', '[]', 0)""", others)
    new = source.rename(tmp_path / "nova")
    profile = new / ".anaconda"
    moved_profile.adopt(profile, moved_profile.origin(profile))
    assert policy.policy_for(profile, new / root.name) == saved
    with closing(sqlite3.connect(profile / DATABASE)) as conn:
        rows = {row[0] for row in conn.execute("SELECT repository FROM anaconda_scope_policy")}
    assert rows == {os.path.normcase(str((new / name).resolve()))
                    for name in [root.name, *(f"other-{number}" for number in range(220))]}


@pytest.mark.parametrize("lang", LANGS)
def test_read_only_profile_allows_queries_and_gives_correct_advice_when_writing(tmp_path, monkeypatch, capsys, lang):
    source = tmp_path / "origem"
    fixture_repository(source, FILES, "base")
    profile = source / ".anaconda"
    stored = policy.set_policy(profile, source, ["src"], [], False)
    session_state.checkpoint(profile, source, "src", "fixture", 1000, objective="Retomar")
    saved = _report(profile, source)
    with locking.audit_lock(profile):
        pass
    before = _snapshot(profile)
    monkeypatch.setenv("ANACONDA_LANG", lang)
    real = sqlite3.connect

    def read_only(database, **kw):
        # Exercise real SQLite read-only transactions on all platforms, even as root.
        if not kw.get("uri"):
            database = database.as_uri()
        kw["uri"] = True
        return real(database.split("?")[0] + "?mode=ro", **kw)

    with monkeypatch.context() as patched:
        patched.setattr(sqlite3, "connect", read_only)
        assert policy.policy_for(profile, source) == stored
        assert session_state.resume(profile, source)["objective"] == "Retomar"
        assert inspection.repository_report(profile, source, saved["audit_id"]) == saved
        assert cli.main(["--report", saved["audit_id"], "--ledger-dir", str(profile)]) == 0
        out, err = capsys.readouterr()
        assert not err and json.loads(out) == saved
        assert cli.main(["--repo", str(source), "--ledger-dir", str(profile), "--authorized",
                         "--set-policy", "--allow-path", ".", "--send-mode", "allow"]) == 1
        out, err = capsys.readouterr()
        assert not out and ("permissões" if lang == "pt" else "permissions") in err
        assert before == _snapshot(profile)
        new = source.rename(tmp_path / "destino")
        profile = new / ".anaconda"
        _refused(profile, lang, monkeypatch, capsys, ("permissões", "permissions"))
    assert _snapshot(profile) == before
    moved_profile.adopt(profile, moved_profile.origin(profile))
    assert policy.policy_for(profile, new) == stored and session_state.resume(profile, new)["objective"] == "Retomar"
    assert inspection.repository_report(profile, new, saved["audit_id"]) == saved


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("state", ["moved", "corrupt", "readonly"])
def test_errors_in_a_private_folder_do_not_print_its_name(tmp_path, monkeypatch, capsys, lang, state):
    source = tmp_path / "origem"
    fixture_repository(source, FILES, "base")
    marker = uuid4().hex
    private = tmp_path / ("senha=" + marker)
    if state != "moved":
        source = source.rename(private)
    profile = source / ".anaconda"
    with locking.audit_lock(profile):
        policy.set_policy(profile, source, ["src"], [], False)
    if state == "moved":
        source = source.rename(private)
        profile = source / ".anaconda"
    elif state == "corrupt":
        (profile / DATABASE).write_bytes(b"unreadable")
    else:
        real = sqlite3.connect

        def locked(database, **kw):
            if kw.get("uri"):
                return real(database, **kw)
            return real(database.as_uri() + "?mode=ro", uri=True, **kw)

        monkeypatch.setattr(sqlite3, "connect", locked)
    before = _snapshot(profile)
    monkeypatch.setenv("ANACONDA_LANG", lang)
    monkeypatch.chdir(source)
    args = ["--repo", ".", "--authorized"]
    args += ["--set-policy", "--allow-path", ".", "--send-mode", "allow"] if state == "readonly" else ["--policy"]
    assert cli.main(args) == 1
    out, err = capsys.readouterr()
    assert not out and marker not in err and "[caminho oculto]" in err
    reason = {"moved": ("responda sim", "answer yes"), "corrupt": ("danificado", "damaged"),
              "readonly": ("permissões", "permissions")}[state]
    assert reason[0 if lang == "pt" else 1] in err
    assert before == _snapshot(profile)
