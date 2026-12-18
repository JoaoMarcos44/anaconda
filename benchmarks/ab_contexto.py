"""Medidor A/B offline do contexto de investigação: ANACONDA contra alternativas sem ANACONDA.

Uso: ab_contexto.py <raiz> <saida.json> [--budget-bytes N]

A raiz contém `casos.jsonl`, `gabarito.jsonl` e `casos/<id>/<arquivos>`. Nenhum provedor é chamado.

Braço `anaconda`: cada caso vira um repositório Git de um commit (`experiment_data.fixture_repository`)
e a pergunta passa por `conversation.Conversation.ask`, o mesmo método que o console usa. Ele chama
`_bind` (-> `_question_target`, `_build_context`, `_targeted_context`, recortes por linguagem),
monta o `Prompt` e aplica `Prompt.fit_history` (que pode trocar o contexto por um menor).
Só `Prompt.submit` é trocado por uma captura, de modo que o provedor nunca é consultado. O conjunto de
(arquivo, linha) vem de `SourceContext.paths/lines/reference_paths` do contexto que seguiria no prompt
e os bytes vêm de `SourceContext.text`. Nada da seleção é reimplementado aqui.

Convenções das métricas:
- relevantes efetivos = `relevantes` união `essenciais` (uma linha essencial também é relevante);
- `bytes` é o texto de código enviado: no braço anaconda, o `SourceContext.text` real, com o
  enquadramento JSON; nos demais, as linhas selecionadas unidas por quebra de linha. `bytes_linhas` é
  o texto das linhas selecionadas sem enquadramento, igual nos quatro braços, para comparação justa;
- uma falha do braço anaconda conta como seleção vazia (recall 0) e o erro fica registrado.
"""
import argparse
from dataclasses import dataclass, field
import importlib.util
from itertools import groupby
import json
from pathlib import Path
import shutil
import statistics
import sys
import tempfile
from unittest.mock import patch

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import physical_lines


ORCAMENTO_PADRAO = 32_000
ESCOPO = "."
JANELA_GREP = 15
BRACOS = ("anaconda", "arquivo_alvo", "todos_arquivos", "grep_janela")
MODULOS_OPCIONAIS = ("tiktoken", "tree_sitter", "tree_sitter_go", "tree_sitter_rust", "tree_sitter_typescript")


@dataclass(frozen=True)
class Caso:
    id: str
    linguagem: str
    arquivos: dict[str, str]
    consulta: str
    alvo_arquivo: str
    alvo_simbolo: str
    defeito: str
    essenciais: frozenset[tuple[str, int]]
    relevantes: frozenset[tuple[str, int]]


@dataclass(frozen=True)
class Selecao:
    linhas: frozenset[tuple[str, int]] = frozenset()
    texto: str = ""
    texto_linhas: str = ""
    extras: dict = field(default_factory=dict)


def _ler_jsonl(caminho):
    with caminho.open(encoding="utf-8") as fluxo:
        return [json.loads(linha) for linha in fluxo if linha.strip()]


def _pares(mapa):
    return frozenset((arquivo, int(linha)) for arquivo, linhas in mapa.items() for linha in linhas)


def carregar_casos(raiz):
    """Lê o contrato fixo de entrada e valida o que o medidor precisa para calcular as métricas."""
    gabaritos = {linha["id"]: linha for linha in _ler_jsonl(raiz / "gabarito.jsonl")}
    casos = []
    for linha in _ler_jsonl(raiz / "casos.jsonl"):
        gabarito = gabaritos.get(linha["id"])
        if gabarito is None or not gabarito.get("essenciais"):
            raise ValueError(f"Caso {linha['id']} sem gabarito ou sem linhas essenciais.")
        pasta = raiz / "casos" / linha["id"]
        arquivos = {nome: (pasta / nome).read_bytes().decode("utf-8") for nome in linha["files"]}
        casos.append(Caso(
            linha["id"], linha["language"], arquivos, linha["query"],
            linha["target"]["file"], linha["target"]["symbol"], gabarito.get("defeito", ""),
            _pares(gabarito["essenciais"]), _pares(gabarito.get("relevantes", {})),
        ))
    return casos


def _linhas_do_arquivo(arquivo, texto):
    return {(arquivo, numero) for numero in range(1, len(physical_lines(texto)) + 1)}


def _texto_das_linhas(linhas, arquivos):
    saida = []
    for arquivo, grupo in groupby(sorted(linhas), key=lambda par: par[0]):
        fisicas = physical_lines(arquivos[arquivo])
        saida.extend(fisicas[numero - 1] for _, numero in grupo)
    return "\n".join(saida)


def _selecao_simples(linhas, arquivos, texto=None):
    texto_linhas = _texto_das_linhas(linhas, arquivos)
    return Selecao(frozenset(linhas), texto_linhas if texto is None else texto, texto_linhas)


def selecionar_arquivo_alvo(caso):
    return _selecao_simples(_linhas_do_arquivo(caso.alvo_arquivo, caso.arquivos[caso.alvo_arquivo]), caso.arquivos)


def selecionar_todos_arquivos(caso):
    linhas = set()
    for arquivo, texto in caso.arquivos.items():
        linhas |= _linhas_do_arquivo(arquivo, texto)
    return _selecao_simples(linhas, caso.arquivos)


def _agulha(caso):
    """Procura o símbolo literal; se nada contém, tenta só o último componente de `Classe.metodo`."""
    for agulha in (caso.alvo_simbolo, caso.alvo_simbolo.replace("::", ".").rsplit(".", 1)[-1]):
        if any(agulha in texto for texto in caso.arquivos.values()):
            return agulha
    return caso.alvo_simbolo


def selecionar_grep_janela(caso):
    agulha, linhas = _agulha(caso), set()
    for arquivo, texto in caso.arquivos.items():
        fisicas = physical_lines(texto)
        for numero, conteudo in enumerate(fisicas, 1):
            if agulha in conteudo:
                inicio, fim = max(1, numero - JANELA_GREP), min(len(fisicas), numero + JANELA_GREP)
                linhas |= {(arquivo, atual) for atual in range(inicio, fim + 1)}
    return _selecao_simples(linhas, caso.arquivos)


def linhas_do_contexto(contexto, arquivos):
    """Traduz `SourceContext` em (arquivo, linha). Prefere `lines_by_path`, em que `None` é o arquivo inteiro;
    sem ele (braços antigos), `lines` vazio ou referência integral também valem o arquivo inteiro."""
    por_arquivo = getattr(contexto, "lines_by_path", None)
    if por_arquivo is None:
        por_arquivo = tuple((caminho, None if not contexto.lines or caminho in contexto.reference_paths
                             else contexto.lines) for caminho in contexto.paths)
    linhas = set()
    for caminho, numeros in por_arquivo:
        if caminho not in arquivos:
            raise ValueError(f"O contexto citou um arquivo fora do caso: {caminho}")
        if numeros is None:
            linhas |= _linhas_do_arquivo(caminho, arquivos[caminho])
        else:
            linhas |= {(caminho, numero) for numero in numeros}
    return linhas


def _capturar_envio(capturas):
    def capturar(prompt, settings, *, authorized=False, data_dir=None):
        capturas.append(prompt)
        return "Resposta local.", None, {}

    return capturar


def selecionar_anaconda(caso, orcamento, pasta):
    """Monta o contexto pelo caminho real da conversa, sem consultar provedor."""
    pasta.mkdir(parents=True, exist_ok=True)
    repo = pasta / "repo"
    fixture_repository(repo, dict(caso.arquivos), f"Caso {caso.id}")
    capturas = []
    origem = GitScope(repo, ESCOPO, pasta / "perfil")
    with patch.object(Prompt, "submit", _capturar_envio(capturas)):
        Conversation().ask(caso.consulta, ChatSettings(budget=orcamento), origem, confirm=lambda _contexto: True)
    contexto = capturas[-1].sources
    if contexto is None:
        raise ValueError("A conversa não montou contexto de código para a pergunta.")
    linhas = linhas_do_contexto(contexto, caso.arquivos)
    extras = {"caminhos": list(contexto.paths), "recorte": bool(contexto.lines),
              "bytes_prompt": capturas[-1].size()}
    return Selecao(frozenset(linhas), contexto.text, _texto_das_linhas(linhas, caso.arquivos), extras)


def contador_de_tokens():
    """Use a cached cl100k_base vocabulary or estimate one token per four UTF-8 bytes."""
    if importlib.util.find_spec("tiktoken") is not None:
        try:
            import tiktoken
            from tiktoken import load

            # The tokenizer downloads its vocabulary on a cache miss, even for a local benchmark.
            with patch.object(load, "read_file", side_effect=FileNotFoundError):
                encoding = tiktoken.get_encoding("cl100k_base")
        except (ImportError, OSError, ValueError, AttributeError):
            pass
        else:
            return (lambda text: len(encoding.encode(text, disallowed_special=()))), "tiktoken:cl100k_base"
    return (lambda text: -(-len(text.encode("utf-8")) // 4)), "bytes/4"


def _razao(parte, total):
    return len(parte) / len(total) if total else 0.0


def calcular_metricas(selecao, caso, contar_tokens):
    relevantes = caso.relevantes | caso.essenciais
    recall_essenciais = _razao(selecao.linhas & caso.essenciais, caso.essenciais)
    return {
        "recall_essenciais": recall_essenciais,
        "recall_relevantes": _razao(selecao.linhas & relevantes, relevantes),
        "precisao_relevantes": _razao(selecao.linhas & relevantes, selecao.linhas),
        "completo": recall_essenciais == 1,
        "linhas": len(selecao.linhas),
        "bytes": len(selecao.texto.encode("utf-8")),
        "bytes_linhas": len(selecao.texto_linhas.encode("utf-8")),
        "tokens_aprox": contar_tokens(selecao.texto),
        **selecao.extras,
    }


def _medir_braco(selecionar, caso, contar_tokens):
    try:
        return calcular_metricas(selecionar(), caso, contar_tokens)
    except Exception as erro:  # um braço que falha não pode abortar o lote
        return {**calcular_metricas(Selecao(), caso, contar_tokens), "erro": f"{type(erro).__name__}: {erro}"}


def medir_caso(caso, orcamento, contar_tokens):
    with tempfile.TemporaryDirectory(prefix="ab-contexto-", ignore_cleanup_errors=True) as pasta:
        selecionadores = {
            "anaconda": lambda: selecionar_anaconda(caso, orcamento, Path(pasta)),
            "arquivo_alvo": lambda: selecionar_arquivo_alvo(caso),
            "todos_arquivos": lambda: selecionar_todos_arquivos(caso),
            "grep_janela": lambda: selecionar_grep_janela(caso),
        }
        bracos = {nome: _medir_braco(selecionar, caso, contar_tokens) for nome, selecionar in selecionadores.items()}
    return {"id": caso.id, "linguagem": caso.linguagem, "defeito": caso.defeito, "bracos": bracos}


def _por_completo(total, completos):
    return round(total / completos, 1) if completos else None


def agregar_braco(linhas):
    completos = sum(linha["completo"] for linha in linhas)
    total_bytes, total_tokens = sum(l["bytes"] for l in linhas), sum(l["tokens_aprox"] for l in linhas)
    return {
        "casos": len(linhas),
        "falhas": sum("erro" in linha for linha in linhas),
        "recall_essenciais_medio": statistics.fmean(l["recall_essenciais"] for l in linhas),
        "recall_relevantes_medio": statistics.fmean(l["recall_relevantes"] for l in linhas),
        "precisao_relevantes_media": statistics.fmean(l["precisao_relevantes"] for l in linhas),
        "completos": completos,
        "fracao_completos": completos / len(linhas),
        "bytes_total": total_bytes,
        "bytes_linhas_total": sum(l["bytes_linhas"] for l in linhas),
        "tokens_total": total_tokens,
        "bytes_por_caso_completo": _por_completo(total_bytes, completos),
        "tokens_por_caso_completo": _por_completo(total_tokens, completos),
    }


def agregar(resultados):
    def por_braco(subconjunto):
        return {braco: agregar_braco([r["bracos"][braco] for r in subconjunto]) for braco in BRACOS}

    linguagens = sorted({r["linguagem"] for r in resultados})
    return {"geral": por_braco(resultados),
            "por_linguagem": {lang: por_braco([r for r in resultados if r["linguagem"] == lang]) for lang in linguagens}}


def ambiente(metodo_tokens):
    return {
        "python": sys.version.split()[0],
        "metodo_tokens": metodo_tokens,
        "modulos": {nome: importlib.util.find_spec(nome) is not None for nome in MODULOS_OPCIONAIS},
        "java": shutil.which("java") is not None,
    }


def _tabela(titulo, agregados):
    linhas = [f"### {titulo}", "",
              "| braço | casos | falhas | recall ess. | recall rel. | precisão | completos | bytes | bytes linhas | tokens | bytes/completo |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for braco, a in agregados.items():
        por_completo = "-" if a["bytes_por_caso_completo"] is None else f"{a['bytes_por_caso_completo']:.0f}"
        linhas.append(
            f"| {braco} | {a['casos']} | {a['falhas']} | {a['recall_essenciais_medio']:.3f} "
            f"| {a['recall_relevantes_medio']:.3f} | {a['precisao_relevantes_media']:.3f} "
            f"| {a['completos']}/{a['casos']} ({a['fracao_completos']:.0%}) | {a['bytes_total']} "
            f"| {a['bytes_linhas_total']} | {a['tokens_total']} | {por_completo} |")
    return "\n".join(linhas)


def resumo_markdown(resultado):
    contexto = resultado["ambiente"]
    ausentes = [nome for nome, existe in contexto["modulos"].items() if not existe and nome != "tiktoken"]
    partes = [f"# A/B de contexto (orçamento {resultado['orcamento_bytes']} bytes; tokens: {contexto['metodo_tokens']})", ""]
    if ausentes:
        partes += [f"Aviso: módulos ausentes ({', '.join(ausentes)}); recortes que dependem deles degradam "
                   "para o arquivo inteiro ou falham.", ""]
    partes.append(_tabela("Geral", resultado["agregados"]["geral"]))
    for linguagem, agregados in resultado["agregados"]["por_linguagem"].items():
        partes += ["", _tabela(linguagem, agregados)]
    return "\n".join(partes)


def medir(raiz, orcamento):
    contar_tokens, metodo = contador_de_tokens()
    resultados = [medir_caso(caso, orcamento, contar_tokens) for caso in carregar_casos(raiz)]
    return {"orcamento_bytes": orcamento, "ambiente": ambiente(metodo), "casos": resultados,
            "agregados": agregar(resultados)}


def main(argumentos=None):
    analisador = argparse.ArgumentParser(description="Medidor A/B offline do contexto do ANACONDA.")
    analisador.add_argument("raiz", type=Path)
    analisador.add_argument("saida", type=Path)
    analisador.add_argument("--budget-bytes", type=int, default=ORCAMENTO_PADRAO)
    opcoes = analisador.parse_args(argumentos)
    resultado = medir(opcoes.raiz, opcoes.budget_bytes)
    opcoes.saida.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # o resumo tem acentos; o console do Windows não usa UTF-8
    print(resumo_markdown(resultado))
    return 0


if __name__ == "__main__":
    sys.exit(main())
