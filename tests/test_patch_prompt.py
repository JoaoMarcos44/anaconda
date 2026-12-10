"""Prompt e contrato de saída do modo patch, com transporte falso (strings)."""
import dataclasses
import json

import pytest

from anaconda_harness import patch_prompt, review
from anaconda_harness.patch_prompt import RespostaPatch, extrair_resposta, montar_pedido


DIFF = (
    "diff --git a/pkg/modulo.py b/pkg/modulo.py\n"
    "--- a/pkg/modulo.py\n+++ b/pkg/modulo.py\n"
    "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a + b\n"
)
CAMPOS = {
    "justificativa": "Corrige o operador.",
    "arquivos_tocados": ["pkg/modulo.py", "tests/test_novo.py"],
    "testes_novos": ["tests/test_novo.py::test_soma"],
    "riscos": ["Nenhum conhecido."],
}


def _pedido(**mudancas):
    argumentos = {
        "pedido": "Faça soma somar.",
        "arquivos_alvo": {"pkg/modulo.py": "def soma(a, b):\n    return a - b\n"},
        "vizinhos": {"pkg/uso.py": "def usar(x: int) -> int"},
        "mapa": "pkg.uso -> pkg.modulo",
        "testes_exigidos": True,
    }
    argumentos.update(mudancas)
    return montar_pedido(**argumentos)


def _bloco(cabecalho=None, patch=DIFF):
    return json.dumps(cabecalho or CAMPOS, ensure_ascii=False) + "\n<<<PATCH\n" + patch + "PATCH>>>\n"


def test_alvo_inteiro_e_numerado_vizinhos_e_mapa_presentes():
    texto = _pedido()
    assert "     1| def soma(a, b):" in texto
    assert "     2|     return a - b" in texto
    assert "pkg/modulo.py" in texto and "def usar(x: int) -> int" in texto
    assert "pkg.uso -> pkg.modulo" in texto and "Faça soma somar." in texto


def test_instrucoes_de_contrato_e_protecao():
    texto = _pedido()
    for trecho in ("diff --git", "commit base", "<<<PATCH", "PATCH>>>", "avaliador", "benchmarks", "CI",
                   "testes existentes"):
        assert trecho in texto
    assert "RED" in texto


def test_sem_testes_exigidos_omite_exigencia_red():
    assert "RED" not in _pedido(testes_exigidos=False)


@pytest.mark.parametrize("mudanca", [
    {"pedido": ""}, {"pedido": 3}, {"arquivos_alvo": {}}, {"arquivos_alvo": {"a.py": 1}},
    {"vizinhos": {"b.py": None}}, {"mapa": None}, {"testes_exigidos": 1},
])
def test_entradas_invalidas(mudanca):
    with pytest.raises(ValueError):
        _pedido(**mudanca)


@pytest.mark.parametrize("mudanca", [
    {"arquivos_alvo": {"cfg.py": 'password = "segredo-real-123"\n'}},
    {"vizinhos": {"cfg.py": 'api_token = "valor-real-xyz"'}},
    {"pedido": 'Use secret_key = "abc123def456ghi"'},
    {"mapa": 'token = "valor-real-xyz"'},
])
def test_trava_de_privacidade(mudanca):
    with pytest.raises(ValueError, match="privacidade"):
        _pedido(**mudanca)


def test_pedido_acima_do_limite_de_entrada(monkeypatch):
    monkeypatch.setattr(review, "MAX_INPUT_BYTES", 200)
    with pytest.raises(ValueError):
        _pedido()


def test_extrai_json_do_schema():
    resposta = extrair_resposta(json.dumps({**CAMPOS, "patch": DIFF}))
    assert resposta == RespostaPatch("Corrige o operador.", ("pkg/modulo.py", "tests/test_novo.py"),
                                     ("tests/test_novo.py::test_soma",), ("Nenhum conhecido.",), DIFF)
    with pytest.raises(dataclasses.FrozenInstanceError):
        resposta.patch = ""


def test_extrai_bloco_delimitado():
    resposta = extrair_resposta(_bloco())
    assert resposta.patch == DIFF and resposta.arquivos_tocados == ("pkg/modulo.py", "tests/test_novo.py")


@pytest.mark.parametrize("texto", [
    "", "   \n", "sem json", "[]",
    _bloco() + _bloco(),
    _bloco().replace("PATCH>>>", ""),
    _bloco() + "texto depois",
    _bloco(patch="--- a/x\n+++ b/x\n"),
    json.dumps({**CAMPOS, "patch": "uma explicação"}),
    json.dumps({**CAMPOS, "patch": DIFF, "extra": 1}),
    json.dumps(CAMPOS),
    json.dumps({**CAMPOS, "patch": DIFF, "riscos": "texto"}),
    json.dumps({**CAMPOS, "patch": DIFF, "arquivos_tocados": []}),
    json.dumps({**CAMPOS, "patch": DIFF, "arquivos_tocados": ["a.py", "a.py"]}),
    json.dumps({**CAMPOS, "patch": DIFF, "testes_novos": [1]}),
    json.dumps({**CAMPOS, "patch": DIFF, "justificativa": "  "}),
    '{"justificativa": "a", "justificativa": "b"}',
    _bloco({**CAMPOS, "patch": DIFF}),
    _bloco({k: v for k, v in CAMPOS.items() if k != "riscos"}),
    "lixo antes\n" + _bloco(),
])
def test_rejeita_respostas_invalidas_ou_ambiguas(texto):
    with pytest.raises(ValueError):
        extrair_resposta(texto)


def test_rejeita_tipo_nao_texto():
    with pytest.raises(ValueError):
        extrair_resposta(b"diff --git")


def test_teto_de_bytes():
    assert patch_prompt.MAX_PATCH_REPLY_BYTES == 256 * 1024
    enorme = DIFF + "+" + "x" * patch_prompt.MAX_PATCH_REPLY_BYTES + "\n"
    with pytest.raises(ValueError, match="limite"):
        extrair_resposta(_bloco(patch=enorme))


def test_schema_estrito_coincide_com_o_contrato():
    schema = json.loads(patch_prompt.PATCH_SCHEMA.read_text(encoding="utf-8"))
    campos = [campo.name for campo in dataclasses.fields(RespostaPatch)]
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert sorted(schema["required"]) == sorted(campos) == sorted(schema["properties"])
    for nome in ("arquivos_tocados", "testes_novos", "riscos"):
        assert schema["properties"][nome] == {"type": "array", "items": {"type": "string"}}
    assert schema["properties"]["patch"]["type"] == "string"
