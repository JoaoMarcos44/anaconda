"""Ciclo auto-RSI: patch proposto a partir de agregados, avaliador congelado, guarda lexicográfica e diário selado.

Nada é aplicado no repositório principal: o candidato aceito fica VALIDADO no ledger à espera de /aplicar humano.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Callable, Sequence

from . import implementation
from .ledger import patch_attempt, transicionar_patch
from .patch_prompt import extrair_resposta
from .patching import validar_patch
from .policy import policy_for
from .provider_usage import TOTAL, token_counts
from .sandbox_git import _git, aplicar_patch, com_worktree, executar
from .snapshot import repository_root


AVALIADOR = "benchmarks/ab_contexto.py"
MANIFESTO = "MANIFESTO.sha256"
BRACO = "anaconda"
GENESE = "0" * 64
PRAZO_SUITE_S = 600.0
PRAZO_AVALIADOR_S = 1800.0
USD_POR_MILHAO_TOKENS = 15.0  # estimativa conservadora; ajuste com --usd-por-mtok
CONFIRMACAO = "RSI"
LIMITACOES = (
    "sem isolamento de rede: testes e avaliador executam código do candidato localmente, só com ambiente "
    "mínimo (sandbox_git.ambiente_minimo), cwd no worktree descartável e prazo",
    "orçamento de tokens/custo é conferido entre ciclos; uma única resposta pode ultrapassá-lo",
)


class IntegridadeViolada(ValueError):
    """Selo do conjunto, hash do avaliador congelado ou cadeia do diário divergiu: o RSI aborta."""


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

    @classmethod
    def de_ab(cls, dados: dict, braco: str = BRACO) -> "Metricas":
        try:
            geral = dados["agregados"]["geral"][braco]
            return cls(int(geral["completos"]), float(geral["recall_essenciais_medio"]),
                       float(geral["precisao_relevantes_media"]), int(geral["bytes_total"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"JSON do avaliador sem as métricas agregadas do braço {braco}.") from exc

    def chave(self) -> tuple:
        return self.completos, round(self.recall_essencial, 9), round(self.precisao, 9), -self.bytes


@dataclass(frozen=True)
class Guarda:
    """Aceite lexicográfico: nunca piora completos nem recall essencial; depois exige melhora estrita."""

    def decidir(self, base: Metricas, candidato: Metricas) -> tuple[bool, str]:
        b, c = base.chave(), candidato.chave()
        if c[0] < b[0]:
            return False, f"completos piorou: {candidato.completos} < {base.completos}"
        if c[1] < b[1]:
            return False, f"recall essencial piorou: {candidato.recall_essencial:.4f} < {base.recall_essencial:.4f}"
        if c > b:
            return True, "melhora lexicográfica estrita (completos, recall essencial, precisão, -bytes)"
        return False, "sem melhora estrita em (completos, recall essencial, precisão, -bytes)"


@dataclass(frozen=True)
class Proposta:
    diff: str
    tokens: int = 0
    custo_usd: float = 0.0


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


def _cadeia(caminho: Path) -> tuple[int, str]:
    if not caminho.exists():
        return 0, GENESE
    anterior, total = GENESE, 0
    for seq, linha in enumerate(caminho.read_text("utf-8").splitlines()):
        try:
            entrada = json.loads(linha)
            valido = (entrada["seq"] == seq and entrada["anterior"] == anterior
                      and entrada["hash"] == _hash_entrada(entrada))
        except (ValueError, KeyError, TypeError):
            valido = False
        if not valido:
            raise IntegridadeViolada(f"Diário RSI adulterado na entrada {seq}.")
        anterior, total = entrada["hash"], seq + 1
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
        fluxo.write(json.dumps(entrada, ensure_ascii=False) + "\n")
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
    saida = worktree.parent / "ab-saida.json"
    codigo = "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
    feito = executar([sys.executable, "-c", codigo, str(avaliador), str(dev_set), str(saida)], worktree,
                     PRAZO_AVALIADOR_S)
    if feito.codigo != 0 or feito.estourou_prazo:
        raise ValueError(f"O avaliador falhou (código {feito.codigo}): {feito.saida[-500:]}")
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

def _parada(orcamento: Orcamento, ciclos: int, tokens: int, custo: float, inicio: float, relogio) -> str | None:
    if relogio() - inicio >= orcamento.prazo_s:
        return "prazo"
    if ciclos >= orcamento.max_ciclos:
        return "max_ciclos"
    if tokens >= orcamento.max_tokens:
        return "max_tokens"
    if custo >= orcamento.max_custo_usd:
        return "max_custo_usd"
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


def _medir(ctx: _Contexto, worktree: Path) -> tuple[dict, Metricas]:
    verificar_selo(ctx.dev_set)
    _conferir_avaliador(ctx.avaliador, ctx.avaliador_sha)
    dados = ctx.avaliar(ctx.avaliador, worktree, ctx.dev_set)
    _conferir_avaliador(ctx.avaliador, ctx.avaliador_sha)
    verificar_selo(ctx.dev_set)
    return dados, Metricas.de_ab(dados)


def _candidato(ctx: _Contexto, diff: str, inventario, politica) -> tuple[list[str], Metricas | None]:
    validacao = validar_patch(diff, inventario, politica)
    if not validacao.aceito:
        return list(validacao.motivos), None
    with com_worktree(ctx.raiz, ctx.commit) as worktree:
        aplicado = aplicar_patch(worktree, diff)
        if aplicado.codigo != 0 or aplicado.estourou_prazo:
            return ["git apply --check falhou no worktree descartável"], None
        suite = executar(list(ctx.comando_suite), worktree, PRAZO_SUITE_S)
        if suite.codigo != 0 or suite.estourou_prazo:
            return [f"suíte reprovada (código {suite.codigo}, prazo estourado: {suite.estourou_prazo})"], None
        try:
            return [], _medir(ctx, worktree)[1]
        except IntegridadeViolada:
            raise
        except Exception as exc:  # avaliador quebrado pelo candidato = rejeição, não aborto
            return [f"avaliador falhou no candidato: {type(exc).__name__}: {str(exc)[:300]}"], None


def _um_ciclo(ctx, base, pedido, gerar_patch, data_dir, inventario, politica, diario_hash):
    with patch_attempt(data_dir, commit_base=ctx.commit, pedido_sha256=_sha(pedido)) as patch_id:
        proposta = gerar_patch(pedido)
        motivos, candidato = _candidato(ctx, proposta.diff, inventario, politica)
        if candidato is not None:
            aceito, motivo = Guarda().decidir(base, candidato)
            motivos = [] if aceito else [motivo]
        estado = "REJEITADO" if motivos else "VALIDADO"
        desfechos = {"diff": proposta.diff, "motivos": motivos, "metricas_base": asdict(base),
                     "metricas_candidato": asdict(candidato) if candidato else None,
                     "tokens": proposta.tokens, "custo_usd": proposta.custo_usd, "origem": "rsi",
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
    return _Contexto(raiz, commit, dev_set, avaliador, sha, avaliar, suite)


def executar_ciclo(repo: Path, dev_set: Path, *, gerar_patch: Callable[[str], Proposta], avaliar: Callable,
                   orcamento: Orcamento, data_dir: Path, comando_suite: Sequence[str] | None = None,
                   relogio: Callable[[], float] = time.monotonic) -> Relatorio:
    """Ciclos a partir do HEAD até bater o orçamento; aceito fica VALIDADO, nunca aplicado, commitado nem enviado."""
    inicio = relogio()
    data_dir = Path(data_dir)
    diario_hash = registrar(data_dir, "inicio", {"orcamento": asdict(orcamento), "limitacoes": list(LIMITACOES)})
    try:
        ctx = _preparar(repo, dev_set, data_dir, avaliar, comando_suite)
        selo = verificar_selo(ctx.dev_set)
        with com_worktree(ctx.raiz, ctx.commit) as worktree:
            dados_base, base = _medir(ctx, worktree)
        diario_hash = registrar(data_dir, "base", {
            "commit": ctx.commit, "avaliador_sha256": ctx.avaliador_sha, "manifesto_sha256": selo,
            "metricas": asdict(base), "suite": list(ctx.comando_suite)})
        inventario, politica = _inventario(ctx.raiz, ctx.commit), policy_for(data_dir, ctx.raiz)
        ciclos, tokens, custo, anteriores = [], 0, 0.0, []
        while (parada := _parada(orcamento, len(ciclos), tokens, custo, inicio, relogio)) is None:
            pedido = pedido_de_metricas(dados_base, anteriores)
            proposta, resultado = _um_ciclo(ctx, base, pedido, gerar_patch, data_dir, inventario, politica,
                                            diario_hash)
            ciclos.append(resultado)
            tokens, custo = tokens + proposta.tokens, custo + proposta.custo_usd
            anteriores += [f"ciclo {len(ciclos)}: {m}" for m in resultado.motivos[:3]]
            diario_hash = registrar(data_dir, "ciclo", {
                "patch_id": resultado.patch_id, "estado": resultado.estado, "motivos": list(resultado.motivos),
                "diff_sha256": _sha(proposta.diff), "metricas_base": asdict(base),
                "metricas_candidato": asdict(resultado.candidato) if resultado.candidato else None,
                "tokens": proposta.tokens, "custo_usd": proposta.custo_usd})
    except BaseException as exc:
        registrar(data_dir, "abortado", {"erro": f"{type(exc).__name__}: {str(exc)[:500]}"})
        raise
    registrar(data_dir, "fim", {"parada": parada, "ciclos": len(ciclos), "tokens": tokens, "custo_usd": custo})
    return Relatorio(base, tuple(ciclos), parada, tokens, custo)


# --- Produção: gerador via modo implementação e comando ----------------------

def gerador_por_implementacao(repo: Path, scope: str, data_dir: Path, *, provider: str, model: str,
                              blue: bool = False, usd_por_mtok: float = USD_POR_MILHAO_TOKENS):
    def gerar(pedido: str) -> Proposta:
        preparo = implementation.preparar(repo, scope, data_dir, pedido)
        reply = implementation.enviar(preparo.prompt, provider, model, blue)
        tokens = token_counts(reply.usage, provider)[TOTAL] or preparo.tokens_estimados
        try:
            diff = extrair_resposta(reply.text).patch
        except ValueError:
            diff = ""
        return Proposta(diff, tokens, tokens * usd_por_mtok / 1_000_000)
    return gerar


def _status(args) -> int:
    caminho = caminho_diario(args.ledger_dir)
    try:
        total = verificar_diario(caminho)
    except IntegridadeViolada as exc:
        print(f"Diário RSI: ADULTERADO — {exc}")
        return 1
    print(f"Diário RSI íntegro: {total} entradas ({caminho}).")
    for linha in caminho.read_text("utf-8").splitlines()[-10:] if total else ():
        entrada = json.loads(linha)
        dados = entrada["dados"]
        detalhe = dados.get("estado") or dados.get("parada") or dados.get("erro") or ""
        print(f"  {entrada['seq']:>4} {entrada['tipo']:<9} {dados.get('patch_id', '')} {detalhe}")
    return 0


def _ciclo(args) -> int:
    if not args.authorized or args.repo is None or args.dev_set is None or not args.scope:
        print("anaconda rsi ciclo exige --repo, --dev-set, --scope e --authorized. Nada foi enviado.", file=sys.stderr)
        return 2
    orcamento = Orcamento(args.max_ciclos, args.max_tokens, args.max_custo, args.prazo)
    verificar_selo(args.dev_set)
    estimado = implementation.preparar(args.repo, args.scope, args.ledger_dir, "estimativa").tokens_estimados
    print(f"Orçamento: até {orcamento.max_ciclos} ciclos, {orcamento.max_tokens} tokens, "
          f"US$ {orcamento.max_custo_usd:.2f}, prazo {orcamento.prazo_s:.0f} s.")
    print(f"Estimativa: ~{estimado} tokens de entrada por ciclo (~US$ {estimado * args.usd_por_mtok / 1e6:.2f}); "
          f"até ~{estimado * orcamento.max_ciclos} tokens em {orcamento.max_ciclos} ciclos. Provedor: {args.provider}.")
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
                                      blue=args.blue, usd_por_mtok=args.usd_por_mtok)
    relatorio = executar_ciclo(args.repo, args.dev_set, gerar_patch=gerar, avaliar=avaliar_com_ab,
                               orcamento=orcamento, data_dir=args.ledger_dir)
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
