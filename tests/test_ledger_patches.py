"""Trilha de patches propostos pelo modo implementação: estados, intenção prévia e selo."""
import hashlib
import json

import pytest
from review_ledger.models import LedgerError

from anaconda_harness.ledger import (
    _store, load, patch_attempt, patch_record, patches, registrar_patch, save, transicionar_patch,
    verificar_patch, vincular_proposta,
)

COMMIT = "c" * 40
PEDIDO = hashlib.sha256(b"pedido sintetico").hexdigest()
DIFF = hashlib.sha256(b"diff sintetico").hexdigest()


def novo(profile, **extra):
    dados = {"commit_base": COMMIT, "pedido_sha256": PEDIDO, "diff_sha256": DIFF, "arquivos": ["pkg/mod.py"]}
    return registrar_patch(profile, **{**dados, **extra})


def test_registro_inicial_fica_proposto_e_selado(tmp_path):
    patch_id = novo(tmp_path)

    registro = patch_record(tmp_path, patch_id)

    assert registro["id"] == patch_id
    assert registro["estado"] == "PROPOSTO"
    assert registro["commit_base"] == COMMIT
    assert registro["arquivos"] == ["pkg/mod.py"]
    assert registro["recibo_provedor"] is None and registro["desfechos"] is None and registro["motivo"] is None
    assert registro["criado_em"] and registro["transicoes"] == [{"estado": "PROPOSTO", "em": registro["criado_em"]}]
    assert verificar_patch(registro)["status"] == "verified"


@pytest.mark.parametrize("caminho", [["PROPOSTO", "VALIDADO", "APLICADO"], ["PROPOSTO", "VALIDADO", "DESCARTADO"],
                                     ["PROPOSTO", "DESCARTADO"], ["PROPOSTO", "REJEITADO"]])
def test_transicoes_validas_gravam_data_e_recalculam_selo(tmp_path, caminho):
    patch_id = novo(tmp_path)
    selos = [patch_record(tmp_path, patch_id)["selo"]["root"]]

    for estado in caminho[1:]:
        registro = transicionar_patch(tmp_path, patch_id, estado, desfechos={"exit": 0}, motivo=f"para {estado}")
        selos.append(registro["selo"]["root"])

    final = patch_record(tmp_path, patch_id)
    assert final["estado"] == caminho[-1]
    assert [item["estado"] for item in final["transicoes"]] == caminho
    assert all(item["em"] for item in final["transicoes"])
    assert len(set(selos)) == len(selos)
    assert verificar_patch(final)["status"] == "verified"


@pytest.mark.parametrize("caminho", [["APLICADO"], ["DESCARTADO"], ["REJEITADO", "VALIDADO"],
                                     ["VALIDADO", "REJEITADO"], ["VALIDADO", "APLICADO", "DESCARTADO"],
                                     ["PROPOSTO"], ["INEXISTENTE"]])
def test_transicao_invalida_e_recusada_sem_alterar_registro(tmp_path, caminho):
    patch_id = novo(tmp_path)
    for estado in caminho[:-1]:
        transicionar_patch(tmp_path, patch_id, estado)
    antes = patch_record(tmp_path, patch_id)

    with pytest.raises(ValueError, match="Transição"):
        transicionar_patch(tmp_path, patch_id, caminho[-1])

    assert patch_record(tmp_path, patch_id) == antes


def test_recibo_e_desfechos_sao_gravados_em_json(tmp_path):
    patch_id = novo(tmp_path)
    recibo = {"provider": "sintetico", "usage": {"input_tokens": 10, "output_tokens": 3}}

    transicionar_patch(tmp_path, patch_id, "VALIDADO", recibo_provedor=recibo,
                       desfechos={"exit": 0, "pytest": {"passed": 4}})

    registro = patch_record(tmp_path, patch_id)
    assert registro["recibo_provedor"] == recibo
    assert registro["desfechos"] == {"exit": 0, "pytest": {"passed": 4}}


def test_resposta_fica_selada_em_proposto_sem_transicao_de_validacao(tmp_path):
    patch_id = registrar_patch(tmp_path, commit_base=COMMIT, pedido_sha256=PEDIDO)
    recibo = {"provider": "sintetico"}
    desfechos = {"diff": "diff sintetico", "testes_solicitados": [], "testes_novos": ["tests/test_novo.py"]}

    vincular_proposta(tmp_path, patch_id, diff_sha256=DIFF, arquivos=["pkg/mod.py", "tests/test_novo.py"],
                      recibo_provedor=recibo, desfechos=desfechos)

    registro = patch_record(tmp_path, patch_id)
    assert registro["estado"] == "PROPOSTO" and registro["diff_sha256"] == DIFF
    assert registro["recibo_provedor"] == recibo and registro["desfechos"] == desfechos
    assert [item["estado"] for item in registro["transicoes"]] == ["PROPOSTO"]
    assert verificar_patch(registro)["status"] == "verified"
    with pytest.raises(ValueError, match="não pode ser trocada"):
        vincular_proposta(tmp_path, patch_id, diff_sha256="d" * 64, arquivos=["outro.py"],
                          recibo_provedor={}, desfechos={})


def test_patch_attempt_grava_intencao_antes_do_corpo(tmp_path):
    with patch_attempt(tmp_path, commit_base=COMMIT, pedido_sha256=PEDIDO) as patch_id:
        durante = patch_record(tmp_path, patch_id)
        transicionar_patch(tmp_path, patch_id, "VALIDADO", diff_sha256=DIFF, arquivos=["a.py"])

    assert durante["estado"] == "PROPOSTO" and durante["diff_sha256"] is None
    final = patch_record(tmp_path, patch_id)
    assert final["estado"] == "VALIDADO" and final["diff_sha256"] == DIFF and final["arquivos"] == ["a.py"]


def test_patch_attempt_com_erro_rejeita_e_propaga(tmp_path):
    with pytest.raises(RuntimeError, match="falha sintética"):
        with patch_attempt(tmp_path, commit_base=COMMIT, pedido_sha256=PEDIDO) as patch_id:
            raise RuntimeError("falha sintética")

    registro = patch_record(tmp_path, patch_id)
    assert registro["estado"] == "REJEITADO"
    assert registro["motivo"] == "erro: RuntimeError"
    assert "falha sintética" not in json.dumps(registro, ensure_ascii=False)


def test_patch_attempt_sem_desfecho_rejeita_e_avisa(tmp_path):
    with pytest.raises(RuntimeError, match="sem desfecho"):
        with patch_attempt(tmp_path, commit_base=COMMIT, pedido_sha256=PEDIDO) as patch_id:
            pass

    assert patch_record(tmp_path, patch_id)["estado"] == "REJEITADO"


def test_queda_abrupta_deixa_registro_proposto(tmp_path):
    contexto = patch_attempt(tmp_path, commit_base=COMMIT, pedido_sha256=PEDIDO)
    patch_id = contexto.__enter__()  # processo "cai" sem __exit__

    assert patch_record(tmp_path, patch_id)["estado"] == "PROPOSTO"
    assert [item["id"] for item in patches(tmp_path)] == [patch_id]


def test_diff_ja_registrado_nao_pode_ser_trocado(tmp_path):
    patch_id = novo(tmp_path)

    with pytest.raises(ValueError, match="diff"):
        transicionar_patch(tmp_path, patch_id, "VALIDADO", diff_sha256="d" * 64)


def test_listagem_mais_recente_primeiro_e_consulta_desconhecida(tmp_path):
    assert patches(tmp_path / "vazio") == []
    primeiro, segundo = novo(tmp_path), novo(tmp_path)

    assert [item["id"] for item in patches(tmp_path)] == [segundo, primeiro]
    assert [item["id"] for item in patches(tmp_path, limite=1)] == [segundo]
    with pytest.raises(ValueError, match="desconhecido"):
        patch_record(tmp_path, "patch_" + "0" * 32)


@pytest.mark.parametrize("coluna,valor", [("estado", "APLICADO"), ("diff_sha256", "e" * 64),
                                          ("motivo", "adulterado"), ("arquivos", '["outro.py"]'),
                                          ("desfechos", '{"exit":0}')])
def test_adulteracao_direta_no_banco_e_detectada(tmp_path, coluna, valor):
    patch_id = novo(tmp_path)
    transicionar_patch(tmp_path, patch_id, "VALIDADO")
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute(f"UPDATE anaconda_patches SET {coluna}=? WHERE id=?", (valor, patch_id))

    with pytest.raises(ValueError, match="integridade"):
        patch_record(tmp_path, patch_id)
    with pytest.raises(ValueError, match="integridade"):
        patches(tmp_path)


def test_verificar_patch_detecta_registro_alterado_em_memoria(tmp_path):
    registro = patch_record(tmp_path, novo(tmp_path))

    with pytest.raises(ValueError, match="integridade"):
        verificar_patch({**registro, "pedido_sha256": "f" * 64})


@pytest.mark.parametrize("campo,valor", [("commit_base", "xyz"), ("pedido_sha256", "A" * 64),
                                         ("diff_sha256", "1234"), ("arquivos", ["../fora.py"]),
                                         ("arquivos", ["/abs.py"]), ("arquivos", ["C:/x.py"]), ("arquivos", "a.py")])
def test_entradas_invalidas_sao_recusadas(tmp_path, campo, valor):
    with pytest.raises(ValueError):
        novo(tmp_path, **{campo: valor})


def test_migracao_aditiva_em_banco_com_auditoria_existente(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    salvo = save(tmp_path / "perfil", {"repository": str(repo), "commit": "a" * 40, "scope": "repository",
                                       "model": "sintetico", "findings": []})
    store = _store(tmp_path / "perfil")
    with store.connect() as conn, store.transaction(conn):
        conn.execute("DROP TABLE anaconda_patches")

    patch_id = novo(tmp_path / "perfil")

    assert patch_record(tmp_path / "perfil", patch_id)["estado"] == "PROPOSTO"
    assert load(tmp_path / "perfil", salvo["audit_id"]) == salvo


def test_estado_invalido_barrado_pelo_banco(tmp_path):
    patch_id = novo(tmp_path)
    store = _store(tmp_path)
    with pytest.raises(LedgerError, match="invariant"):
        with store.connect() as conn, store.transaction(conn):
            conn.execute("UPDATE anaconda_patches SET estado='QUALQUER' WHERE id=?", (patch_id,))
