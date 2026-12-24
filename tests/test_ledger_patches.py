"""Verify proposed patch history, transitions and record seals."""
import hashlib
import json

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import ledger_patches
from anaconda_harness.ledger import (
    _store, load, patch_attempt, patch_record, patches, record_patch, save, transition_patch,
    verify_patch,
)

COMMIT = "c" * 40
REQUEST = hashlib.sha256(b"pedido sintetico").hexdigest()
DIFF = hashlib.sha256(b"diff sintetico").hexdigest()


def new(profile, **extra):
    data = {"commit_base": COMMIT, "request_sha256": REQUEST, "diff_sha256": DIFF, "files": ["pkg/mod.py"]}
    return record_patch(profile, **{**data, **extra})


def test_initial_record_proposed_and_sealed(tmp_path):
    patch_id = new(tmp_path)

    record = patch_record(tmp_path, patch_id)

    assert record["id"] == patch_id
    assert record["estado"] == "PROPOSTO"
    assert record["commit_base"] == COMMIT
    assert record["arquivos"] == ["pkg/mod.py"]
    assert record["recibo_provedor"] is None and record["desfechos"] is None and record["motivo"] is None
    assert record["criado_em"] and record["transicoes"] == [{"estado": "PROPOSTO", "em": record["criado_em"]}]
    assert verify_patch(record)["status"] == "verified"


def test_review_result_is_bound_to_the_checked_record_and_does_not_grant_approval(tmp_path):
    pid = new(tmp_path)
    current = patch_record(tmp_path, pid)

    def save(record, base=1, candidate=0):
        ledger_patches.record_verification(tmp_path, pid, record["selo"]["root"], base=base, candidate=candidate)

    with pytest.raises(ValueError):
        save(current)
    original = transition_patch(tmp_path, pid, "VALIDADO", outcomes={"diff": "proposta", "testes_solicitados": []})
    save(original)
    checked = patch_record(tmp_path, pid)
    assert verify_patch(checked)["status"] == "verified" and checked["selo"] != original["selo"]
    assert checked["transicoes"] == original["transicoes"] and checked["estado"] == "VALIDADO"
    assert checked["desfechos"]["diff"] == "proposta"
    result = checked["desfechos"]["ultima_verificacao"]
    assert result == {"em": result["em"], "base": 1, "candidato": 0}
    with pytest.raises(ValueError):
        save(original)
    with pytest.raises(ValueError):
        save(checked, base=0)
    with pytest.raises(ValueError):
        save(checked, candidate=1)
    save(checked, base=None)
    latest = patch_record(tmp_path, pid)
    assert latest["desfechos"]["ultima_verificacao"]["base"] is None
    discarded = transition_patch(tmp_path, pid, "DESCARTADO")
    with pytest.raises(ValueError):
        save(discarded)
    assert patch_record(tmp_path, pid) == discarded


@pytest.mark.parametrize("path", [["PROPOSTO", "VALIDADO", "APLICADO"], ["PROPOSTO", "VALIDADO", "DESCARTADO"],
                                     ["PROPOSTO", "VALIDADO", "REJEITADO"], ["PROPOSTO", "REJEITADO"]])
def test_valid_transitions_timestamp_and_reseal(tmp_path, path):
    patch_id = new(tmp_path)
    seals = [patch_record(tmp_path, patch_id)["selo"]["root"]]

    for state in path[1:]:
        record = transition_patch(tmp_path, patch_id, state, outcomes={"exit": 0}, reason=f"para {state}")
        seals.append(record["selo"]["root"])

    final = patch_record(tmp_path, patch_id)
    assert final["estado"] == path[-1]
    assert [item["estado"] for item in final["transicoes"]] == path
    assert all(item["em"] for item in final["transicoes"])
    assert len(set(seals)) == len(seals)
    assert verify_patch(final)["status"] == "verified"


@pytest.mark.parametrize("path", [["APLICADO"], ["DESCARTADO"], ["REJEITADO", "VALIDADO"],
                                     ["VALIDADO", "REJEITADO", "APLICADO"], ["VALIDADO", "APLICADO", "DESCARTADO"],
                                     ["PROPOSTO"], ["INEXISTENTE"]])
def test_invalid_transition_preserves_record(tmp_path, path):
    patch_id = new(tmp_path)
    for state in path[:-1]:
        transition_patch(tmp_path, patch_id, state)
    before = patch_record(tmp_path, patch_id)

    with pytest.raises(ValueError, match="Transição"):
        transition_patch(tmp_path, patch_id, path[-1])

    assert patch_record(tmp_path, patch_id) == before


def test_receipt_and_outcomes_stored_as_json(tmp_path):
    patch_id = new(tmp_path)
    receipt = {"provider": "sintetico", "usage": {"input_tokens": 10, "output_tokens": 3}}

    transition_patch(tmp_path, patch_id, "VALIDADO", provider_receipt=receipt,
                       outcomes={"exit": 0, "pytest": {"passed": 4}})

    record = patch_record(tmp_path, patch_id)
    assert record["recibo_provedor"] == receipt
    assert record["desfechos"] == {"exit": 0, "pytest": {"passed": 4}}


def test_patch_attempt_records_intent_before_body(tmp_path):
    with patch_attempt(tmp_path, commit_base=COMMIT, request_sha256=REQUEST) as patch_id:
        during = patch_record(tmp_path, patch_id)
        transition_patch(tmp_path, patch_id, "VALIDADO", diff_sha256=DIFF, files=["a.py"])

    assert during["estado"] == "PROPOSTO" and during["diff_sha256"] is None
    final = patch_record(tmp_path, patch_id)
    assert final["estado"] == "VALIDADO" and final["diff_sha256"] == DIFF and final["arquivos"] == ["a.py"]


def test_patch_attempt_rejects_and_propagates_error(tmp_path):
    with pytest.raises(RuntimeError, match="falha sintética"):
        with patch_attempt(tmp_path, commit_base=COMMIT, request_sha256=REQUEST) as patch_id:
            raise RuntimeError("falha sintética")

    record = patch_record(tmp_path, patch_id)
    assert record["estado"] == "REJEITADO"
    assert record["motivo"] == "erro: RuntimeError"
    assert "falha sintética" not in json.dumps(record, ensure_ascii=False)


def test_patch_attempt_without_outcome_rejects_and_warns(tmp_path):
    with pytest.raises(RuntimeError, match="sem desfecho"):
        with patch_attempt(tmp_path, commit_base=COMMIT, request_sha256=REQUEST) as patch_id:
            pass

    assert patch_record(tmp_path, patch_id)["estado"] == "REJEITADO"


def test_abrupt_exit_leaves_proposed_record(tmp_path):
    context = patch_attempt(tmp_path, commit_base=COMMIT, request_sha256=REQUEST)
    patch_id = context.__enter__()  # Simulate a crash without calling __exit__.

    assert patch_record(tmp_path, patch_id)["estado"] == "PROPOSTO"
    assert [item["id"] for item in patches(tmp_path)] == [patch_id]


def test_recorded_diff_cannot_be_replaced(tmp_path):
    patch_id = new(tmp_path)

    with pytest.raises(ValueError, match="diff"):
        transition_patch(tmp_path, patch_id, "VALIDADO", diff_sha256="d" * 64)


def test_newest_first_and_unknown_lookup(tmp_path):
    assert patches(tmp_path / "vazio") == []
    first, second = new(tmp_path), new(tmp_path)

    assert [item["id"] for item in patches(tmp_path)] == [second, first]
    assert [item["id"] for item in patches(tmp_path, limit=1)] == [second]
    with pytest.raises(ValueError, match="desconhecido"):
        patch_record(tmp_path, "patch_" + "0" * 32)


@pytest.mark.parametrize("column,value", [("estado", "APLICADO"), ("diff_sha256", "e" * 64),
                                          ("motivo", "adulterado"), ("arquivos", '["outro.py"]'),
                                          ("desfechos", '{"exit":0}')])
def test_direct_database_change_detected(tmp_path, column, value):
    patch_id = new(tmp_path)
    transition_patch(tmp_path, patch_id, "VALIDADO")
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute(f"UPDATE anaconda_patches SET {column}=? WHERE id=?", (value, patch_id))

    with pytest.raises(ValueError, match="integridade"):
        patch_record(tmp_path, patch_id)
    with pytest.raises(ValueError, match="integridade"):
        patches(tmp_path)


def test_verify_patch_detects_in_memory_changes(tmp_path):
    record = patch_record(tmp_path, new(tmp_path))

    with pytest.raises(ValueError, match="integridade"):
        verify_patch({**record, "pedido_sha256": "f" * 64})


@pytest.mark.parametrize("field,value", [("commit_base", "xyz"), ("request_sha256", "A" * 64),
                                         ("diff_sha256", "1234"), ("files", ["../fora.py"]),
                                         ("files", ["/abs.py"]), ("files", ["C:/x.py"]), ("files", "a.py")])
def test_invalid_input_rejected(tmp_path, field, value):
    with pytest.raises(ValueError):
        new(tmp_path, **{field: value})


def test_additive_migration_with_existing_audit(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    saved_report = save(tmp_path / "perfil", {"repository": str(repo), "commit": "a" * 40, "scope": "repository",
                                       "model": "sintetico", "findings": []})
    store = _store(tmp_path / "perfil")
    with store.connect() as conn, store.transaction(conn):
        conn.execute("DROP TABLE anaconda_patches")
        conn.execute("DROP TABLE anaconda_schema_versions")  # Older releases did not write it.

    patch_id = new(tmp_path / "perfil")

    assert patch_record(tmp_path / "perfil", patch_id)["estado"] == "PROPOSTO"
    assert load(tmp_path / "perfil", saved_report["audit_id"]) == saved_report


def test_database_rejects_invalid_state(tmp_path):
    patch_id = new(tmp_path)
    store = _store(tmp_path)
    with pytest.raises(LedgerError, match="invariant"):
        with store.connect() as conn, store.transaction(conn):
            conn.execute("UPDATE anaconda_patches SET estado='QUALQUER' WHERE id=?", (patch_id,))
