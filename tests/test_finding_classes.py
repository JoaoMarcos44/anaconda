"""Class labels (CWE/CAPEC/VRT) attached to saved findings, catalog resolution and report display."""
from __future__ import annotations

import re
import sqlite3

import pytest

from anaconda_harness import classes, lenses, reporting
from anaconda_harness.ledger import (achados_da_classe, classes_do_achado, classes_por_achado, classificar_achado,
                                     load, save)


@pytest.fixture
def saved(tmp_path):
    repo = tmp_path / "repositorio"
    repo.mkdir()
    report = save(tmp_path / "perfil", {
        "repository": str(repo), "commit": "b" * 40, "scope": ".", "model": "modelo-sintetico",
        "findings": [{"path": "src/a.py", "line": 3, "quote": "valor = entrada()", "observation": "Hipótese.",
                      "recommendation": "Conferir."}],
    })
    return tmp_path / "perfil", report


def _tabelas(data_dir):
    with sqlite3.connect(data_dir / "review-ledger.sqlite3") as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_classifica_achado_salvo_e_consulta_por_achado_e_por_classe(saved):
    data_dir, report = saved
    finding_id = report["findings"][0]["finding_id"]
    registro = classificar_achado(data_dir, finding_id, "cwe", "89", "humano")
    assert (registro["scheme"], registro["class_id"], registro["origin"]) == ("cwe", "CWE-89", "humano")
    classificar_achado(data_dir, finding_id, "capec", "capec-66", "lente")
    classificar_achado(data_dir, finding_id, "cwe", "CWE-89", "humano")
    rotulos = [(c["scheme"], c["class_id"], c["origin"]) for c in classes_do_achado(data_dir, finding_id)]
    assert rotulos == [("capec", "CAPEC-66", "lente"), ("cwe", "CWE-89", "humano")]
    assert achados_da_classe(data_dir, "cwe", "CWE-89") == [finding_id]
    assert achados_da_classe(data_dir, "cwe", "CWE-79") == []
    assert set(classes_por_achado(data_dir, [finding_id, "finding_" + "0" * 64])) == {finding_id}
    assert load(data_dir, report["audit_id"]) == report


@pytest.mark.parametrize("scheme, class_id, origin", [
    ("cwe", "CWE-999999", "humano"), ("capec", "CWE-89", "humano"), ("cwe", "CWE-89", "modelo"),
    ("owasp", "A01", "humano"), ("vrt", "categoria.inexistente", "humano"),
])
def test_rejeita_classe_fora_do_catalogo_esquema_ou_origem(saved, scheme, class_id, origin):
    data_dir, report = saved
    with pytest.raises(ValueError):
        classificar_achado(data_dir, report["findings"][0]["finding_id"], scheme, class_id, origin)


def test_rejeita_achado_desconhecido_sem_criar_perfil(tmp_path):
    with pytest.raises(ValueError, match="Achado"):
        classificar_achado(tmp_path / "vazio", "finding_" + "1" * 64, "cwe", "CWE-89", "humano")
    assert not (tmp_path / "vazio").exists()


def test_leituras_nao_criam_perfil_nem_tabela(saved, tmp_path):
    assert classes_do_achado(tmp_path / "nada", "finding_x") == []
    assert achados_da_classe(tmp_path / "nada", "cwe", "CWE-89") == []
    assert not (tmp_path / "nada").exists()
    data_dir, report = saved
    antes = _tabelas(data_dir)
    assert "anaconda_finding_classes" not in antes
    assert classes_do_achado(data_dir, report["findings"][0]["finding_id"]) == []
    assert _tabelas(data_dir) == antes


def test_vrt_aceita_identificador_pontuado(saved):
    data_dir, report = saved
    registro = classificar_achado(data_dir, report["findings"][0]["finding_id"], "vrt",
                                  "active_directory.configuration_weaknesses", "humano")
    assert registro["class_id"] == "active_directory.configuration_weaknesses"


def test_resolucao_por_cwe_familia_capec_e_classe_sem_lente():
    assert classes.resolver("CWE-89").lente.id == "injecao"
    assert classes.resolver("cwe-20").lente.id == "injecao"
    assert classes.resolver("CAPEC-66").lente.id == "injecao"
    assert classes.resolver("caminho").lente.id == "caminho"
    sem_lente = classes.resolver("CWE-79")
    assert sem_lente.lente is None and sem_lente.entrada["bucket"] == "estatico"
    assert classes.resolver("xss").lente is None and classes.resolver("xss").familia == "xss"
    humano = classes.resolver("CWE-208")
    assert humano.lente is None and humano.humana
    with pytest.raises(ValueError):
        classes.resolver("CWE-999999")


def test_familia_do_catalogo_coerente_com_a_lente_que_declara_o_cwe():
    entradas = classes._entradas()
    divergentes = [(lente.id, f"CWE-{c}", entradas[f"CWE-{c}"]["familia"])
                   for lente in lenses.carregar() for c in lente.cwes
                   if f"CWE-{c}" in entradas and entradas[f"CWE-{c}"]["familia"] != lente.id]
    assert divergentes == []
    resolucao = classes.resolver("CWE-915")
    assert (resolucao.lente.id, resolucao.familia) == ("desserializacao", "desserializacao")


def test_cobertura_conta_somente_estatico_e_config():
    linhas = {linha["familia"]: linha for linha in classes.cobertura()}
    assert "" not in linhas
    injecao, xss = linhas["injecao"], linhas["xss"]
    assert 0 < injecao["com_lente"] <= injecao["total"]
    assert xss["com_lente"] == 0 and xss["total"] > 0
    assert injecao["lente"] == "injecao" and xss["lente"] is None


def test_relatorio_exibe_classes_de_cada_achado(saved):
    data_dir, report = saved
    finding_id = report["findings"][0]["finding_id"]
    classificar_achado(data_dir, finding_id, "cwe", "CWE-89", "humano")
    texto = reporting.markdown(report, classes=classes_por_achado(data_dir, [finding_id]))
    assert "Classes de falha" in texto and re.search(r"CWE\\?-89 \(humano\)", texto)
    assert "Classes de falha" not in reporting.markdown(report)
    assert reporting.classes_section(report, {}) == []
