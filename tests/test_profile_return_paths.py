"""A confirmed move keeps each policy and every saved report with its own project."""
import json
from uuid import uuid4

import pytest

from anaconda_harness import cli, console_ui, inspection, ledger, moved_profile, policy, terminal
from anaconda_harness.experiment_data import fixture_repository


FILES = {"src/total.py": "amount = 10\n", "src/rate.py": "rate = 2\n"}


def _save(profile, repo):
    return ledger.save(profile, {"repository": str(repo), "model": "fixture", "scope": "src",
                                 "commit": "a" * 40, "findings": []})


def _adopt(repo):
    profile = repo / ".anaconda"
    moved_profile.adopt(profile, moved_profile.origin(profile))
    assert moved_profile.origin(profile) is None
    return profile


@pytest.mark.parametrize("placement", ["external", "parent"])
@pytest.mark.parametrize("lang", ["pt", "en"])
def test_external_hidden_policy_cannot_be_assigned_to_the_wrong_project(
    tmp_path, monkeypatch, capsys, placement, lang,
):
    folder = tmp_path / "origem"
    folder.mkdir()
    marker = uuid4().hex
    source = (folder if placement == "parent" else tmp_path) / ("senha=" + marker)
    fixture_repository(source, FILES, "example")
    profile = folder / ".anaconda"
    choice = policy.set_policy(profile, source, ["src"], ["src/total.py"], False)
    saved = (profile / "review-ledger.sqlite3").read_bytes()
    dest = tmp_path / "destino"
    if placement == "parent":
        folder.rename(dest)
    else:
        fixture_repository(dest, FILES, "example")
        profile.rename(dest / profile.name)
    moved = dest / profile.name
    monkeypatch.setenv("ANACONDA_LANG", lang)
    monkeypatch.setattr(console_ui, "agreed", lambda _: True)
    moved_profile.offer(moved)
    out, err = capsys.readouterr()
    assert not err and marker not in out
    assert ("Nada mudou" if lang == "pt" else "Nothing changed") in out
    assert moved_profile.origin(moved) is not None and (moved / "review-ledger.sqlite3").read_bytes() == saved
    if placement == "parent":
        dest.rename(folder)
    else:
        moved.rename(profile)
    assert policy.policy_for(profile, source) == choice
    assert not policy.policy_for(profile, dest).configured


def test_old_report_only_project_is_not_lost_or_reassigned_when_the_old_name_is_reused(tmp_path):
    group = tmp_path / "lojas"
    group.mkdir()
    quiet, busy = group / "quieto", group / "ativo"
    for repo in (quiet, busy):
        fixture_repository(repo, FILES, "example")
    profile = group / ".anaconda"
    earliest = _save(profile, quiet)
    for _ in range(201):
        latest = _save(profile, busy)
    new = group.rename(tmp_path / "novas")
    profile = _adopt(new)
    group.mkdir()
    fixture_repository(quiet, FILES, "another")
    assert inspection.history(profile, quiet) == []
    with pytest.raises(ValueError, match="separate profile"):
        _save(profile, quiet)
    assert inspection.repository_report(profile, new / quiet.name, earliest["audit_id"]) == earliest
    assert inspection.repository_report(profile, new / busy.name, latest["audit_id"]) == latest
    assert len(inspection.history(profile, new / busy.name, limit=210)) == 201


@pytest.mark.parametrize("language,verb", [("pt", "/comparar"), ("en", "/compare")])
def test_compare_follows_confirmed_moves_and_return_but_obeys_current_permissions(
    tmp_path, capsys, monkeypatch, language, verb,
):
    monkeypatch.setenv("ANACONDA_LANG", language)
    source = tmp_path / "loja"
    fixture_repository(source, FILES, "example")
    profile = source / ".anaconda"
    policy.set_policy(profile, source, ["src"], [], False)

    def run(root, *options):
        return cli.main(["--repo", str(root), "--scope", "src", "--authorized", "--ledger-dir", str(profile), *options])

    assert run(source, "--forensic") == 0
    stored = json.loads(capsys.readouterr().out)
    aid = stored["audit_id"]
    prior = source
    for destination in (tmp_path / "outra", source):
        prior.rename(destination)
        profile = _adopt(destination)
        denied = "src/rate.py" if destination != source else "src/total.py"
        visible, = set(FILES) - {denied}
        policy.set_policy(profile, destination, ["src"], [denied], False)
        before = (profile / "review-ledger.sqlite3").read_bytes()
        assert run(destination, "--compare", aid) == 0
        out, err = capsys.readouterr()
        result = json.loads(out)
        assert not err and denied not in out and result["coverage"]["submitted"] == [visible]
        assert result["source_comparison"]["unchanged"] == result["source_comparison"]["unavailable"] == 1
        assert result["repository"] == str(destination.resolve())
        terminal.Session(repo=destination, scope="src", data_dir=profile).execute(verb + " " + aid)
        out, err = capsys.readouterr()
        assert not err and "SHA-256" in out and denied not in out
        assert ledger.load(profile, aid) == stored
        assert (profile / "review-ledger.sqlite3").read_bytes() == before
        prior = destination


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_another_project_cannot_move_into_a_reserved_former_name(
    tmp_path, capsys, monkeypatch, lang,
):
    source = tmp_path / "origem"
    fixture_repository(source, FILES, "store")
    child = source / "lib"
    fixture_repository(child, FILES, "library")
    profile = source / ".anaconda"
    library = policy.set_policy(profile, child, ["src"], ["src/total.py"], False)
    first = _save(profile, child)
    current = source.rename(tmp_path / "loja")
    profile = _adopt(current)
    shop = policy.set_policy(profile, current, ["src"], ["src/rate.py"], True)
    second = _save(profile, current)
    before = (profile / "review-ledger.sqlite3").read_bytes()
    source.mkdir()
    current.rename(child)
    moved = child / ".anaconda"
    monkeypatch.setattr(console_ui, "agreed", lambda _: True)
    monkeypatch.setenv("ANACONDA_LANG", lang)
    moved_profile.offer(moved)
    out, err = capsys.readouterr()
    assert not err and ("Nada mudou" if lang == "pt" else "Nothing changed") in out
    assert (moved / "review-ledger.sqlite3").read_bytes() == before
    assert moved_profile.origin(moved) is not None
    child.rename(current)
    for root, choice, report in ((current, shop, second), (current / "lib", library, first)):
        assert policy.policy_for(profile, root) == choice
        assert inspection.repository_report(profile, root, report["audit_id"]) == report


@pytest.mark.parametrize("inside", [".", "src"])
def test_a_hidden_project_with_an_internal_profile_can_move_and_return(tmp_path, inside):
    marker = uuid4().hex
    source = tmp_path / ("senha=" + marker)
    fixture_repository(source, FILES, "example")
    profile = source / inside / ".anaconda"
    original = policy.set_policy(profile, source, ["src"], ["src/total.py"], False)
    prior = source
    for destination in (tmp_path / "nova", source):
        prior.rename(destination)
        profile = destination / inside / ".anaconda"
        moved_profile.adopt(profile, moved_profile.origin(profile))
        assert moved_profile.origin(profile) is None and policy.policy_for(profile, destination) == original
        assert marker.encode() not in (profile / "review-ledger.sqlite3").read_bytes()
        prior = destination


def test_windows_former_name_stays_reserved_after_case_normalization(tmp_path):
    import ntpath

    profile = tmp_path / "profile"
    former = "C:\\Projetos\\" + "AK" + "IA" + "ZB" + uuid4().hex[:10].upper() + "DT9Q"
    key = policy.repository_key(former)
    assert key.startswith("sha256:")
    current = str((tmp_path / "loja").resolve())
    store = ledger._store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("INSERT INTO ledger_meta VALUES (?, ?)", (moved_profile._MOVES, json.dumps({key: current})))
        for name in (former, ntpath.normcase(former)):
            with pytest.raises(ValueError, match="separate profile"):
                policy.require_current_project(conn, name)
        policy.require_current_project(conn, current)


def test_a_private_intermediate_location_keeps_the_comparison_local_and_redacted(
    tmp_path, capsys, monkeypatch,
):
    origin, unrelated = tmp_path / "origem", tmp_path / "outra"
    for repo in (origin, unrelated):
        fixture_repository(repo, FILES, "same")
    args = ["--authorized", "--scope", "src", "--ledger-dir", ".anaconda"]
    with monkeypatch.context() as local:
        local.chdir(origin)
        assert cli.main([*args, "--repo", ".", "--forensic"]) == 0
        saved = json.loads(capsys.readouterr().out)
    marker = uuid4().hex
    private = origin.rename(tmp_path / ("senha=" + marker))
    profile = _adopt(private)
    before = (profile / "review-ledger.sqlite3").read_bytes()
    monkeypatch.chdir(private)
    for repo, success in ((str(unrelated), False), (".", True)):
        code = cli.main([*args, "--repo", repo, "--compare", saved["audit_id"]])
        out, err = capsys.readouterr()
        assert marker not in out + err
        if success:
            assert code == 0 and not err
            compared = json.loads(out)
            assert compared["repository"] == "[caminho oculto]" and compared["source_comparison"]["unchanged"] == 2
        else:
            assert code == 1 and not out and err
    assert ledger.load(profile, saved["audit_id"]) == saved
    assert (profile / "review-ledger.sqlite3").read_bytes() == before


def test_legacy_hidden_project_can_be_reopened_and_reconfirmed_at_its_original_location(
    tmp_path, capsys, monkeypatch,
):
    marker = uuid4().hex
    root = tmp_path / ("senha=" + marker)
    fixture_repository(root, FILES, "base")
    profile = root / ".anaconda"
    expected = policy.set_policy(profile, root, ["src"], ["src/rate.py"], False)
    store = ledger._store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("DELETE FROM ledger_meta WHERE key='anaconda_private_project'")
    before = store.path.read_bytes()
    dest = root.rename(tmp_path / "novo")
    monkeypatch.setattr(console_ui, "agreed", lambda _: True)
    moved_profile.offer(dest / ".anaconda")
    out, err = capsys.readouterr()
    assert not err and "Nada mudou" in out and marker not in out
    dest.rename(root)
    assert policy.policy_for(profile, root) == expected and store.path.read_bytes() == before
    assert policy.set_policy(profile, root, ["src"], ["src/rate.py"], False) == expected
    root.rename(dest)
    restored = _adopt(dest)
    assert policy.policy_for(restored, dest) == expected
    assert marker.encode() not in (restored / "review-ledger.sqlite3").read_bytes()
