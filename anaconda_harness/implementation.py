"""Modo implementação com patch: preparar o pedido, validar a resposta em worktree e aplicar após revisão humana."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import re
import sys

from . import claude_code, codex
from .ledger import patch_attempt, patch_record, patches, transicionar_patch, verificar_patch
from .locking import audit_lock
from .patch_prompt import PATCH_SCHEMA, RespostaPatch, extrair_resposta, montar_pedido
from .patching import Limites, Validacao, validar_patch
from .policy import ScopePolicy, policy_for
from .provenance import Reply, finish, require_identity
from .sandbox_git import Desfecho, _git, aplicar_patch, com_worktree, executar
from .snapshot import inventory, read_inventory, repository_root


PRAZO_TESTES_S = 300.0
BYTES_POR_TOKEN = 4  # estimativa grosseira de custo antes do envio
TETO_SAIDA_REGISTRO = 4000
_ALVO_TESTE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*(?:::[A-Za-z0-9_\[\]-]+)*\Z")
_ID = re.compile(r"patch_[0-9a-f]{32}\Z")
_CURTO = re.compile(r"[0-9a-f]{8}\Z")


@dataclass(frozen=True)
class Preparo:
    raiz: Path
    commit: str
    pedido: str
    prompt: str
    alvos: tuple[str, ...]
    inventario: frozenset[str]
    politica: ScopePolicy
    testes: tuple[str, ...]

    @property
    def bytes(self) -> int:
        return len(self.prompt.encode("utf-8"))

    @property
    def tokens_estimados(self) -> int:
        return -(-self.bytes // BYTES_POR_TOKEN)


@dataclass(frozen=True)
class Resultado:
    patch_id: str
    estado: str
    motivos: tuple[str, ...]
    diff: str
    resposta: RespostaPatch | None
    testes: dict | None


def _sha(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def id_curto(patch_id: str) -> str:
    return patch_id[len("patch_"):len("patch_") + 8]


def _alvos_teste(testes) -> tuple[str, ...]:
    for alvo in testes:
        caminho = alvo.partition("::")[0]
        if not _ALVO_TESTE.match(alvo) or ".." in caminho.split("/"):
            raise ValueError(f"Alvo de teste inválido: {alvo[:80]!r}. Use caminhos relativos do repositório.")
    return tuple(dict.fromkeys(testes))


def preparar(repo: Path, scope: str, data_dir: Path, pedido: str, testes=(), *,
             include_config: bool = False) -> Preparo:
    """Lê os alvos do inventário autorizado em HEAD e monta o prompt; nada é enviado aqui."""
    raiz = repository_root(repo)
    politica = policy_for(data_dir, raiz)
    if not politica.allow_send:
        raise ValueError("A política deste repositório bloqueia o envio ao provedor.")
    if not politica.includes(scope):
        raise ValueError("O escopo solicitado está fora da política deste repositório.")
    testes = _alvos_teste(testes)
    indice = inventory(raiz, scope, permits=politica.includes, include_config=include_config)
    alvos = read_inventory(indice, sorted(indice.entries)).files
    if not alvos:
        raise ValueError("Nenhum arquivo legível no escopo autorizado.")
    geral = inventory(raiz, ".", permits=politica.includes, include_config=include_config)
    if geral.commit != indice.commit:
        raise ValueError("O commit mudou durante a seleção. Repita o pedido.")
    mapa = "\n".join(sorted(geral.entries))
    prompt = montar_pedido(pedido, alvos, {}, mapa, True)
    return Preparo(raiz, indice.commit, pedido, prompt, tuple(sorted(alvos)), frozenset(geral.entries),
                   politica, testes)


def enviar(prompt: str, provider: str, model: str, blue: bool) -> Reply:
    """Mesmo transporte da conversa: Claude Code sem ferramentas ou Codex com o schema do patch."""
    if provider == "claude-code":
        reply = claude_code.complete(prompt, model, authorized=True)
    else:
        nativo: dict = {}
        texto, uso = codex.complete(prompt, model, blue, schema=PATCH_SCHEMA, execution=nativo)
        reply = Reply(texto, uso, nativo)
    finish(reply, model)
    if reply.execution["identity_status"] == "mismatch":
        require_identity(model, reply.execution)
    return reply


def _teste_novo(caminho: str) -> bool:
    nome = caminho.rpartition("/")[2]
    return nome.endswith(".py") and (nome.startswith("test_") or nome.endswith("_test.py"))


def _motivos_escopo(validacao: Validacao, preparo: Preparo) -> list[str]:
    motivos = []
    for caminho in validacao.arquivos:
        if caminho in preparo.inventario:
            if caminho not in preparo.alvos:
                motivos.append(f"arquivo fora dos alvos do pedido: {caminho}")
        elif not _teste_novo(caminho):
            motivos.append(f"arquivo novo que não é teste: {caminho}")
    return motivos


def _desfecho(d: Desfecho, comando=None) -> dict:
    registro = {**asdict(d), "saida": d.saida[-TETO_SAIDA_REGISTRO:]}
    return registro if comando is None else {"comando": list(comando), **registro}


def _verificar_em_worktree(preparo: Preparo, diff: str, novos: list[str]) -> tuple[list[str], dict]:
    alvos = [*preparo.testes, *(c for c in novos if c not in preparo.testes)]
    if not alvos:
        return ["nenhum teste para executar: o patch não traz teste novo e nenhum --testes foi indicado"], {}
    comando = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *alvos]
    with com_worktree(preparo.raiz, preparo.commit) as worktree:
        aplicado = aplicar_patch(worktree, diff)
        if aplicado.codigo != 0 or aplicado.estourou_prazo:
            return ["git apply --check falhou no worktree descartável"], {"aplicacao": _desfecho(aplicado)}
        testes = executar(comando, worktree, PRAZO_TESTES_S)
    extras = {"testes": _desfecho(testes, comando)}
    if testes.estourou_prazo:
        return [f"testes excederam o prazo de {PRAZO_TESTES_S:.0f} s"], extras
    if testes.codigo != 0:
        return [f"testes reprovados (código {testes.codigo})"], extras
    return [], extras


def _avaliar(preparo: Preparo, texto: str) -> tuple[list[str], str, RespostaPatch | None, dict]:
    try:
        resposta = extrair_resposta(texto)
    except ValueError as exc:
        return [str(exc)], "", None, {}
    validacao = validar_patch(resposta.patch, preparo.inventario, preparo.politica, Limites())
    motivos = [*validacao.motivos, *_motivos_escopo(validacao, preparo)]
    if motivos:
        return motivos, resposta.patch, resposta, {}
    novos = [c for c in validacao.arquivos if c not in preparo.inventario]
    motivos, extras = _verificar_em_worktree(preparo, resposta.patch, novos)
    return motivos, resposta.patch, resposta, extras


def implementar(preparo: Preparo, *, provider: str, model: str, blue: bool, data_dir: Path) -> Resultado:
    """Envia o pedido já confirmado, valida o patch e registra PROPOSTO→VALIDADO|REJEITADO."""
    with audit_lock(data_dir), patch_attempt(data_dir, commit_base=preparo.commit, pedido_sha256=_sha(preparo.pedido),
                                             arquivos=list(preparo.alvos)) as patch_id:
        reply = enviar(preparo.prompt, provider, model, blue)
        motivos, diff, resposta, extras = _avaliar(preparo, reply.text)
        estado = "REJEITADO" if motivos else "VALIDADO"
        desfechos = {"diff": diff, "motivos": motivos, "uso": reply.usage, **extras}
        if resposta is not None:
            desfechos["resposta"] = {"justificativa": resposta.justificativa, "testes_novos": list(resposta.testes_novos),
                                     "riscos": list(resposta.riscos)}
        campos = {"diff_sha256": _sha(diff)} if diff else {}
        if estado == "VALIDADO":
            campos["arquivos"] = _arquivos_diff(diff)
        transicionar_patch(data_dir, patch_id, estado, recibo_provedor=reply.execution, desfechos=desfechos,
                           motivo="; ".join(motivos)[:2000] or None, **campos)
    return Resultado(patch_id, estado, tuple(motivos), diff, resposta, extras.get("testes"))


def _arquivos_diff(diff: str) -> list[str]:
    return [linha.split(" b/", 1)[1] for linha in diff.splitlines() if linha.startswith("diff --git a/")]


def resolver_id(data_dir: Path, texto: str) -> str:
    if _ID.match(texto):
        return texto
    if not _CURTO.match(texto):
        raise ValueError("Informe o ID do patch (patch_…) ou o ID curto de 8 caracteres. Consulte /patches.")
    achados = [r["id"] for r in patches(data_dir, 1000) if id_curto(r["id"]) == texto]
    if len(achados) != 1:
        raise ValueError("ID curto desconhecido ou ambíguo. Use o ID completo em /patches.")
    return achados[0]


def _head(raiz: Path) -> str:
    saida = _git(raiz, ["rev-parse", "--verify", "HEAD^{commit}"])
    if saida.codigo != 0:
        raise ValueError("Não foi possível ler o HEAD do repositório.")
    return saida.saida.strip()


def diff_validado(data_dir: Path, patch_id: str) -> tuple[dict, str]:
    """Reconfere selo e sha256 do diff de um patch VALIDADO."""
    registro = patch_record(data_dir, patch_id)
    verificar_patch(registro)
    if registro["estado"] != "VALIDADO":
        raise ValueError(f"Só patches VALIDADO podem ser aplicados; este está {registro['estado']}.")
    diff = (registro["desfechos"] or {}).get("diff")
    if not isinstance(diff, str) or not diff or _sha(diff) != registro["diff_sha256"]:
        raise ValueError("Falha de integridade: o diff registrado diverge do sha256 validado.")
    return registro, diff


def aplicar(data_dir: Path, repo: Path, patch_id: str) -> dict:
    """Aplica só na árvore de trabalho (git apply, sem índice, commit ou push) e marca APLICADO."""
    with audit_lock(data_dir):
        registro, diff = diff_validado(data_dir, patch_id)
        raiz = repository_root(repo)
        if _head(raiz) != registro["commit_base"]:
            raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar.")
        feito = aplicar_patch(raiz, diff)
        if feito.codigo != 0 or feito.estourou_prazo:
            raise ValueError("git apply recusou o patch na árvore de trabalho: " + feito.saida[-500:].strip())
        return transicionar_patch(data_dir, patch_id, "APLICADO", somente_de="VALIDADO")


def descartar(data_dir: Path, patch_id: str) -> dict:
    with audit_lock(data_dir):
        registro = transicionar_patch(data_dir, patch_id, "DESCARTADO", somente_de="VALIDADO")
    if registro is None:
        raise ValueError("Só patches VALIDADO podem ser descartados.")
    return registro
