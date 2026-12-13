"""Ciclo auto-RSI: patch proposto a partir de agregados, avaliador congelado, guarda lexicográfica e diário selado.

Nada é aplicado no repositório principal: o candidato aceito fica VALIDADO no ledger à espera de /aplicar humano.
"""
from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import time
from typing import Callable, Sequence

from . import implementation
from .display import safe_text
from .ledger import patch_attempt, transicionar_patch
from .locking import audit_lock
from .patch_prompt import extrair_resposta
from .patching import motivos_aplicado, validar_patch
from .policy import policy_for
from .processes import temporary_workdir
from .provider_usage import ESTIMATED_COST, TOTAL, token_counts
from .sandbox_git import _git, aplicar_patch, com_worktree, executar
from .snapshot import repository_root


AVALIADOR = "benchmarks/ab_contexto.py"
MANIFESTO = "MANIFESTO.sha256"
BRACO = "anaconda"
GENESE = "0" * 64
PRAZO_SUITE_S = 600.0
PRAZO_AVALIADOR_S = 1800.0
USD_POR_MILHAO_TOKENS = 15.0  # estimativa conservadora; ajuste com --usd-por-mtok
MAX_SAIDA_TOKENS = 32_000  # saída máxima prevista por ciclo na reserva; ajuste com --max-saida
CONFIRMACAO = "RSI"
APROVACAO_PATCH = "EXECUTAR"
LIMITACOES = (
    "sem isolamento de rede: depois da revisão e aprovação explícita de cada diff, testes e avaliador executam "
    "código do candidato localmente, só com ambiente mínimo (sandbox_git.ambiente_minimo), cwd no worktree "
    "descartável e prazo",
    "orçamento de tokens/custo é conferido entre ciclos com reserva (entrada estimada + saída máxima "
    "configurada no 1º ciclo, depois o maior ciclo visto); a saída máxima não é imposta ao provedor, então "
    "uma única resposta ainda pode ultrapassá-lo",
    "o código do candidato roda no MESMO processo do avaliador, que já carregou o gabarito; a barreira contra "
    "introspecção/oráculo é só heurística (validar_patch); o RSI recomputa os agregados a partir dos casos e "
    "confere faixas, mas um candidato que forje casos E agregados coerentes ainda passa por essa conferência; "
    "revisão humana é obrigatória antes de /aplicar",
    "o portão da suíte é heurístico e contornável (por exemplo, por monkeypatch de _pytest num conftest ou "
    "teste do candidato); o avaliador roda num worktree novo com o diff reaplicado, mas a revisão humana "
    "continua obrigatória antes de /aplicar",
)
CODIGO_FORA_DO_WORKTREE = 97
# Motivos de rejeição voltam ao pedido do ciclo seguinte: texto FIXO, nunca números/saída do candidato.
REGUA_ALTERADA = "régua do avaliador alterada pelo candidato (braços de referência divergiram)"
AVALIADOR_FALHOU = "avaliador falhou no candidato"
METRICAS_INCOERENTES = "métricas do candidato incoerentes com os casos (agregados ou faixas)"
FORA_DO_WORKTREE = "avaliador recusou o candidato: anaconda_harness fora do worktree ou código reservado"
SUITE_REPROVADA = "suíte reprovada no worktree descartável"
REVISAO_RECUSADA = "execução do patch recusada na revisão humana do diff"
# -P tira o cwd de sys.path[0]; o worktree entra depois da stdlib e antes de site-packages, e o
# anaconda_harness importado tem de ser o do worktree.
_CODIGO_AVALIADOR = (
    "import os, sys\n"
    "i = next((n for n, p in enumerate(sys.path) if 'site-packages' in p), len(sys.path))\n"
    "sys.path.insert(i, os.getcwd())\n"
    "from pathlib import Path\n"
    "import anaconda_harness\n"
    "if not Path(anaconda_harness.__file__).resolve().is_relative_to(Path.cwd().resolve()):\n"
    f"    sys.exit({CODIGO_FORA_DO_WORKTREE})\n"
    "import runpy\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


class IntegridadeViolada(ValueError):
    """Selo do conjunto, hash do avaliador congelado ou cadeia do diário divergiu: o RSI aborta."""


class ForaDoWorktree(IntegridadeViolada):
    """Código 97 do avaliador; o candidato pode emiti-lo, então no candidato só ele é rejeitado."""


class MetricasIncoerentes(ValueError):
    """Agregados do JSON do avaliador não batem com os casos ou saem das faixas plausíveis."""


def _inteiro(valor) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool) and valor >= 0


def _fracao(valor) -> bool:
    return (isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)
            and 0 <= valor <= 1)


def _caso_valido(linha) -> bool:
    return (isinstance(linha, dict) and _fracao(linha.get("recall_essenciais"))
            and _fracao(linha.get("precisao_relevantes")) and _inteiro(linha.get("bytes"))
            and linha.get("completo") is (linha["recall_essenciais"] == 1))


def _coerente(geral: dict, linhas: list) -> bool:
    """Recomputa os agregados do braço a partir dos casos e confere somas e faixas."""
    if not linhas or not all(_caso_valido(linha) for linha in linhas):
        return False
    inteiros = {"casos": len(linhas), "completos": sum(linha["completo"] for linha in linhas),
                "falhas": sum("erro" in linha for linha in linhas),
                "bytes_total": sum(linha["bytes"] for linha in linhas)}
    medias = {"recall_essenciais_medio": "recall_essenciais", "precisao_relevantes_media": "precisao_relevantes"}
    return (all(_inteiro(geral.get(k)) and geral[k] == v for k, v in inteiros.items())
            and all(_fracao(geral.get(k)) and math.isclose(geral[k], statistics.fmean(l[c] for l in linhas),
                                                           abs_tol=1e-9) for k, c in medias.items()))


@dataclass(frozen=True)
class Orcamento:
    max_ciclos: int
    max_tokens: int
    max_custo_usd: float
    prazo_s: float

    def __post_init__(self):
        if self.max_ciclos < 1 or self.max_tokens < 1 or self.max_custo_usd <= 0 or self.prazo_s <= 0:
            raise ValueError("O orçamento exige ciclos, tokens, custo e prazo positivos.")


@dataclass(frozen=True)
class Metricas:
    completos: int
    recall_essencial: float
    precisao: float
    bytes: int
    falhas: int = 0
    casos: int = 0

    @classmethod
    def de_ab(cls, dados: dict, braco: str = BRACO) -> "Metricas":
        try:
            geral = dados["agregados"]["geral"][braco]
            metricas = cls(int(geral["completos"]), float(geral["recall_essenciais_medio"]),
                           float(geral["precisao_relevantes_media"]), int(geral["bytes_total"]),
                           int(geral["falhas"]), int(geral["casos"]))
            linhas = [caso["bracos"][braco] for caso in dados["casos"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"JSON do avaliador sem as métricas agregadas do braço {braco}.") from exc
        if not _coerente(geral, linhas):
            raise MetricasIncoerentes("JSON do avaliador incoerente: agregados não batem com os casos.")
        return metricas

    def chave(self) -> tuple:
        return self.completos, round(self.recall_essencial, 9), round(self.precisao, 9), -self.bytes


@dataclass(frozen=True)
class Guarda:
    """Aceite lexicográfico: nunca piora completos nem recall essencial; depois exige melhora estrita.

    Motivos têm texto fixo: voltam ao pedido do ciclo seguinte e não podem carregar números do candidato.
    """

    def decidir(self, base: Metricas, candidato: Metricas) -> tuple[bool, str]:
        if candidato.casos != base.casos:
            return False, "número de casos mudou"
        if candidato.falhas > base.falhas:
            return False, "falhas do braço aumentaram"
        b, c = base.chave(), candidato.chave()
        if c[0] < b[0]:
            return False, "completos piorou"
        if c[1] < b[1]:
            return False, "recall essencial piorou"
        if c > b:
            return True, "melhora lexicográfica estrita (completos, recall essencial, precisão, -bytes)"
        return False, "sem melhora estrita em (completos, recall essencial, precisão, -bytes)"


@dataclass(frozen=True)
class Proposta:
    diff: str
    tokens: int = 0
    custo_usd: float = 0.0
    fonte: str = "recibo"  # recibo | estimativa_tarifa | estimativa_bytes_4


@dataclass(frozen=True)
class ResultadoCiclo:
    patch_id: str
    estado: str
    motivos: tuple[str, ...]
    candidato: Metricas | None


@dataclass(frozen=True)
class Relatorio:
    base: Metricas
    ciclos: tuple[ResultadoCiclo, ...]
    parada: str
    tokens: int
    custo_usd: float


def _sha_bytes(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def _sha(texto: str) -> str:
    return _sha_bytes(texto.encode("utf-8"))


# --- Conjunto selado ---------------------------------------------------------

def _arquivos_conjunto(pasta: Path) -> dict[str, str]:
    return {p.relative_to(pasta).as_posix(): _sha_bytes(p.read_bytes())
            for p in sorted(pasta.rglob("*")) if p.is_file() and p.relative_to(pasta).as_posix() != MANIFESTO}


def selar_conjunto(pasta: Path) -> Path:
    destino = Path(pasta) / MANIFESTO
    linhas = [f"{sha}  {nome}" for nome, sha in _arquivos_conjunto(Path(pasta)).items()]
    destino.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    return destino


def verificar_selo(pasta: Path) -> str:
    """Confere MANIFESTO.sha256 contra todos os arquivos do conjunto; devolve o sha256 do manifesto."""
    manifesto = Path(pasta) / MANIFESTO
    if not manifesto.is_file():
        raise IntegridadeViolada("Conjunto sem MANIFESTO.sha256: selo ausente.")
    esperado = {}
    for linha in manifesto.read_text("utf-8").splitlines():
        sha, _, nome = linha.partition("  ")
        esperado[nome] = sha
    if esperado != _arquivos_conjunto(Path(pasta)):
        raise IntegridadeViolada("Selo do conjunto quebrado: arquivos divergem do MANIFESTO.sha256.")
    return _sha_bytes(manifesto.read_bytes())


# --- Diário selado -----------------------------------------------------------

def caminho_diario(data_dir: Path) -> Path:
    return Path(data_dir) / "rsi" / "diario.jsonl"


def _hash_entrada(entrada: dict) -> str:
    corpo = {k: entrada[k] for k in ("seq", "em", "tipo", "dados", "anterior")}
    return _sha(json.dumps(corpo, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _linhas_diario(caminho: Path) -> Iterator[str]:
    """Lê uma entrada por vez, preservando separadores Unicode dentro dos campos."""
    try:
        fluxo = caminho.open(encoding="utf-8")
    except FileNotFoundError:
        return
    with fluxo:
        yield from fluxo


def _cadeia(caminho: Path, *, recentes: deque[dict] | None = None) -> tuple[int, str]:
    anterior, total = GENESE, 0
    for seq, linha in enumerate(_linhas_diario(caminho)):
        try:
            entrada = json.loads(linha)
            valido = (entrada["seq"] == seq and entrada["anterior"] == anterior
                      and entrada["hash"] == _hash_entrada(entrada))
        except (ValueError, KeyError, TypeError):
            valido = False
        if not valido:
            raise IntegridadeViolada(f"Diário RSI adulterado na entrada {seq}.")
        anterior, total = entrada["hash"], seq + 1
        if recentes is not None:
            recentes.append(entrada)
    return total, anterior


def verificar_diario(caminho: Path) -> int:
    """Recalcula a cadeia de hashes; devolve o número de entradas ou levanta IntegridadeViolada."""
    return _cadeia(Path(caminho))[0]


def registrar(data_dir: Path, tipo: str, dados: dict) -> str:
    caminho = caminho_diario(data_dir)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    seq, anterior = _cadeia(caminho)
    entrada = {"seq": seq, "em": datetime.now(timezone.utc).isoformat(), "tipo": tipo, "dados": dados,
               "anterior": anterior}
    entrada["hash"] = _hash_entrada(entrada)
    with caminho.open("a", encoding="utf-8") as fluxo:
        fluxo.write(json.dumps(entrada, ensure_ascii=True) + "\n")
    return entrada["hash"]


# --- Avaliador congelado e repositório ---------------------------------------

def _head(raiz: Path) -> str:
    saida = _git(raiz, ["rev-parse", "--verify", "HEAD^{commit}"])
    if saida.codigo != 0:
        raise ValueError("Não foi possível ler o HEAD do repositório.")
    return saida.saida.strip()


def _inventario(raiz: Path, commit: str) -> frozenset[str]:
    saida = _git(raiz, ["ls-tree", "-r", "--name-only", commit])
    if saida.codigo != 0:
        raise ValueError("Não foi possível listar o commit base.")
    return frozenset(linha for linha in saida.saida.splitlines() if linha)


def congelar_avaliador(raiz: Path, commit: str, data_dir: Path) -> tuple[Path, str]:
    """Copia o avaliador do commit BASE para fora de qualquer worktree e devolve (caminho, sha256)."""
    with com_worktree(raiz, commit) as worktree:
        dados = (worktree / AVALIADOR).read_bytes()
    sha = _sha_bytes(dados)
    destino = Path(data_dir).resolve() / "rsi" / "avaliador" / f"ab_contexto-{sha[:16]}.py"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(dados)
    return destino, sha


def _conferir_avaliador(caminho: Path, sha: str) -> None:
    if _sha_bytes(caminho.read_bytes()) != sha:
        raise IntegridadeViolada("O avaliador congelado mudou: sha256 divergente.")


def avaliar_com_ab(avaliador: Path, worktree: Path, dev_set: Path) -> dict:
    """Avaliador de produção: roda a cópia congelada contra o código do worktree, com ambiente mínimo e prazo."""
    # Saída num diretório novo e exclusivo, fora de worktree.parent: a suíte não consegue plantá-la antes.
    with temporary_workdir(prefix="anaconda-rsi-ab-") as pasta:
        saida = Path(pasta) / "ab-saida.json"
        if saida.exists():
            raise ValueError("Saída do avaliador já existia antes da execução.")
        feito = executar([sys.executable, "-P", "-c", _CODIGO_AVALIADOR, str(avaliador), str(dev_set),
                          str(saida)], worktree, PRAZO_AVALIADOR_S)
        if feito.codigo == CODIGO_FORA_DO_WORKTREE and not feito.estourou_prazo:
            raise ForaDoWorktree("avaliador importaria anaconda_harness de fora do worktree")
        if feito.codigo != 0 or feito.estourou_prazo:
            # Sem feito.saida: o candidato roda no processo que leu o gabarito.
            raise ValueError(f"O avaliador falhou (código {feito.codigo}, prazo estourado: {feito.estourou_prazo})")
        if not saida.is_file():
            raise ValueError("O avaliador não gravou a saída.")
        return json.loads(saida.read_text("utf-8"))


# --- Pedido derivado só de agregados -----------------------------------------

def _linha_agregada(rotulo: str, a: dict) -> str:
    return (f"- {rotulo}: completos {a.get('completos')}/{a.get('casos')}, recall essencial médio "
            f"{a.get('recall_essenciais_medio', 0):.3f}, precisão média {a.get('precisao_relevantes_media', 0):.3f}, "
            f"bytes {a.get('bytes_total')}, falhas {a.get('falhas', 0)}")


def pedido_de_metricas(dados: dict, anteriores: Sequence[str] = ()) -> str:
    """Monta o pedido ao modelo SÓ com agregados (geral e por linguagem); nunca casos, gabarito ou caminhos."""
    agregados = dados["agregados"]
    linhas = ["Melhore a seleção de contexto do ANACONDA (braço anaconda do medidor A/B).",
              "Critério de aceite, nesta ordem: mais casos completos, maior recall essencial, maior precisão, "
              "menos bytes; qualquer piora em completos ou recall essencial é rejeitada.",
              "Inclua um teste novo em tests/ que falhe sem a mudança.", "", "Métricas agregadas atuais:",
              _linha_agregada("geral", agregados["geral"][BRACO])]
    linhas += [_linha_agregada(f"linguagem {lang}", bracos[BRACO])
               for lang, bracos in sorted(agregados.get("por_linguagem", {}).items()) if BRACO in bracos]
    if anteriores:
        linhas += ["", "Ciclos anteriores (motivos de rejeição):", *(f"- {m}" for m in anteriores)]
    return "\n".join(linhas)


# --- Ciclo ------------------------------------------------------------------

def _parada(orcamento: Orcamento, ciclos: int, tokens: int, custo: float, inicio: float, relogio,
            reserva_tokens: int = 0, reserva_custo: float = 0.0) -> str | None:
    if relogio() - inicio >= orcamento.prazo_s:
        return "prazo"
    if ciclos >= orcamento.max_ciclos:
        return "max_ciclos"
    if tokens >= orcamento.max_tokens:
        return "max_tokens"
    if custo >= orcamento.max_custo_usd:
        return "max_custo_usd"
    if tokens + reserva_tokens > orcamento.max_tokens:
        return "max_tokens_previsto"
    if custo + reserva_custo > orcamento.max_custo_usd:
        return "max_custo_previsto"
    return None


@dataclass(frozen=True)
class _Contexto:
    raiz: Path
    commit: str
    dev_set: Path
    avaliador: Path
    avaliador_sha: str
    avaliar: Callable
    comando_suite: tuple[str, ...]
    manifesto_sha: str
    referencias: dict = field(default_factory=dict)


def _conferir_manifesto(ctx: _Contexto) -> None:
    if verificar_selo(ctx.dev_set) != ctx.manifesto_sha:
        raise IntegridadeViolada("Conjunto selado de novo durante o RSI: manifesto divergente da base.")


def _medir(ctx: _Contexto, worktree: Path) -> tuple[dict, Metricas]:
    _conferir_manifesto(ctx)
    _conferir_avaliador(ctx.avaliador, ctx.avaliador_sha)
    try:
        dados = ctx.avaliar(ctx.avaliador, worktree, ctx.dev_set)
    finally:  # também quando o candidato faz o avaliador falhar: adulteração aborta, não vira rejeição
        _conferir_avaliador(ctx.avaliador, ctx.avaliador_sha)
        _conferir_manifesto(ctx)
    return dados, Metricas.de_ab(dados)


def _referencias(dados: dict) -> dict:
    return {b: a for b, a in dados["agregados"]["geral"].items() if b != BRACO}


def _aplicar_conferido(worktree: Path, diff: str) -> list[str]:
    aplicado = aplicar_patch(worktree, diff)
    if aplicado.codigo != 0 or aplicado.estourou_prazo:
        return ["git apply --check falhou no worktree descartável"]
    return list(motivos_aplicado(worktree, diff))


def _candidato(ctx: _Contexto, diff: str, inventario, politica,
               aprovar_patch: Callable[[str, str], bool]) -> tuple[list[str], Metricas | None]:
    validacao = validar_patch(diff, inventario, politica)
    if not validacao.aceito:
        return list(validacao.motivos), None
    # A validação acima é pura. Nenhum byte controlado pelo provedor chega a um worktree ou processo
    # antes de o operador revisar o diff concreto e confirmar o hash correspondente.
    if not aprovar_patch(diff, validacao.sha256):
        return [REVISAO_RECUSADA], None
    with com_worktree(ctx.raiz, ctx.commit) as worktree:
        if motivos := _aplicar_conferido(worktree, diff):
            return motivos, None
        suite = executar(list(ctx.comando_suite), worktree, PRAZO_SUITE_S)
        if suite.codigo != 0 or suite.estourou_prazo:
            return [SUITE_REPROVADA], None
    # A suíte pode ter gravado no worktree dela; o avaliador mede um worktree novo com o diff reaplicado.
    with com_worktree(ctx.raiz, ctx.commit) as worktree:
        if motivos := _aplicar_conferido(worktree, diff):
            return motivos, None
        try:
            dados, metricas = _medir(ctx, worktree)
            if any(dados["agregados"]["geral"].get(b) != a for b, a in ctx.referencias.items()):
                return [REGUA_ALTERADA], None
            return [], metricas
        except ForaDoWorktree:  # o candidato pode sair com 97: rejeita só ele
            return [FORA_DO_WORKTREE], None
        except IntegridadeViolada:
            raise
        except MetricasIncoerentes:
            return [METRICAS_INCOERENTES], None
        except Exception:  # avaliador quebrado pelo candidato = rejeição, não aborto; texto fixo, sem saída
            return [AVALIADOR_FALHOU], None


def _um_ciclo(ctx, base, pedido, gerar_patch, aprovar_patch, data_dir, inventario, politica, diario_hash):
    with patch_attempt(data_dir, commit_base=ctx.commit, pedido_sha256=_sha(pedido)) as patch_id:
        proposta = gerar_patch(pedido)
        motivos, candidato = _candidato(ctx, proposta.diff, inventario, politica, aprovar_patch)
        if candidato is not None:
            aceito, motivo = Guarda().decidir(base, candidato)
            motivos = [] if aceito else [motivo]
        estado = "REJEITADO" if motivos else "VALIDADO"
        desfechos = {"diff": proposta.diff, "motivos": motivos, "metricas_base": asdict(base),
                     "metricas_candidato": asdict(candidato) if candidato else None,
                     "tokens": proposta.tokens, "custo_usd": proposta.custo_usd, "fonte": proposta.fonte,
                     "origem": "rsi",
                     "diario_anterior": diario_hash}
        campos = {"diff_sha256": _sha(proposta.diff)} if proposta.diff else {}
        if estado == "VALIDADO":
            campos["arquivos"] = implementation._arquivos_diff(proposta.diff)
        transicionar_patch(data_dir, patch_id, estado, desfechos=desfechos,
                           motivo="; ".join(motivos)[:2000] or None, **campos)
    return proposta, ResultadoCiclo(patch_id, estado, tuple(motivos), candidato)


def _preparar(repo: Path, dev_set: Path, data_dir: Path, avaliar, comando_suite) -> _Contexto:
    raiz = repository_root(repo)
    dev_set = Path(dev_set).resolve()
    if dev_set.is_relative_to(Path(raiz).resolve()):
        raise ValueError("O conjunto selado deve ficar fora do repositório.")
    commit = _head(raiz)
    avaliador, sha = congelar_avaliador(raiz, commit, data_dir)
    suite = tuple(comando_suite or (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"))
    return _Contexto(raiz, commit, dev_set, avaliador, sha, avaliar, suite, verificar_selo(dev_set))


def executar_ciclo(repo: Path, dev_set: Path, *, gerar_patch: Callable[[str], Proposta], avaliar: Callable,
                   aprovar_patch: Callable[[str, str], bool], orcamento: Orcamento, data_dir: Path,
                   comando_suite: Sequence[str] | None = None,
                   relogio: Callable[[], float] = time.monotonic, reserva_tokens: int = 0,
                   reserva_custo: float = 0.0) -> Relatorio:
    """Ciclos a partir do HEAD até bater o orçamento; aceito fica VALIDADO, nunca aplicado, commitado nem enviado."""
    inicio = relogio()
    data_dir = Path(data_dir)
    with audit_lock(data_dir):
        diario_hash = registrar(data_dir, "inicio", {"orcamento": asdict(orcamento), "limitacoes": list(LIMITACOES)})
        ciclos, tokens, custo, anteriores = [], 0, 0.0, []
        reserva = reserva_tokens
        try:
            ctx = _preparar(repo, dev_set, data_dir, avaliar, comando_suite)
            with com_worktree(ctx.raiz, ctx.commit) as worktree:
                dados_base, base = _medir(ctx, worktree)
            ctx = replace(ctx, referencias=_referencias(dados_base))
            diario_hash = registrar(data_dir, "base", {
                "commit": ctx.commit, "avaliador_sha256": ctx.avaliador_sha, "manifesto_sha256": ctx.manifesto_sha,
                "referencias_sha256": _sha(json.dumps(ctx.referencias, sort_keys=True)),
                "metricas": asdict(base), "suite": list(ctx.comando_suite)})
            inventario, politica = _inventario(ctx.raiz, ctx.commit), policy_for(data_dir, ctx.raiz)
            while (parada := _parada(orcamento, len(ciclos), tokens, custo, inicio, relogio,
                                     reserva, reserva_custo)) is None:
                pedido = pedido_de_metricas(dados_base, anteriores)
                proposta, resultado = _um_ciclo(ctx, base, pedido, gerar_patch, aprovar_patch, data_dir,
                                                inventario, politica, diario_hash)
                ciclos.append(resultado)
                tokens, custo = tokens + proposta.tokens, custo + proposta.custo_usd
                reserva, reserva_custo = max(reserva, proposta.tokens), max(reserva_custo, proposta.custo_usd)
                anteriores += [f"ciclo {len(ciclos)}: {m}" for m in resultado.motivos[:3]]
                diario_hash = registrar(data_dir, "ciclo", {
                    "patch_id": resultado.patch_id, "estado": resultado.estado, "motivos": list(resultado.motivos),
                    "diff_sha256": _sha(proposta.diff), "metricas_base": asdict(base),
                    "metricas_candidato": asdict(resultado.candidato) if resultado.candidato else None,
                    "tokens": proposta.tokens, "custo_usd": proposta.custo_usd, "fonte": proposta.fonte,
                    "reserva_tokens": reserva, "reserva_custo_usd": reserva_custo})
        except BaseException as exc:
            # Só IntegridadeViolada leva texto ao diário; as outras mensagens podem trazer saída do candidato.
            erro = (f"{type(exc).__name__}: {str(exc)[:500]}" if isinstance(exc, IntegridadeViolada)
                    else type(exc).__name__)
            try:
                registrar(data_dir, "abortado", {"erro": erro, "ciclos": len(ciclos), "tokens": tokens,
                                                 "custo_usd": custo})
            except Exception as falha:
                exc.add_note(f"Falha ao registrar 'abortado' no diário RSI: {type(falha).__name__}")
            raise
        registrar(data_dir, "fim", {"parada": parada, "ciclos": len(ciclos), "tokens": tokens, "custo_usd": custo})
    return Relatorio(base, tuple(ciclos), parada, tokens, custo)


# --- Produção: gerador via modo implementação e comando ----------------------

def _custo_valido(valor) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor) and valor >= 0


def gerador_por_implementacao(repo: Path, scope: str, data_dir: Path, *, provider: str, model: str,
                              blue: bool = False, usd_por_mtok: float = USD_POR_MILHAO_TOKENS,
                              max_saida: int = MAX_SAIDA_TOKENS):
    def gerar(pedido: str) -> Proposta:
        preparo = implementation.preparar(repo, scope, data_dir, pedido)
        reply = implementation.enviar(preparo.prompt, provider, model, blue)
        total = token_counts(reply.usage, provider)[TOTAL]
        # Sem usage: entrada estimada + saída máxima configurada (a estimativa só da entrada subcontava).
        tokens = total if total is not None else preparo.tokens_estimados + max_saida
        recibo = (reply.execution or {}).get(ESTIMATED_COST)
        if _custo_valido(recibo):
            custo, fonte = float(recibo), "recibo"
        else:
            custo = tokens * usd_por_mtok / 1_000_000
            fonte = "estimativa_tarifa" if total is not None else "estimativa_bytes_4"
        try:
            diff = extrair_resposta(reply.text).patch
        except ValueError:
            diff = ""
        return Proposta(diff, tokens, custo, fonte)
    return gerar


def _status(args) -> int:
    caminho = caminho_diario(args.ledger_dir)
    recentes = deque(maxlen=10)
    try:
        total, ultimo = _cadeia(caminho, recentes=recentes)
    except IntegridadeViolada as exc:
        return _erro_status(args.format, "invalid", f"Diário RSI: ADULTERADO — {exc}")
    except (OSError, UnicodeError):
        return _erro_status(args.format, "unreadable", f"Não foi possível ler o diário RSI em {safe_text(caminho)}.")
    resumo = [_resumir_entrada(entrada) for entrada in recentes]
    if args.format == "json":
        print(json.dumps({"status": "verified", "total": total, "last_sha256": ultimo if total else None,
                          "recent": resumo}))
        return 0
    print(f"Diário RSI íntegro: {total} entradas ({safe_text(caminho)}).")
    for entrada in resumo:
        print(f"  {entrada['seq']:>4} {safe_text(entrada['tipo']):<9} "
              f"{safe_text(entrada['patch_id'])} {safe_text(entrada['detalhe'])}")
    return 0


def _erro_status(formato: str, estado: str, mensagem: str) -> int:
    if formato == "json":
        print(json.dumps({"status": estado, "message": mensagem}))
    else:
        print(mensagem, file=sys.stderr if estado == "unreadable" else sys.stdout)
    return 1


def _resumir_entrada(entrada: dict) -> dict:
    dados = entrada["dados"]
    return {
        "seq": entrada["seq"],
        "tipo": entrada["tipo"],
        "patch_id": dados.get("patch_id", ""),
        "detalhe": dados.get("estado") or dados.get("parada") or dados.get("erro") or "",
    }


def _diff_para_terminal(diff: str) -> str:
    """Escapa controles e marcas invisíveis para o diff não controlar ou falsificar o terminal de revisão."""
    return "".join(c if c in "\n\t" or c.isprintable() else c.encode("unicode_escape").decode("ascii")
                   for c in diff)


def _aprovar_patch_cli(diff: str, sha256: str) -> bool:
    print("\nDiff proposto pelo modelo; revise antes de permitir qualquer aplicação ou execução:")
    print(f"SHA-256: {sha256}")
    visivel = _diff_para_terminal(diff)
    print(visivel, end="" if visivel.endswith("\n") else "\n")
    esperado = f"{APROVACAO_PATCH} {sha256[:12]}"
    try:
        resposta = input(f"Digite {esperado} para executar este patch no worktree descartável: ")
    except EOFError:
        resposta = ""
    return resposta.strip() == esperado


def _ciclo(args) -> int:
    if not args.authorized or args.repo is None or args.dev_set is None or not args.scope:
        print("anaconda rsi ciclo exige --repo, --dev-set, --scope e --authorized. Nada foi enviado.", file=sys.stderr)
        return 2
    orcamento = Orcamento(args.max_ciclos, args.max_tokens, args.max_custo, args.prazo)
    verificar_selo(args.dev_set)
    if args.max_saida < 1 or args.usd_por_mtok <= 0:
        print("--max-saida e --usd-por-mtok devem ser positivos. Nada foi enviado.", file=sys.stderr)
        return 2
    estimado = implementation.preparar(args.repo, args.scope, args.ledger_dir, "estimativa").tokens_estimados
    reserva = estimado + args.max_saida  # entrada estimada + saída máxima configurada
    reserva_custo = reserva * args.usd_por_mtok / 1_000_000
    print(f"Orçamento: até {orcamento.max_ciclos} ciclos, {orcamento.max_tokens} tokens, "
          f"US$ {orcamento.max_custo_usd:.2f}, prazo {orcamento.prazo_s:.0f} s.")
    print(f"Estimativa: ~{estimado} tokens de entrada + até {args.max_saida} de saída por ciclo "
          f"(~US$ {reserva_custo:.2f}); até ~{reserva * orcamento.max_ciclos} tokens em {orcamento.max_ciclos} "
          f"ciclos. Provedor: {args.provider}.")
    print("Limitação: " + LIMITACOES[0] + ".")
    try:
        resposta = input(f"Digite {CONFIRMACAO} para iniciar: ")
    except EOFError:
        resposta = ""
    if resposta.strip() != CONFIRMACAO:
        print("Cancelado. Nada foi enviado.")
        return 1
    gerar = gerador_por_implementacao(args.repo, args.scope, args.ledger_dir, provider=args.provider,
                                      model=args.model or implementation_default(args.provider),
                                      blue=args.blue, usd_por_mtok=args.usd_por_mtok, max_saida=args.max_saida)
    relatorio = executar_ciclo(args.repo, args.dev_set, gerar_patch=gerar, avaliar=avaliar_com_ab,
                               aprovar_patch=_aprovar_patch_cli, orcamento=orcamento,
                               data_dir=args.ledger_dir, reserva_tokens=reserva, reserva_custo=reserva_custo)
    print(f"Parada: {relatorio.parada}; base {asdict(relatorio.base)}; tokens {relatorio.tokens}; "
          f"custo US$ {relatorio.custo_usd:.2f}.")
    for c in relatorio.ciclos:
        print(f"  {c.patch_id} {c.estado} {'; '.join(c.motivos)[:200]}")
    print("Aceitos ficam VALIDADO; aplique só após revisão com /aplicar ID.")
    return 0


def implementation_default(provider: str) -> str:
    from .review import DEFAULT_MODELS
    return DEFAULT_MODELS[provider]


def main_cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="anaconda rsi", description="Ciclo de autoaprimoramento com guarda.")
    sub = parser.add_subparsers(dest="acao", required=True)
    status = sub.add_parser("status", help="verificar o diário selado e mostrar as últimas entradas")
    status.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
    status.add_argument("--format", choices=("text", "json"), default="text", help="formato da saída do diário")
    ciclo = sub.add_parser("ciclo", help="rodar ciclos com orçamento; exige --authorized e confirmação")
    ciclo.add_argument("--repo", type=Path)
    ciclo.add_argument("--dev-set", type=Path)
    ciclo.add_argument("--scope")
    ciclo.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
    ciclo.add_argument("--max-ciclos", type=int, default=3)
    ciclo.add_argument("--max-tokens", type=int, default=200_000)
    ciclo.add_argument("--max-custo", type=float, default=5.0)
    ciclo.add_argument("--prazo", type=float, default=7200.0)
    ciclo.add_argument("--usd-por-mtok", type=float, default=USD_POR_MILHAO_TOKENS)
    ciclo.add_argument("--max-saida", type=int, default=MAX_SAIDA_TOKENS,
                       help="limite de tokens de saída por ciclo usado na reserva de orçamento")
    ciclo.add_argument("--provider", choices=("claude-code", "codex"), default="claude-code")
    ciclo.add_argument("--model")
    ciclo.add_argument("--blue", action="store_true")
    ciclo.add_argument("--authorized", action="store_true")
    args = parser.parse_args(list(argv))
    try:
        return _status(args) if args.acao == "status" else _ciclo(args)
    except ValueError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
