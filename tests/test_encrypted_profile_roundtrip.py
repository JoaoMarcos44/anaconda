"""Local maintenance of an encrypted profile shared by several Git projects."""
import json
import shutil
from unittest.mock import Mock

import pytest

from anaconda_harness import (
    cli, console_ui, encrypted_profile, inspection, ledger, moved_profile, policy, private_prompt, session_state,
)
from anaconda_harness.experiment_data import fixture_repository


PASSPHRASE = "Exemplo sintético de três lojas"
FILES = {
    "src/preco.py": "price = 5\n",
    "src/loja/total.py": "total = 10\n",
    "src/loja/arquivo/item.py": "count = 2\n",
}


def _snapshot(profile):
    return {p.relative_to(profile): p.read_bytes() for p in profile.rglob("*") if p.is_file()}


def _save(profile, root, commit, scope, objective, budget):
    report = ledger.save(profile, {"repository": str(root.resolve()), "commit": commit, "scope": scope,
                                   "model": "fixture", "findings": []})
    session_state.checkpoint(profile, root, scope, "fixture", budget, objective=objective, audit_id=report["audit_id"])
    return report


def _check(profile, root, choice, reports, objective, budget):
    assert policy.policy_for(profile, root) == choice
    restored = session_state.resume(profile, root)
    assert not restored["stale"]
    assert (restored["scope"], restored["objective"], restored["budget_tokens"], restored["audit_id"]) == (
        reports[0]["scope"], objective, budget, reports[0]["audit_id"],
    )
    assert [row["audit_id"] for row in inspection.history(profile, root)] == [r["audit_id"] for r in reports]
    for report in reports:
        assert inspection.repository_report(profile, root, report["audit_id"]) == report


def _query(profile, root, capsys, *args):
    before = _snapshot(profile)
    assert cli.main(["--ledger-dir", str(profile), "--repo", str(root), "--authorized", *args]) == 0
    out, err = capsys.readouterr()
    assert not err and PASSPHRASE not in out
    assert _snapshot(profile) == before
    return json.loads(out)


def test_shared_profile_keeps_changes_to_the_nested_project_on_return(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANACONDA_LANG", "en")
    monkeypatch.setattr(private_prompt, "read_hidden", Mock(return_value=PASSPHRASE))
    consent = Mock(side_effect=[True, True])
    monkeypatch.setattr(console_ui, "agreed", consent)
    source, outside = tmp_path / "grupo", tmp_path / "externo"
    child = source / "filial"
    profile = source / ".anaconda"
    commit = fixture_repository(source, FILES, "store")
    # Identical commits cannot distinguish the three histories.
    shutil.copytree(source, outside)
    shutil.copytree(outside, child)
    parent_rules = policy.set_policy(profile, source, ["src"], ["src/preco.py"], False)
    branch_rules = policy.set_policy(profile, child, ["src/loja"], ["src/loja/arquivo"], True)
    external_rules = policy.set_policy(profile, outside, ["src"], ["src/loja"], False)
    parent = _save(profile, source, commit, "src", "Grupo", 1000)
    first = _save(profile, child, commit, "src/loja", "Filial", 2000)
    external = _save(profile, outside, commit, "src", "Outra loja", 3000)
    encrypted_profile.protect(profile, PASSPHRASE)

    renamed = source.rename(tmp_path / "São Paulo")
    moved = renamed / ".anaconda"
    branch = renamed / child.name
    with encrypted_profile.unlock(moved, PASSPHRASE):
        moved_profile.offer(moved)
        assert "The history now belongs" in capsys.readouterr().out
        _check(moved, branch, branch_rules, [first], "Filial", 2000)
        revised = policy.set_policy(moved, branch, ["src/loja"], ["src/loja/total.py"], False)
        second = _save(moved, branch, commit, "src/loja", "Conferir arquivo", 4000)
    assert _query(moved, branch, capsys, "--policy") == {
        "repository": str(branch.resolve()), "policy": revised.as_dict(),
    }

    renamed.rename(source)
    with encrypted_profile.unlock(profile, PASSPHRASE):
        moved_profile.offer(profile)
        assert "The history now belongs" in capsys.readouterr().out
        assert consent.call_count == 2 and moved_profile.origin(profile) is None
        _check(profile, source, parent_rules, [parent], "Grupo", 1000)
        _check(profile, child, revised, [second, first], "Conferir arquivo", 4000)
        _check(profile, outside, external_rules, [external], "Outra loja", 3000)
        assert inspection.history(profile, branch) == []
    index = _query(profile, child, capsys, "--index", "--scope", "src/loja")
    assert [entry["path"] for entry in index["files"]] == ["src/loja/arquivo/item.py"]


def test_declining_then_adopting_a_copy_leaves_the_original_independent(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    reader = Mock(return_value=PASSPHRASE)
    monkeypatch.setattr(private_prompt, "read_hidden", reader)
    consent = Mock(side_effect=[False, True])
    monkeypatch.setattr(console_ui, "agreed", consent)
    source = tmp_path / "loja"
    commit = fixture_repository(source, FILES, "store")
    profile = source / ".anaconda"
    encrypted_profile.protect(profile, PASSPHRASE)
    with encrypted_profile.unlock(profile, PASSPHRASE):
        original = policy.set_policy(profile, source, ["src"], ["src/loja/arquivo"], False)
        first = _save(profile, source, commit, "src", "Conferir preços", 1500)
    before = _snapshot(profile)
    copy = shutil.copytree(source, tmp_path / "cópia local")
    copied = copy / ".anaconda"
    with encrypted_profile.unlock(copied, PASSPHRASE):
        moved_profile.offer(copied)
        assert "Nada mudou" in capsys.readouterr().out
        assert moved_profile.origin(copied) is not None
    assert _snapshot(copied) == before
    assert cli.main(["--ledger-dir", str(copied), "--report", first["audit_id"]]) == 1
    out, err = capsys.readouterr()
    assert not out and "responda sim" in err and PASSPHRASE not in err
    assert reader.call_count == consent.call_count == 1 and _snapshot(copied) == before

    with encrypted_profile.unlock(copied, PASSPHRASE):
        moved_profile.offer(copied)
        assert "O histórico agora é desta pasta" in capsys.readouterr().out
        assert consent.call_count == 2 and moved_profile.origin(copied) is None
        revised = policy.set_policy(copied, copy, ["src"], ["src/preco.py"], True)
        second = _save(copied, copy, commit, "src", "Conferir cópia", 2500)
    with encrypted_profile.unlock(copied, PASSPHRASE):
        _check(copied, copy, revised, [second, first], "Conferir cópia", 2500)
        assert inspection.history(copied, source) == []
    with encrypted_profile.unlock(profile, PASSPHRASE):
        _check(profile, source, original, [first], "Conferir preços", 1500)
        assert inspection.history(profile, copy) == []
    accepted = _snapshot(copied)
    assert cli.main(["--ledger-dir", str(copied), "--report", first["audit_id"]]) == 0
    out, err = capsys.readouterr()
    assert not err and json.loads(out) == first
    assert _snapshot(copied) == accepted
    assert _query(profile, source, capsys, "--policy")["policy"] == original.as_dict()
    assert reader.call_count == 3 and _snapshot(profile) == before
