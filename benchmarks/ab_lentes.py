"""Medidor offline e congelado da seleção automática de lentes do ANACONDA.

Uso: ab_lentes.py <raiz> <saida.json>

A raiz contém `casos.jsonl` ({id, linguagem, arquivos: [caminhos relativos à raiz]}) e `gabarito.jsonl`
({id, positivo, familia | familia_isca, dificil}). Nenhum provedor, rede ou modelo é chamado.

Caminho do produto replicado (o mesmo de `--lentes-auto` na CLI):
- `anaconda_harness/cli.py:147` `_lens_selection`: `lenses.selecionar(read_inventory(index, ...).files)`, onde
  `Snapshot.files` é {caminho relativo ao repositório (POSIX) -> texto UTF-8 do blob} (`snapshot.py:349-389`).
  Aqui cada arquivo é lido em bytes e decodificado em UTF-8, sem tradução de quebras, e a chave é o caminho
  relativo à pasta do próprio caso (`handler.py`, `src/x.ts`): nunca contém o id do caso nem a pasta do holdout.
- `cli.py:152` os ids das lentes são `[item.id for item in escolha.lentes]` e `escolha.indice` segue adiante;
  `cli.py:258-261` sem `--lente` explícita, `lens_ids` é exatamente essa lista.
- `cli.py:156` `_prompt_focus`: `lenses.foco([lenses.lente(i) for i in lens_ids], indice=use_index)`.
- `lenses.py:312` `indice = bool(arquivos) and not escolhidas`; `lenses.py:338-339` com nenhuma lente e
  `indice=True` o foco é `texto_indice()`, que lista TODAS as lentes de `carregar()`.
Diferença conhecida: os limites de `read_inventory` (tamanho, binário, codificação) não são aplicados; um
arquivo que não decodifica em UTF-8 é erro aqui.

Definições (resultado por caso em `resultado_caso`, agregados em `metricas`):
- acerto (positivo): a lente da família esperada está entre as selecionadas;
- coberto (positivo): acerto OU `Selecao.indice` verdadeiro (nenhuma lente e ao menos um arquivo de linguagem
  suportada: o índice compacto com todas as lentes vai no prompt);
- extras: lentes selecionadas diferentes da esperada (em negativo, todas são extras);
  `extras_por_caso` é a média sobre os positivos;
- falso_alarme_qualquer (negativo): ao menos uma lente selecionada;
- falso_alarme_isca (negativo): a lente da família-isca está selecionada;
- precisao_lentes = acertos nos positivos / total de lentes selecionadas em todos os casos;
  recall = acertos / positivos; f1 = média harmônica das duas;
- investigacao_certa = (positivos com acerto e 0 extras + negativos sem lente) / casos;
- bytes_foco = bytes UTF-8 do texto de `lenses.foco`; média separada para positivos e negativos;
- esgotado: `Selecao.esgotado` (orçamento de trabalho esgotado: todas as lentes, falha aberta); só relatado,
  não entra em nenhuma outra métrica.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import statistics
import sys
from dataclasses import dataclass

from anaconda_harness import lenses


FAMILIA_LENTE = {
    "injecao": "injecao",
    "travessia_caminho": "caminho",
    "desserializacao_insegura": "desserializacao",
    "ssrf_xxe_redirect": "ssrf_xxe_redirect",
    "segredos_exposicao": "segredos",
}
CASAS = 4


@dataclass(frozen=True)
class Caso:
    id: str
    linguagem: str
    arquivos: dict[str, str]
    positivo: bool
    familia: str
    dificil: bool


def lente_da_familia(familia: str) -> str:
    """Traduz a família do gabarito para o id da lente; falha se a lente não existir no produto."""
    if familia not in FAMILIA_LENTE:
        raise ValueError(f"Família desconhecida no gabarito: {familia!r}")
    ident = FAMILIA_LENTE[familia]
    if ident not in {item.id for item in lenses.carregar()}:
        raise ValueError(f"A família {familia!r} aponta para a lente {ident!r}, ausente em lenses.carregar().")
    return ident


def _ler_jsonl(caminho: Path) -> list[dict]:
    if not caminho.is_file():
        raise ValueError(f"Arquivo ausente: {caminho.name}")
    with caminho.open(encoding="utf-8") as fluxo:
        return [json.loads(linha) for linha in fluxo if linha.strip()]


def _chave_neutra(ident: str, relativo: str) -> str:
    """Caminho relativo à pasta do caso (o componente igual ao id); recusa saídas da pasta."""
    partes = PurePosixPath(relativo.replace("\\", "/")).parts
    if ident not in partes[:-1] or ".." in partes:
        raise ValueError(f"Caso {ident!r}: {relativo!r} está fora da pasta do caso.")
    resto = partes[partes.index(ident) + 1:]
    if ident in resto:
        raise ValueError(f"Caso {ident!r}: o caminho neutro {'/'.join(resto)!r} ainda contém o id do caso.")
    return "/".join(resto)


def _ler_arquivos(raiz: Path, ident: str, relativos: list[str]) -> dict[str, str]:
    arquivos = {}
    for relativo in relativos:
        chave = _chave_neutra(ident, relativo)
        caminho = raiz / relativo
        if not caminho.is_file():
            raise ValueError(f"Arquivo ausente no caso {ident!r}: {relativo}")
        if chave in arquivos:
            raise ValueError(f"Caso {ident!r}: caminho neutro repetido {chave!r}.")
        arquivos[chave] = caminho.read_bytes().decode("utf-8")
    return arquivos


def carregar_casos(raiz: Path) -> list[Caso]:
    raiz = Path(raiz)
    gabaritos = {linha["id"]: linha for linha in _ler_jsonl(raiz / "gabarito.jsonl")}
    casos = []
    for linha in _ler_jsonl(raiz / "casos.jsonl"):
        ident = linha["id"]
        if ident not in gabaritos:
            raise ValueError(f"Gabarito ausente para o caso {ident!r}.")
        gabarito = gabaritos[ident]
        positivo = gabarito["positivo"]
        if type(positivo) is not bool or type(gabarito["dificil"]) is not bool:
            raise ValueError(f"Gabarito inválido para o caso {ident!r}: positivo/dificil devem ser booleanos.")
        familia = gabarito.get("familia") if positivo else gabarito.get("familia_isca")
        if familia is None:
            raise ValueError(f"Gabarito do caso {ident!r} sem {'familia' if positivo else 'familia_isca'}.")
        lente_da_familia(familia)
        casos.append(Caso(ident, linha["linguagem"], _ler_arquivos(raiz, ident, linha["arquivos"]),
                          positivo, familia, gabarito["dificil"]))
    return sorted(casos, key=lambda c: c.id)


def resultado_caso(ident: str, linguagem: str, positivo: bool, familia: str, dificil: bool,
                   esperada: str | None, isca: str | None, selecionadas: list[str], indice: bool,
                   bytes_foco: int, esgotado: bool = False) -> dict:
    acerto = positivo and esperada in selecionadas
    return {
        "id": ident, "linguagem": linguagem, "positivo": positivo, "familia": familia, "dificil": dificil,
        "esperada": esperada, "isca": isca, "selecionadas": selecionadas, "indice": indice,
        "acerto": acerto,
        "coberto": positivo and (acerto or indice),
        "extras": sum(1 for i in selecionadas if i != esperada),
        "falso_alarme_qualquer": not positivo and bool(selecionadas),
        "falso_alarme_isca": not positivo and isca in selecionadas,
        "bytes_foco": bytes_foco,
        "esgotado": esgotado,
    }


def avaliar_caso(caso: Caso) -> dict:
    escolha = lenses.selecionar(dict(caso.arquivos))                      # cli.py:147
    ids = [item.id for item in escolha.lentes]                            # cli.py:152
    texto = lenses.foco([lenses.lente(i) for i in ids], indice=escolha.indice)  # cli.py:156
    lente = lente_da_familia(caso.familia)
    return resultado_caso(caso.id, caso.linguagem, caso.positivo, caso.familia, caso.dificil,
                          lente if caso.positivo else None, None if caso.positivo else lente,
                          ids, escolha.indice, len(texto.encode("utf-8")), escolha.esgotado)


def _razao(a, b):
    return round(a / b, CASAS) if b else None


def _media(valores):
    return round(statistics.fmean(valores), CASAS) if valores else None


def metricas(resultados: list[dict]) -> dict:
    positivos = [r for r in resultados if r["positivo"]]
    negativos = [r for r in resultados if not r["positivo"]]
    acerto = sum(r["acerto"] for r in positivos)
    selecionadas = sum(len(r["selecionadas"]) for r in resultados)
    extras = sum(r["extras"] for r in positivos)
    precisao, recall = _razao(acerto, selecionadas), _razao(acerto, len(positivos))
    p, r_ = (acerto / selecionadas if selecionadas else None), (acerto / len(positivos) if positivos else None)
    f1 = round(2 * p * r_ / (p + r_), CASAS) if p is not None and r_ is not None and p + r_ else None
    certas = (sum(1 for r in positivos if r["acerto"] and r["extras"] == 0)
              + sum(1 for r in negativos if not r["selecionadas"]))
    return {
        "casos": len(resultados), "positivos": len(positivos), "negativos": len(negativos),
        "acerto": acerto, "coberto": sum(r["coberto"] for r in positivos),
        "extras_total": extras, "extras_por_caso": _razao(extras, len(positivos)),
        "falso_alarme_qualquer": sum(r["falso_alarme_qualquer"] for r in negativos),
        "falso_alarme_isca": sum(r["falso_alarme_isca"] for r in negativos),
        "lentes_selecionadas": selecionadas, "precisao_lentes": precisao, "recall": recall, "f1": f1,
        "investigacao_certa": certas, "fracao_investigacao_certa": _razao(certas, len(resultados)),
        "bytes_foco_medio_positivos": _media([r["bytes_foco"] for r in positivos]),
        "bytes_foco_medio_negativos": _media([r["bytes_foco"] for r in negativos]),
        "esgotado": sum(1 for r in resultados if r.get("esgotado")),
    }


def _por(resultados, chave):
    grupos = sorted({chave(r) for r in resultados})
    return {g: metricas([r for r in resultados if chave(r) == g]) for g in grupos}


def agregar(resultados: list[dict]) -> dict:
    return {"geral": metricas(resultados),
            "por_familia": _por(resultados, lambda r: r["familia"]),
            "por_linguagem": _por(resultados, lambda r: r["linguagem"]),
            "por_dificil": _por(resultados, lambda r: "true" if r["dificil"] else "false")}


def _fmt(valor, formato="{:.3f}"):
    return "-" if valor is None else formato.format(valor)


def _linha(nome, m):
    return (f"| {nome} | {m['casos']} | {m['acerto']}/{m['positivos']} | {m['coberto']}/{m['positivos']} "
            f"| {_fmt(m['extras_por_caso'], '{:.2f}')} | {m['falso_alarme_qualquer']}/{m['negativos']} "
            f"| {m['falso_alarme_isca']}/{m['negativos']} | {_fmt(m['precisao_lentes'])} | {_fmt(m['recall'])} "
            f"| {_fmt(m['f1'])} | {m['investigacao_certa']}/{m['casos']} "
            f"| {_fmt(m['bytes_foco_medio_positivos'], '{:.0f}')} | {_fmt(m['bytes_foco_medio_negativos'], '{:.0f}')} |")


def resumo_markdown(resultado: dict) -> str:
    agregados = resultado["agregados"]
    linhas = ["# Seleção de lentes (offline)", "",
              "| grupo | casos | acerto | coberto | extras/pos | alarme qualquer | alarme isca | precisão "
              "| recall | F1 | invest. certa | foco pos B | foco neg B |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
              _linha("geral", agregados["geral"])]
    for rotulo, chave in (("família", "por_familia"), ("linguagem", "por_linguagem"), ("difícil", "por_dificil")):
        linhas += [_linha(f"{rotulo}: {g}", m) for g, m in agregados[chave].items()]
    linhas += ["", f"Orçamento de trabalho esgotado (falha aberta): {agregados['geral']['esgotado']}/"
                   f"{agregados['geral']['casos']} casos."]
    return "\n".join(linhas)


def medir(raiz: Path) -> dict:
    resultados = [avaliar_caso(caso) for caso in carregar_casos(raiz)]
    return {"ambiente": {"python": sys.version.split()[0],
                         "lenses_json_sha256": hashlib.sha256(lenses.ARQUIVO.read_bytes()).hexdigest(),
                         "familia_lente": FAMILIA_LENTE},
            "casos": resultados, "agregados": agregar(resultados)}


def main(argumentos=None) -> int:
    analisador = argparse.ArgumentParser(description="Medidor offline da seleção de lentes do ANACONDA.")
    analisador.add_argument("raiz", type=Path)
    analisador.add_argument("saida", type=Path)
    opcoes = analisador.parse_args(argumentos)
    resultado = medir(opcoes.raiz)
    opcoes.saida.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # o resumo tem acentos; o console do Windows não usa UTF-8
    print(resumo_markdown(resultado))
    return 0


if __name__ == "__main__":
    sys.exit(main())
