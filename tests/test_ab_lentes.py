"""Mede o medidor offline de seleção de lentes com casos sintéticos mínimos, sem provedor."""
import importlib.util
import json
from pathlib import Path

import pytest

from anaconda_harness import lenses


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_lentes.py"
_SPEC = importlib.util.spec_from_file_location("ab_lentes", SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)

INJECAO_PY = "import os\n\ndef gerar(nome):\n    os.system('convert ' + nome)\n"
PICKLE_PY = "import pickle\n\ndef ler(dados):\n    return pickle.loads(dados)\n"
NEUTRO_PY = "def somar(a, b):\n    return a + b\n"


def _jsonl(caminho, linhas):
    caminho.write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in linhas), encoding="utf-8")


def montar(raiz, casos):
    """casos: lista de (id, linguagem, {caminho_relativo: texto}, gabarito sem id)."""
    entradas, gabaritos = [], []
    for ident, linguagem, arquivos, gabarito in casos:
        caminhos = []
        for relativo, texto in arquivos.items():
            alvo = raiz / "casos" / ident / relativo
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_bytes(texto.encode("utf-8"))
            caminhos.append(f"casos/{ident}/{relativo}")
        entradas.append({"id": ident, "linguagem": linguagem, "arquivos": caminhos})
        if gabarito is not None:
            gabaritos.append({"id": ident, **gabarito})
    _jsonl(raiz / "casos.jsonl", entradas)
    _jsonl(raiz / "gabarito.jsonl", gabaritos)
    return raiz


def pos(familia, dificil=False):
    return {"positivo": True, "familia": familia, "dificil": dificil}


def neg(isca, dificil=False):
    return {"positivo": False, "familia_isca": isca, "dificil": dificil}


def res(positivo, esperada, selecionadas, *, indice=False, isca=None, bytes_foco=0, linguagem="python",
        familia="f", dificil=False):
    """Resultado de caso no mesmo formato que avaliar_caso devolve."""
    return ab.resultado_caso("c", linguagem, positivo, familia, dificil, esperada, isca,
                             list(selecionadas), indice, bytes_foco)


# --- mapeamento família -> lente -------------------------------------------------------------

def test_mapa_familias_cobre_as_cinco_e_existe_no_produto():
    assert ab.FAMILIA_LENTE == {"injecao": "injecao", "travessia_caminho": "caminho",
                                "desserializacao_insegura": "desserializacao",
                                "ssrf_xxe_redirect": "ssrf_xxe_redirect", "segredos_exposicao": "segredos"}
    ids = {l.id for l in lenses.carregar()}
    for familia in ab.FAMILIA_LENTE:
        assert ab.lente_da_familia(familia) in ids


def test_familia_desconhecida_falha_com_mensagem_clara():
    with pytest.raises(ValueError, match="Família desconhecida.*xss"):
        ab.lente_da_familia("xss")


def test_familia_sem_lente_no_produto_falha(monkeypatch):
    monkeypatch.setattr(ab, "FAMILIA_LENTE", {**ab.FAMILIA_LENTE, "nova": "lente_inexistente"})
    with pytest.raises(ValueError, match="lente_inexistente"):
        ab.lente_da_familia("nova")


# --- carga e caminhos neutros ----------------------------------------------------------------

def test_chaves_neutras_sem_id_nem_pasta_do_caso(tmp_path):
    raiz = montar(tmp_path / "holdout-xyz", [
        ("caso-secreto-7", "typescript", {"src/x.ts": "let a = 1;\n", "handler.ts": "let b = 2;\n"}, pos("injecao"))])
    [caso] = ab.carregar_casos(raiz)
    assert sorted(caso.arquivos) == ["handler.ts", "src/x.ts"]
    for chave in caso.arquivos:
        assert "caso-secreto-7" not in chave and "holdout" not in chave and "casos" not in chave


def test_le_bytes_utf8_sem_traduzir_quebras(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"m.py": "x = 'é'\r\ny = 2\r\n"}, pos("injecao"))])
    [caso] = ab.carregar_casos(raiz)
    assert caso.arquivos["m.py"] == "x = 'é'\r\ny = 2\r\n"


def test_arquivo_ausente_falha_com_mensagem_clara(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"m.py": NEUTRO_PY}, pos("injecao"))])
    (raiz / "casos" / "a" / "m.py").unlink()
    with pytest.raises(ValueError, match="Arquivo ausente.*a.*m.py"):
        ab.carregar_casos(raiz)


def test_gabarito_ausente_falha_com_mensagem_clara(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"m.py": NEUTRO_PY}, pos("injecao")),
                             ("b", "python", {"m.py": NEUTRO_PY}, None)])
    with pytest.raises(ValueError, match="Gabarito ausente.*'b'"):
        ab.carregar_casos(raiz)


def test_familia_desconhecida_no_gabarito_falha(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"m.py": NEUTRO_PY}, pos("xss"))])
    with pytest.raises(ValueError, match="Família desconhecida"):
        ab.carregar_casos(raiz)


def test_arquivo_fora_da_pasta_do_caso_falha(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"m.py": NEUTRO_PY}, pos("injecao"))])
    (raiz / "solto.py").write_text(NEUTRO_PY, encoding="utf-8")
    _jsonl(raiz / "casos.jsonl", [{"id": "a", "linguagem": "python", "arquivos": ["solto.py"]}])
    with pytest.raises(ValueError, match="pasta do caso"):
        ab.carregar_casos(raiz)


# --- avaliação de um caso pelo caminho do produto ---------------------------------------------

def test_avaliar_caso_usa_selecionar_e_foco_do_produto(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"m.py": INJECAO_PY, "p.py": PICKLE_PY}, pos("injecao"))])
    [caso] = ab.carregar_casos(raiz)
    r = ab.avaliar_caso(caso)
    escolha = lenses.selecionar(caso.arquivos)
    assert r["selecionadas"] == [l.id for l in escolha.lentes] == ["injecao", "desserializacao"]
    assert r["acerto"] and r["coberto"] and r["extras"] == 1 and r["indice"] is False
    texto = lenses.foco([lenses.lente(i) for i in r["selecionadas"]], indice=escolha.indice)
    assert r["bytes_foco"] == len(texto.encode("utf-8"))


def test_avaliar_caso_sem_sinal_cai_no_indice_e_fica_coberto(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"m.py": NEUTRO_PY}, pos("segredos_exposicao"))])
    r = ab.avaliar_caso(ab.carregar_casos(raiz)[0])
    assert r["selecionadas"] == [] and r["indice"] is True
    assert not r["acerto"] and r["coberto"] and r["extras"] == 0
    assert r["bytes_foco"] == len(lenses.texto_indice().encode("utf-8"))


def test_avaliar_caso_sem_linguagem_suportada_nao_tem_indice(tmp_path):
    raiz = montar(tmp_path, [("a", "python", {"notas.txt": "nada"}, pos("injecao"))])
    r = ab.avaliar_caso(ab.carregar_casos(raiz)[0])
    assert r["indice"] is False and not r["coberto"] and r["bytes_foco"] == 0


# --- métricas em exemplos calculados à mão ----------------------------------------------------

def test_resultado_caso_acerto_coberto_extras_e_iscas():
    certo = res(True, "injecao", ["injecao"])
    assert (certo["acerto"], certo["coberto"], certo["extras"]) == (True, True, 0)
    errado = res(True, "injecao", ["caminho", "segredos"])
    assert (errado["acerto"], errado["coberto"], errado["extras"]) == (False, False, 2)
    indice = res(True, "injecao", [], indice=True)
    assert (indice["acerto"], indice["coberto"]) == (False, True)
    isca = res(False, None, ["caminho"], isca="caminho")
    assert isca["falso_alarme_qualquer"] and isca["falso_alarme_isca"] and isca["extras"] == 1
    outra = res(False, None, ["segredos"], isca="caminho")
    assert outra["falso_alarme_qualquer"] and not outra["falso_alarme_isca"]
    limpo = res(False, None, [], isca="caminho", indice=True)
    assert not limpo["falso_alarme_qualquer"] and not limpo["falso_alarme_isca"]


def test_metricas_exemplo_calculado_a_mao():
    resultados = [
        res(True, "injecao", ["injecao"], bytes_foco=100),                      # acerto limpo
        res(True, "caminho", ["caminho", "segredos"], bytes_foco=300),          # acerto + 1 extra
        res(True, "segredos", [], indice=True, bytes_foco=50),                  # só índice: coberto
        res(True, "desserializacao", ["injecao"], bytes_foco=200),              # erro: 1 extra
        res(False, None, [], isca="injecao", indice=True, bytes_foco=40),       # negativo limpo
        res(False, None, ["injecao"], isca="injecao", bytes_foco=100),          # alarme na isca
        res(False, None, ["caminho", "segredos"], isca="injecao", bytes_foco=160),  # alarme fora da isca
    ]
    m = ab.metricas(resultados)
    assert (m["casos"], m["positivos"], m["negativos"]) == (7, 4, 3)
    assert (m["acerto"], m["coberto"]) == (2, 3)
    assert m["extras_total"] == 2 and m["extras_por_caso"] == 0.5
    assert (m["falso_alarme_qualquer"], m["falso_alarme_isca"]) == (2, 1)
    assert m["lentes_selecionadas"] == 7
    assert m["precisao_lentes"] == round(2 / 7, 4)
    assert m["recall"] == 0.5
    p, r = 2 / 7, 0.5
    assert m["f1"] == round(2 * p * r / (p + r), 4)
    assert m["investigacao_certa"] == 2 and m["fracao_investigacao_certa"] == round(2 / 7, 4)
    assert m["bytes_foco_medio_positivos"] == 162.5
    assert m["bytes_foco_medio_negativos"] == 100.0


def test_metricas_sem_positivos_ou_sem_selecao_nao_divide_por_zero():
    m = ab.metricas([res(False, None, [], isca="injecao")])
    assert m["recall"] is None and m["precisao_lentes"] is None and m["f1"] is None
    assert m["bytes_foco_medio_positivos"] is None and m["extras_por_caso"] is None
    assert m["investigacao_certa"] == 1


def test_agregar_por_familia_linguagem_e_dificil():
    resultados = [res(True, "injecao", ["injecao"], familia="injecao", linguagem="go", dificil=True),
                  res(False, None, ["injecao"], isca="injecao", familia="injecao", linguagem="java"),
                  res(True, "caminho", [], familia="travessia_caminho", linguagem="go")]
    a = ab.agregar(resultados)
    assert a["geral"]["casos"] == 3
    assert sorted(a["por_familia"]) == ["injecao", "travessia_caminho"]
    assert a["por_familia"]["injecao"]["falso_alarme_isca"] == 1
    assert a["por_linguagem"]["go"]["positivos"] == 2 and a["por_linguagem"]["go"]["acerto"] == 1
    assert sorted(a["por_dificil"]) == ["false", "true"]
    assert a["por_dificil"]["true"]["acerto"] == 1


# --- saída ------------------------------------------------------------------------------------

def test_main_gera_json_deterministico_e_resumo(tmp_path, capsys):
    raiz = montar(tmp_path / "raiz", [
        ("p1", "python", {"m.py": INJECAO_PY}, pos("injecao")),
        ("p2", "python", {"p.py": PICKLE_PY}, pos("desserializacao_insegura", dificil=True)),
        ("n1", "python", {"m.py": NEUTRO_PY}, neg("injecao"))])
    primeira, segunda = tmp_path / "a.json", tmp_path / "b.json"
    assert ab.main([str(raiz), str(primeira)]) == 0
    resumo = capsys.readouterr().out
    assert ab.main([str(raiz), str(segunda)]) == 0
    assert primeira.read_bytes() == segunda.read_bytes()
    dados = json.loads(primeira.read_text(encoding="utf-8"))
    assert [c["id"] for c in dados["casos"]] == ["n1", "p1", "p2"]
    assert dados["agregados"]["geral"]["acerto"] == 2
    assert str(tmp_path) not in primeira.read_text(encoding="utf-8")
    assert "| geral |" in resumo and "precisão" in resumo


def test_esgotado_relatado_por_caso_e_agregado_sem_mudar_metricas(tmp_path, monkeypatch):
    raiz = montar(tmp_path / "raiz", [
        ("p1", "python", {"m.py": INJECAO_PY}, pos("injecao")),
        ("n1", "python", {"m.py": NEUTRO_PY}, neg("injecao"))])
    normal = ab.medir(raiz)
    assert [c["esgotado"] for c in normal["casos"]] == [False, False]
    assert normal["agregados"]["geral"]["esgotado"] == 0
    assert "esgotado (falha aberta): 0/2 casos" in ab.resumo_markdown(normal)
    monkeypatch.setattr(lenses, "ORCAMENTO_TRABALHO", 1)
    esgotado = ab.medir(raiz)
    assert [c["esgotado"] for c in esgotado["casos"]] == [True, True]
    assert esgotado["agregados"]["geral"]["esgotado"] == 2
    assert esgotado["agregados"]["por_familia"]["injecao"]["esgotado"] == 2
    sem = {k: v for k, v in esgotado["agregados"]["geral"].items() if k != "esgotado"}
    refeito = ab.metricas([{**c, "esgotado": False} for c in esgotado["casos"]])
    assert sem == {k: v for k, v in refeito.items() if k != "esgotado"}
