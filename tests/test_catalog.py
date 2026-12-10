import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest


RAIZ = Path(__file__).resolve().parents[1]
CATALOGO = RAIZ / "anaconda_harness" / "catalog-v1.json"
FONTE_MD = Path.home() / "Downloads" / "lista_integral_cwe_capec_vrt.md"
BUCKETS = {"estatico", "config", "dinamico", "nao_aplicavel", "organizacional"}


def _construtor():
    especificacao = importlib.util.spec_from_file_location("build_catalog", RAIZ / "tools" / "build_catalog.py")
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    return modulo


@pytest.fixture(scope="module")
def catalogo():
    return json.loads(CATALOGO.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def por_id(catalogo):
    return {entrada["id"]: entrada for entrada in catalogo["entradas"]}


def test_versoes_e_hash_da_fonte(catalogo):
    assert catalogo["versao"] == 1
    fontes = catalogo["fontes"]
    assert (fontes["cwe"], fontes["capec"], fontes["vrt"]) == ("5.0", "3.9", "1.19")
    assert len(fontes["md_sha256"]) == 64


def test_contagens_por_fonte_e_ids_unicos(catalogo):
    entradas = catalogo["entradas"]
    assert Counter(e["fonte"] for e in entradas) == {"cwe": 984, "capec": 615, "vrt": 581}
    assert len({e["id"] for e in entradas}) == len(entradas)


def test_campos_e_buckets_validos(catalogo):
    for entrada in catalogo["entradas"]:
        assert entrada["bucket"] in BUCKETS
        assert entrada["nome"]
        assert isinstance(entrada["familia"], str)
        if entrada["bucket"] in {"nao_aplicavel", "organizacional"}:
            assert entrada["familia"] == ""


def test_nos_organizacionais_do_vrt(catalogo):
    organizacionais = [e for e in catalogo["entradas"] if e["bucket"] == "organizacional"]
    assert len(organizacionais) == 144
    assert {e["fonte"] for e in organizacionais} == {"vrt"}


def test_titulo_pt_somente_no_cwe(por_id):
    assert por_id["CWE-89"]["titulo_pt"]
    assert por_id["CAPEC-66"]["titulo_pt"] is None


@pytest.mark.parametrize(("ident", "familia"), [
    ("CWE-89", "injecao"), ("CWE-79", "xss"), ("CWE-22", "caminho"), ("CWE-502", "desserializacao"),
    ("CWE-918", "ssrf_xxe_redirect"), ("CWE-611", "ssrf_xxe_redirect"), ("CWE-798", "segredos"),
    ("CAPEC-66", "injecao"), ("CWE-120", "memoria"),
])
def test_familias_pontuais(por_id, ident, familia):
    assert por_id[ident]["familia"] == familia


@pytest.mark.parametrize(("ident", "bucket"), [
    ("CWE-89", "estatico"), ("CWE-798", "config"), ("CWE-1104", "config"), ("CWE-1191", "nao_aplicavel"),
    ("CWE-22", "estatico"), ("CWE-502", "estatico"),
])
def test_buckets_pontuais(por_id, ident, bucket):
    assert por_id[ident]["bucket"] == bucket


def test_descontinuados_ficam_fora_de_escopo(catalogo):
    for entrada in catalogo["entradas"]:
        if entrada["status"] in {"Deprecated", "Obsolete"}:
            assert entrada["bucket"] == "nao_aplicavel"


def test_json_compacto_e_ordenado():
    texto = CATALOGO.read_text(encoding="utf-8")
    assert "\n" not in texto.strip()
    assert "https://" not in texto
    dados = json.loads(texto)
    chaves = [(e["fonte"], e["id"]) for e in dados["entradas"]]
    assert chaves == sorted(chaves, key=_construtor().chave_ordenacao)


def test_triagem_e_deterministica_sobre_nome_sintetico():
    modulo = _construtor()
    assert modulo.triar("cwe", "Improper Neutralization of Input in a SQL Command", "Base", "Draft") == ("estatico", "injecao")
    assert modulo.triar("cwe", "Use of Hard-coded Password", "Base", "Draft") == ("config", "segredos")
    assert modulo.triar("cwe", "Qualquer Coisa", "Base", "Deprecated") == ("nao_aplicavel", "")


def test_atributos_dinamicos_de_objeto_sao_desserializacao(por_id):
    modulo = _construtor()
    nome = "Improperly Controlled Modification of Dynamically-Determined Object Attributes"
    assert modulo.familia_de(nome) == "desserializacao"
    assert por_id["CWE-915"]["familia"] == "desserializacao"
    assert modulo.familia_de(por_id["CWE-1321"]["nome"]) == "injecao"
    assert por_id["CWE-1321"]["familia"] == "injecao"


@pytest.mark.skipif(not FONTE_MD.exists(), reason="fonte .md ausente (CI)")
def test_regeneracao_identica_ao_versionado():
    modulo = _construtor()
    assert modulo.gerar_json(FONTE_MD) == CATALOGO.read_text(encoding="utf-8")
