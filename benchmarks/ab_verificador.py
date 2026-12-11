"""Medidor offline do estágio 2 (verificador de lentes) sobre os conjuntos do ab_lentes.

Uso: ab_verificador.py <raiz> <saida.json> --provedor falso|sempre|oraculo|oraculo-ruidoso|claude-code|codex
     [--modelo M] [--max-chamadas N] [--cache DIR] [--chave ARQ] [--taxa-erro P] [--semente S]
     [--orcamento-bytes B] [--simular] [--exigir-guarda] [--permitir-cego]

`--permitir-cego` aceita uma raiz -C-/-E- e grava SÓ agregados (métricas, contagens de chamadas/bytes/tokens e
de decisões por motivo): nenhum caso, id, descarte por caso ou trecho, e nenhum grupo (família/linguagem/
dificuldade) com menos de 3 casos. `--cache` é recusado (nada por caso é persistido); saída e chave são
recusadas dentro da raiz; erros saem com mensagem genérica (código 2). Provedores reais são permitidos (o
provedor é o sistema sob teste). Sem a flag, raízes -C-/-E- são recusadas.

Para cada caso: `lenses.selecionar` (estágio 1, igual ao ab_lentes) e, para as lentes selecionadas,
`verificador_lentes.verificar_lentes`. Relata os agregados do ab_lentes ANTES (todas as lentes do estágio 1) e
DEPOIS (só as mantidas), com as mesmas definições (`ab_lentes.resultado_caso` e `ab_lentes.agregar`); o
`indice` do caso é o do estágio 1 nos dois lados. Custo: chamadas, tokens de entrada/saída (bytes/4 quando o
provedor não informa) e bytes enviados. `--simular` monta todos os prompts e só relata tamanhos.

Provedores offline: `sempre` (mantém tudo; reproduz o ab_lentes), `oraculo` (gabarito: limite superior),
`oraculo-ruidoso` (inverte cada veredito com probabilidade `--taxa-erro`), `falso` (incerto em tudo).
`claude-code`/`codex` são reais e exigem ANACONDA_VERIFICADOR_REAL=1.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import statistics
import sys

from anaconda_harness import lenses
from anaconda_harness import verificador_lentes as vl

_SPEC = importlib.util.spec_from_file_location("ab_lentes", Path(__file__).with_name("ab_lentes.py"))
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)

PROVEDORES_OFFLINE = ("falso", "sempre", "oraculo", "oraculo-ruidoso")
CHAVES_RESUMO = ("precisao_lentes", "recall", "falso_alarme_qualquer", "extras_total", "investigacao_certa",
                 "lentes_selecionadas")


def _resultado(caso, escolha, ids: list[str]) -> dict:
    """Igual a `ab_lentes.avaliar_caso`, mas com a lista de lentes dada (antes ou depois do estágio 2)."""
    texto = lenses.foco([lenses.lente(i) for i in ids], indice=escolha.indice)
    lente = ab.lente_da_familia(caso.familia)
    return ab.resultado_caso(caso.id, caso.linguagem, caso.positivo, caso.familia, caso.dificil,
                             lente if caso.positivo else None, None if caso.positivo else lente,
                             ids, escolha.indice, len(texto.encode("utf-8")), escolha.esgotado)


def recusar_cego(caminho: Path) -> None:
    """Conjuntos cegos (-C-/-E-) nunca são lidos nem escritos; confere o caminho resolvido, sem caixa."""
    texto = str(Path(caminho).resolve()).casefold()
    if "-c-" in texto or "-e-" in texto:
        raise ValueError(f"Caminho de conjunto cego recusado (-C-/-E-): {caminho}")


def carregar_casos(raiz: Path, permitir_cego: bool = False) -> list:
    if not permitir_cego:
        recusar_cego(raiz)
    return ab.carregar_casos(raiz)


MIN_GRUPO_CEGO = 3


def _visiveis(grupos: dict) -> dict:
    """Tira os grupos com menos de MIN_GRUPO_CEGO casos; se tirou algum, tira também o menor dos restantes,
    para que `geral` menos os visíveis não revele o grupo pequeno por subtração."""
    visiveis = {g: m for g, m in grupos.items() if m["casos"] >= MIN_GRUPO_CEGO}
    if visiveis and len(visiveis) < len(grupos):
        menor = min(visiveis, key=lambda g: (visiveis[g]["casos"], g))
        visiveis = {g: m for g, m in visiveis.items() if g != menor}
    return visiveis


def _sem_grupos_pequenos(agregados: dict) -> dict:
    """Grupos por família/linguagem/dificuldade pequenos suprimidos (com o complemento, ver `_visiveis`)."""
    return {chave: (valor if chave == "geral" else _visiveis(valor)) for chave, valor in agregados.items()}


def so_agregados(resultado: dict) -> dict:
    """Saída para conjunto cego: métricas e contagens; nenhum caso, id, descarte por caso ou trecho, e nenhum
    grupo com menos de MIN_GRUPO_CEGO casos."""
    custo = {k: v for k, v in resultado["custo"].items()}
    return {"ambiente": {**resultado["ambiente"], "permitir_cego": True, "min_grupo": MIN_GRUPO_CEGO},
            "antes": _sem_grupos_pequenos(resultado["antes"]), "depois": _sem_grupos_pequenos(resultado["depois"]),
            "custo": custo,
            "descartes_total": len(resultado["descartes"]),
            "possivel_injecao_total": sum(len(d["possivel_injecao"]) for d in resultado["casos"])}


def exigir_cache_fora(cache: Path | None, raiz: Path) -> None:
    """Um cache dentro do conjunto (raiz ou pasta de caso) poderia ser plantado pelos dados: recusa."""
    if cache is None:
        return
    recusar_cego(cache)
    alvo, base = Path(cache).resolve(), Path(raiz).resolve()
    if alvo == base or alvo.is_relative_to(base):
        raise ValueError("O diretório de cache não pode ficar dentro do conjunto de casos medido.")


def criar_provedor(nome: str, casos, *, modelo=None, taxa=0.1, semente=0):
    gabarito = {c.id: (ab.lente_da_familia(c.familia) if c.positivo else None) for c in casos}

    def vulneravel(caso, lente):
        return gabarito.get(caso) == lente
    if nome == "sempre":
        return vl.ProvedorSempre()
    if nome == "oraculo":
        return vl.ProvedorOraculo(vulneravel)
    if nome == "oraculo-ruidoso":
        return vl.ProvedorOraculoRuidoso(vulneravel, taxa, semente)
    if nome == "falso":
        return vl.ProvedorFalso()
    return vl.ProvedorReal(nome, modelo)  # bloqueado sem ANACONDA_VERIFICADOR_REAL=1


def medir(raiz: Path, provedor, *, max_chamadas=None, cache=None, simular=False,
          orcamento_bytes=vl.ORCAMENTO_TRECHO_BYTES, casos=None, caminho_chave=None, exigir_guarda=False,
          permitir_cego=False) -> dict:
    """Com `permitir_cego`, aceita raiz -C-/-E- e devolve só agregados (`so_agregados`); sem cache (nada por
    caso é persistido)."""
    if permitir_cego:
        if cache is not None:
            raise ValueError("Medição cega não aceita cache: nada por caso pode ser persistido.")
        resultado = _medir(raiz, provedor, max_chamadas=max_chamadas, cache=cache, simular=simular,
                           orcamento_bytes=orcamento_bytes, casos=casos if casos is not None
                           else carregar_casos(raiz, permitir_cego=True), caminho_chave=caminho_chave,
                           exigir_guarda=exigir_guarda, cego_autorizado=True)
        return so_agregados(resultado)
    return _medir(raiz, provedor, max_chamadas=max_chamadas, cache=cache, simular=simular,
                  orcamento_bytes=orcamento_bytes, casos=casos, caminho_chave=caminho_chave,
                  exigir_guarda=exigir_guarda)


def _medir(raiz: Path, provedor, *, max_chamadas, cache, simular, orcamento_bytes, casos, caminho_chave,
           exigir_guarda, cego_autorizado=False) -> dict:
    if not cego_autorizado:
        recusar_cego(raiz)
    exigir_cache_fora(cache, raiz)
    if isinstance(provedor, vl.ProvedorReal) and max_chamadas is None and not simular:
        raise ValueError("max_chamadas é obrigatório com provedor real (claude-code/codex).")
    casos = casos if casos is not None else carregar_casos(raiz)
    orcamento = vl.Orcamento(max_chamadas)
    antes, depois, detalhes, prompts = [], [], [], []
    for caso in casos:
        escolha = lenses.selecionar(dict(caso.arquivos))
        ids = [item.id for item in escolha.lentes]
        verificacao = vl.verificar_lentes(dict(caso.arquivos), escolha, provedor, caso=caso.id,
                                          orcamento_bytes=orcamento_bytes, orcamento=orcamento,
                                          cache=cache, simular=simular, prompts=prompts, raiz=raiz,
                                          caminho_chave=caminho_chave, exigir_guarda=exigir_guarda)
        mantidas = [i for i in ids if i in set(verificacao.mantidas)]
        antes.append(_resultado(caso, escolha, ids))
        depois.append(_resultado(caso, escolha, mantidas))
        detalhes.append({"id": caso.id, "antes": ids, "depois": mantidas, **vl.resumo(verificacao)})
    tamanhos = [p["bytes"] for p in prompts]
    custo = {
        "casos": len(casos), "prompts": len(prompts),
        "bytes_prompt_total": sum(tamanhos),
        "bytes_prompt_medio": round(statistics.fmean(tamanhos), 1) if tamanhos else None,
        "bytes_prompt_max": max(tamanhos) if tamanhos else None,
        "tokens_entrada_estimados_total": sum(vl.estimar_tokens(b) for b in tamanhos),
        "chamadas": sum(d["chamadas"] for d in detalhes), "cache": sum(d["cache"] for d in detalhes),
        "bytes_enviados": sum(d["bytes_enviados"] for d in detalhes),
        "tokens_entrada": sum(d["tokens_entrada"] for d in detalhes),
        "tokens_saida": sum(d["tokens_saida"] for d in detalhes),
        "truncados": sum(1 for d in detalhes for x in d["decisoes"] if x["truncado"]),
        "motivos": _contar(x["motivo"] for d in detalhes for x in d["decisoes"]),
    }
    n = len(casos) or 1
    custo["por_caso"] = {k: round(custo[k] / n, 2) for k in ("prompts", "bytes_prompt_total",
                                                             "tokens_entrada_estimados_total", "chamadas",
                                                             "tokens_entrada", "tokens_saida")}
    return {"ambiente": {"python": sys.version.split()[0], "verificador": vl.VERSAO_PROMPT,
                         "prompt_sha256": vl.PROMPT_SHA256, "provedor": provedor.nome, "modelo": provedor.modelo,
                         "simular": simular, "orcamento_bytes": orcamento_bytes, "max_chamadas": max_chamadas, "exigir_guarda": exigir_guarda},
            "antes": ab.agregar(antes), "depois": ab.agregar(depois), "custo": custo,
            "descartes": [{"caso": d["id"], **x} for d in detalhes for x in d["descartes"]],
            "casos": detalhes}


def _contar(valores) -> dict:
    contagem = {}
    for v in valores:
        contagem[v] = contagem.get(v, 0) + 1
    return dict(sorted(contagem.items()))


def resumo_markdown(resultado: dict) -> str:
    a, d, c = resultado["antes"]["geral"], resultado["depois"]["geral"], resultado["custo"]
    amb = resultado["ambiente"]
    linhas = [f"# Verificador de lentes ({amb['provedor']}/{amb['modelo']}{', simulado' if amb['simular'] else ''})",
              "", "| métrica | antes | depois |", "|---|---|---|"]
    linhas += [f"| {k} | {a[k]} | {d[k]} |" for k in CHAVES_RESUMO]
    linhas += ["", f"prompts {c['prompts']} | chamadas {c['chamadas']} | cache {c['cache']} | "
                   f"bytes prompt {c['bytes_prompt_total']} (médio {c['bytes_prompt_medio']}, máx {c['bytes_prompt_max']}) | "
                   f"tokens entrada {c['tokens_entrada']} saída {c['tokens_saida']} | "
                   f"tokens entrada estimados (todos os prompts) {c['tokens_entrada_estimados_total']} | "
                   f"truncados {c['truncados']}",
               f"motivos: {json.dumps(c['motivos'], ensure_ascii=False)}",
               f"por caso: {json.dumps(c['por_caso'], ensure_ascii=False)}"]
    return "\n".join(linhas)


def main(argumentos=None) -> int:
    p = argparse.ArgumentParser(description="Medidor offline do verificador de lentes (estágio 2).")
    p.add_argument("raiz", type=Path)
    p.add_argument("saida", type=Path)
    p.add_argument("--provedor", required=True)
    p.add_argument("--modelo")
    p.add_argument("--max-chamadas", type=int)
    p.add_argument("--cache", type=Path)
    p.add_argument("--taxa-erro", type=float, default=0.1)
    p.add_argument("--semente", type=int, default=0)
    p.add_argument("--orcamento-bytes", type=int, default=vl.ORCAMENTO_TRECHO_BYTES)
    p.add_argument("--simular", action="store_true")
    p.add_argument("--exigir-guarda", action="store_true", help="modo estrito: citação precisa casar guarda")
    p.add_argument("--chave", type=Path, help="arquivo da chave HMAC do cache (padrão: %%LOCALAPPDATA%%\\anaconda)")
    p.add_argument("--permitir-cego", action="store_true",
                   help="aceita raiz -C-/-E- e grava só agregados (sem casos, ids, descartes por caso ou trechos)")
    o = p.parse_args(argumentos)
    if o.permitir_cego and o.cache is not None:
        p.error("--cache não é aceito com --permitir-cego (nada por caso pode ser persistido).")
    for caminho in ((o.saida, o.cache, o.chave) if o.permitir_cego else (o.raiz, o.saida, o.cache, o.chave)):
        if caminho is not None:
            recusar_cego(caminho)
    exigir_cache_fora(o.cache, o.raiz)
    exigir_cache_fora(o.chave, o.raiz)  # uma chave dentro do conjunto poderia vir com os próprios dados
    if o.permitir_cego:
        saida, base = o.saida.resolve(), o.raiz.resolve()
        if saida == base or saida.is_relative_to(base):
            raise ValueError("A saída não pode ficar dentro do conjunto medido.")
    if not o.simular and o.provedor not in PROVEDORES_OFFLINE and o.max_chamadas is None:
        p.error("--max-chamadas é obrigatório com provedor real (claude-code/codex).")
    if not o.permitir_cego:
        return _executar(o)
    try:
        return _executar(o)
    except Exception as exc:  # noqa: BLE001 - mensagem genérica: nenhum id, caminho ou trecho do conjunto cego
        print(f"Medição cega falhou ({type(exc).__name__}); detalhes suprimidos.", file=sys.stderr)
        return 2


def _executar(o) -> int:
    casos = carregar_casos(o.raiz, permitir_cego=o.permitir_cego)
    if o.simular:
        provedor = vl.ProvedorFalso(modelo="simulado")  # nunca chamado
    else:
        provedor = criar_provedor(o.provedor, casos, modelo=o.modelo, taxa=o.taxa_erro, semente=o.semente)
    resultado = medir(o.raiz, provedor, max_chamadas=o.max_chamadas, cache=o.cache, simular=o.simular,
                      orcamento_bytes=o.orcamento_bytes, casos=casos,
                      caminho_chave=o.chave, exigir_guarda=o.exigir_guarda, permitir_cego=o.permitir_cego)
    o.saida.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(resumo_markdown(resultado))
    return 0


if __name__ == "__main__":
    sys.exit(main())
