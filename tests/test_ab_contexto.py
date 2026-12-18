"""Mede o medidor A/B de contexto com casos sintéticos, sem provedor."""
import importlib.util
import json
from pathlib import Path
import shutil

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_contexto.py"
_SPEC = importlib.util.spec_from_file_location("ab_contexto", SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)

ORCAMENTO = 3000
CONSULTA_PYTHON = "Explique a função `calcular_total` em `src/calculo.py`."
CONSULTA_JAVA = "Explique o método `saldo` em `src/Conta.java`."


def python_sintetico():
    enchimento = "".join(f"def auxiliar_{i}(x):\n    y = x + {i}\n    return y * 2\n\n" for i in range(25))
    alvo = (
        "def calcular_total(itens, taxa):\n"
        "    soma = 0\n"
        "    for item in itens:\n"
        "        soma += item\n"
        "    return soma * (1 + taxa)\n\n"
    )
    texto = "import math\n\n" + enchimento + alvo + enchimento
    primeira = next(n for n, linha in enumerate(texto.splitlines(), 1) if linha.startswith("def calcular_total"))
    return texto, primeira


def java_sintetico():
    antes = "".join(f"    int aux{i}(int x) {{\n        return x + {i};\n    }}\n" for i in range(30))
    alvo = "    int saldo(int a, int b) {\n        int r = a - b;\n        return r;\n    }\n"
    depois = "".join(f"    int outro{i}(int x) {{\n        return x * {i};\n    }}\n" for i in range(30))
    texto = "package demo;\npublic class Conta {\n" + antes + alvo + depois + "}\n"
    primeira = next(n for n, linha in enumerate(texto.splitlines(), 1) if "int saldo(" in linha)
    return texto, primeira


def escrever_raiz(raiz, casos):
    """`casos`: lista de (id, linguagem, arquivo, texto, consulta, simbolo, essenciais, relevantes)."""
    linhas_casos, linhas_gabarito = [], []
    for ident, linguagem, arquivo, texto, consulta, simbolo, essenciais, relevantes in casos:
        destino = raiz / "casos" / ident / arquivo
        destino.parent.mkdir(parents=True)
        destino.write_bytes(texto.encode("utf-8"))
        linhas_casos.append({"id": ident, "language": linguagem, "files": [arquivo], "query": consulta,
                             "target": {"file": arquivo, "symbol": simbolo}})
        linhas_gabarito.append({"id": ident, "defeito": "sintético", "essenciais": {arquivo: essenciais},
                                "relevantes": {arquivo: relevantes}})
    for nome, linhas in (("casos.jsonl", linhas_casos), ("gabarito.jsonl", linhas_gabarito)):
        (raiz / nome).write_text("".join(json.dumps(linha) + "\n" for linha in linhas), encoding="utf-8")


def caso_python(raiz):
    texto, primeira = python_sintetico()
    escrever_raiz(raiz, [("py-1", "python", "src/calculo.py", texto, CONSULTA_PYTHON, "calcular_total",
                          [primeira + 4], list(range(primeira, primeira + 5)))])
    return primeira, len(texto.splitlines())


def caso_em_memoria(**mudancas):
    base = dict(
        id="m-1", linguagem="python", arquivos={"a.py": "um\ndois\ntres\nquatro\ncinco\n", "b.py": "x\ny\n"},
        consulta="", alvo_arquivo="a.py", alvo_simbolo="tres", defeito="",
        essenciais=frozenset({("a.py", 2)}), relevantes=frozenset({("a.py", 3)}),
    )
    return ab.Caso(**{**base, **mudancas})


def test_metricas_de_recall_precisao_e_completo():
    caso = caso_em_memoria()
    selecao = ab.Selecao(frozenset({("a.py", 1), ("a.py", 2), ("a.py", 4)}), "um\ndois\nquatro", "um\ndois\nquatro")
    metricas = ab.calcular_metricas(selecao, caso, lambda texto: len(texto))
    assert metricas["recall_essenciais"] == 1.0 and metricas["completo"] is True
    # Relevantes efetivos = {(a.py, 2), (a.py, 3)}: só a linha 2 foi selecionada.
    assert metricas["recall_relevantes"] == 0.5
    assert metricas["precisao_relevantes"] == pytest.approx(1 / 3)
    assert metricas["linhas"] == 3 and metricas["bytes"] == metricas["bytes_linhas"] == 14
    assert metricas["tokens_aprox"] == 14


def test_metricas_de_selecao_incompleta_ou_vazia():
    caso = caso_em_memoria(essenciais=frozenset({("a.py", 2), ("a.py", 5)}))
    parcial = ab.calcular_metricas(ab.Selecao(frozenset({("a.py", 2)})), caso, len)
    assert parcial["recall_essenciais"] == 0.5 and parcial["completo"] is False
    vazia = ab.calcular_metricas(ab.Selecao(), caso, len)
    assert (vazia["recall_essenciais"], vazia["precisao_relevantes"], vazia["bytes"]) == (0.0, 0.0, 0)


def test_contagem_de_tokens_sem_tiktoken_usa_bytes_por_quatro(monkeypatch):
    monkeypatch.setattr(ab.importlib.util, "find_spec", lambda nome: None)
    contar, metodo = ab.contador_de_tokens()
    assert metodo == "bytes/4" and (contar(""), contar("abcd"), contar("abcde"), contar("ação")) == (0, 1, 2, 2)


def test_missing_tokenizer_cache_never_downloads(monkeypatch, tmp_path):
    pytest.importorskip("tiktoken")
    from tiktoken import load, registry

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    monkeypatch.delitem(registry.ENCODINGS, "cl100k_base", raising=False)
    monkeypatch.setattr(load, "read_file", lambda url: pytest.fail("unexpected tokenizer download"))

    count, method = ab.contador_de_tokens()

    assert method == "bytes/4"
    assert count("ação") == 2
    assert not list(tmp_path.iterdir())


def test_bracos_sem_anaconda_selecionam_arquivo_alvo_todos_e_janela_de_grep():
    texto = "".join(f"linha {n}\n" for n in range(1, 41)).replace("linha 20", "alvo()")
    caso = caso_em_memoria(arquivos={"a.py": texto, "b.py": "alvo()\nsegunda\n"}, alvo_simbolo="alvo()",
                           essenciais=frozenset({("a.py", 20)}))
    assert ab.selecionar_arquivo_alvo(caso).linhas == {("a.py", n) for n in range(1, 41)}
    assert len(ab.selecionar_todos_arquivos(caso).linhas) == 42
    janela = ab.selecionar_grep_janela(caso).linhas
    assert {n for arquivo, n in janela if arquivo == "a.py"} == set(range(5, 36))
    assert {n for arquivo, n in janela if arquivo == "b.py"} == {1, 2}


def test_grep_de_simbolo_qualificado_recorre_ao_ultimo_componente():
    caso = caso_em_memoria(arquivos={"A.java": "class A {\n  int saldo() { return 1; }\n}\n"}, alvo_arquivo="A.java",
                           alvo_simbolo="Conta.saldo")
    assert ("A.java", 2) in ab.selecionar_grep_janela(caso).linhas


def test_anaconda_devolve_apenas_as_linhas_da_funcao_alvo_em_python(tmp_path):
    raiz = tmp_path / "raiz"
    caso_python(raiz)
    caso, = ab.carregar_casos(raiz)
    _, primeira = python_sintetico()
    selecao = ab.selecionar_anaconda(caso, ORCAMENTO, tmp_path / "trabalho")
    numeros = {numero for _, numero in selecao.linhas}
    assert set(range(primeira, primeira + 5)) <= numeros
    assert len(numeros) < 10 and {arquivo for arquivo, _ in selecao.linhas} == {"src/calculo.py"}
    assert selecao.extras["recorte"] is True and "return soma * (1 + taxa)" in selecao.texto
    assert len(selecao.texto.encode("utf-8")) < ORCAMENTO


def test_medir_caso_python_compara_os_quatro_bracos(tmp_path):
    raiz = tmp_path / "raiz"
    primeira, total_linhas = caso_python(raiz)
    resultado = ab.medir(raiz, ORCAMENTO)
    bracos = resultado["casos"][0]["bracos"]
    assert set(bracos) == set(ab.BRACOS)
    assert all(braco["completo"] and "erro" not in braco for braco in bracos.values())
    assert bracos["arquivo_alvo"]["linhas"] == bracos["todos_arquivos"]["linhas"] == total_linhas
    assert bracos["anaconda"]["bytes"] < bracos["arquivo_alvo"]["bytes"]
    assert bracos["anaconda"]["precisao_relevantes"] > bracos["arquivo_alvo"]["precisao_relevantes"]
    geral = resultado["agregados"]["geral"]["anaconda"]
    assert (geral["casos"], geral["completos"], geral["falhas"]) == (1, 1, 0)
    assert geral["bytes_por_caso_completo"] == geral["bytes_total"]
    assert resultado["agregados"]["por_linguagem"]["python"]["anaconda"] == geral


def test_falha_do_anaconda_e_registrada_sem_abortar_o_lote(tmp_path):
    raiz = tmp_path / "raiz"
    caso_python(raiz)
    resultado = ab.medir(raiz, 1950)  # o guia da conversa ocupa 1.729 bytes; sobra menos que o menor recorte
    bracos = resultado["casos"][0]["bracos"]
    assert "orçamento" in bracos["anaconda"]["erro"] and not bracos["anaconda"]["completo"]
    assert bracos["anaconda"]["bytes"] == 0 and bracos["grep_janela"]["completo"] is True
    assert resultado["agregados"]["geral"]["anaconda"]["falhas"] == 1


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_anaconda_devolve_apenas_as_linhas_do_metodo_alvo_em_java(tmp_path):
    texto, primeira = java_sintetico()
    raiz = tmp_path / "raiz"
    escrever_raiz(raiz, [("java-1", "java", "src/Conta.java", texto, CONSULTA_JAVA, "saldo",
                          [primeira + 1], list(range(primeira, primeira + 4)))])
    caso, = ab.carregar_casos(raiz)
    selecao = ab.selecionar_anaconda(caso, ORCAMENTO, tmp_path / "trabalho")
    numeros = {numero for _, numero in selecao.linhas}
    # C4: a `}` sozinha do fim do método não é enviada.
    assert set(range(primeira, primeira + 3)) <= numeros and len(numeros) < 12
    assert ab.calcular_metricas(selecao, caso, len)["completo"] is True


def test_cli_grava_json_e_imprime_resumo_markdown(tmp_path, capsys):
    raiz, saida = tmp_path / "raiz", tmp_path / "saida.json"
    caso_python(raiz)
    assert ab.main([str(raiz), str(saida), "--budget-bytes", str(ORCAMENTO)]) == 0
    impresso = capsys.readouterr().out
    assert "# A/B de contexto (orçamento 3000 bytes" in impresso and "| anaconda | 1 | 0 |" in impresso
    gravado = json.loads(saida.read_text(encoding="utf-8"))
    assert gravado["orcamento_bytes"] == ORCAMENTO and gravado["ambiente"]["metodo_tokens"] in {
        "bytes/4", "tiktoken:cl100k_base"}
    assert [caso["id"] for caso in gravado["casos"]] == ["py-1"]


def test_caso_sem_essenciais_no_gabarito_e_rejeitado(tmp_path):
    raiz = tmp_path / "raiz"
    caso_python(raiz)
    (raiz / "gabarito.jsonl").write_text(json.dumps({"id": "py-1", "essenciais": {}}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="sem linhas essenciais"):
        ab.carregar_casos(raiz)
