"""Encrypted field storage must preserve case, checkpoint and patch workflows."""
import json

import pytest

from anaconda_harness import encrypted_profile, investigations, ledger, ledger_patches, session_state
from anaconda_harness.experiment_data import fixture_repository


PASSPHRASE = "Perfil fictício de uma loja local"


def _stored_fields(profile, table, columns):
    with ledger._store(profile).read_only() as conn:
        row, = conn.execute(f"SELECT {', '.join(columns)} FROM {table}")
        return dict(row)


def test_case_replay_pending_reports_and_checkpoint_after_conversion(tmp_path):
    repo, profile = tmp_path / "loja", tmp_path / "perfil"
    path = "vendas/preço.py"
    commit = fixture_repository(repo, {path: "total = 10\n"}, "preços")
    case = investigations.create(profile, repo, "vendas", authorized=True,
                                 hypothesis="Conferir centavos", contract="Total exato")
    iid = case["id"]
    event = {"type": "set", "fields": {"next_action": "Recalcular a fatura"}}
    investigations.update(profile, repo, iid, event, request_id="recalcular")
    metadata = {"repository": str(repo.resolve()), "scope": "vendas", "commit": commit, "policy": case["policy"],
                "model": "fixture", "findings": []}
    pending = ledger.save(profile, {**metadata, "investigation_id": iid})["audit_id"]
    ledger.save(profile, {**metadata, "summary": iid})
    original = investigations.get(profile, iid)
    assert original["unlinked_audits"] == [pending]
    page = {"path": path, "next_line": 2, "commit": commit}
    objective = "Conferir arredondamento"
    session_state.checkpoint(profile, repo, "vendas", "fixture", 100, page=page, objective=objective)

    encrypted_profile.protect(profile, PASSPHRASE)
    with encrypted_profile.unlock(profile, PASSPHRASE):
        state = _stored_fields(profile, "anaconda_investigations", ["investigation_id", "state_json"])
        assert state["investigation_id"] == iid and case["hypothesis"] not in state["state_json"]
        with ledger._store(profile).read_only() as conn:
            revisions = conn.execute("SELECT revision, request_id, event_json, checkpoint_json "
                                     "FROM anaconda_investigation_revisions ORDER BY revision").fetchall()
            assert [(rev, rid) for rev, rid, *_ in revisions] == [(1, "create"), (2, "recalcular")]
            for _, _, raw_event, checkpoint in revisions:
                assert '"type"' not in raw_event and commit not in checkpoint
        assert investigations.update(profile, repo, iid, event, request_id="recalcular") == original
        with pytest.raises(ValueError, match="request ID"):
            investigations.update(profile, repo, iid, {"type": "resume"}, request_id="recalcular")
        linked = investigations.link_audit(profile, repo, iid, pending, request_id="vincular")
        assert linked["unlinked_audits"] == [] and linked["audits"][0]["audit_id"] == pending
        assert [item["revision"] for item in linked["revisions"]] == [1, 2, 3]
        assert investigations.list_for_repo(profile, repo)[0]["next_action"] == event["fields"]["next_action"]

        session_state.checkpoint(profile, repo, "vendas", "fixture", 200, page=page)
        fields = _stored_fields(profile, "anaconda_session_state", ["scope", "read_path", "objective"])
        for column, expected in (("scope", "vendas"), ("read_path", path), ("objective", objective)):
            assert expected not in fields[column]

    with encrypted_profile.unlock(profile, PASSPHRASE):
        resumed = session_state.resume(profile, repo)
        assert resumed["page"] == page and resumed["objective"] == objective and resumed["budget_tokens"] == 200
        session_state.checkpoint(profile, repo, ".", "fixture", 300)
        assert "objective" not in session_state.resume(profile, repo)
        assert _stored_fields(profile, "anaconda_session_state", ["read_path", "objective"]) == {
            "read_path": None, "objective": None,
        }


def test_encrypted_patch_transitions_keep_verified_lookup_and_links(tmp_path):
    profile = tmp_path / "perfil"
    encrypted_profile.protect(profile, PASSPHRASE)
    commit, path = "a" * 40, "vendas/preço.py"
    finding = "finding_" + "f" * 32
    with encrypted_profile.unlock(profile, PASSPHRASE):
        pid = ledger.record_patch(profile, commit_base=commit, request_sha256="b" * 64, files=[path])
        proposed = ledger.patch_record(profile, pid)
        assert all(proposed[name] is None for name in ("recibo_provedor", "desfechos", "motivo"))
        reviewed = ledger.transition_patch(profile, pid, "VALIDADO", reason="Conferência de valores",
                                           provider_receipt={"provider": "fixture"},
                                           outcomes={"achados": [finding], "testes_solicitados": []})
        ledger_patches.record_verification(profile, pid, reviewed["selo"]["root"], base=None, candidate=0)
        checked = ledger.patch_record(profile, pid)
        assert checked["desfechos"]["ultima_verificacao"]["candidato"] == 0
        assert ledger.verify_patch(checked)["status"] == "verified"
        fields = _stored_fields(profile, "anaconda_patches", [
            "arquivos", "recibo_provedor", "desfechos", "motivo", "transicoes", "selo",
        ])
        assert json.loads(fields["selo"]) == checked["selo"]
        for column, marker in (("arquivos", path), ("recibo_provedor", "fixture"), ("desfechos", finding),
                               ("motivo", reviewed["motivo"]), ("transicoes", "PROPOSTO")):
            assert marker not in fields[column]

    with encrypted_profile.unlock(profile, PASSPHRASE):
        assert ledger_patches.latest_patch(profile, "VALIDADO", commit) == checked
        assert ledger_patches.matching_patch_ids(profile, pid[6:14]) == [pid]
        repair = ledger.record_patch(profile, commit_base=commit, request_sha256="c" * 64)
        ledger.transition_patch(profile, repair, "VALIDADO", outcomes={"corrige": pid})
        links = list(ledger_patches.finding_links(profile))
        assert [(item["id"], item["desfechos"]) for item in links] == [
            (repair, {"corrige": pid}), (pid, {"achados": [finding]}),
        ]
