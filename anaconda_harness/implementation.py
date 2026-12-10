"""Modo implementação com patch: preparar o pedido, validar a resposta em worktree e aplicar após revisão humana."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import re
import sys

from . import claude_code, codex
from .ledger import patch_record, patches, registrar_patch, transicionar_patch, verificar_patch, vincular_proposta
from .locking import audit_lock
from .patch_prompt import PATCH_SCHEMA, RespostaPatch, extrair_resposta, montar_pedido
from .patching import Limites, Validacao, motivos_aplicado, validar_patch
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
class _ContextoValidacao:
    raiz: Path
    commit: str
    testes: tuple[str, ...]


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


def _blocos_de(diff: str, caminhos) -> str:
    """Só os blocos `diff --git` dos caminhos pedidos, com o caminho lido como em _arquivos_diff."""
    alvo, partes, incluir = set(caminhos), [], False
    for linha in diff.splitlines(keepends=True):
        if linha.startswith("diff --git "):
            cabeca = linha.rstrip("\r\n")
            incluir = cabeca.startswith("diff --git a/") and cabeca.split(" b/", 1)[1] in alvo
        if incluir:
            partes.append(linha)
    return "".join(partes)


def _red_na_base(preparo: Preparo | _ContextoValidacao, diff: str,
                 testes_novos: list[str]) -> tuple[list[str], dict]:
    """Os testes novos, sozinhos sobre o commit base, precisam falhar (código 1) ou não coletar (código 2)."""
    comando = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *testes_novos]
    with com_worktree(preparo.raiz, preparo.commit) as worktree:
        aplicado = aplicar_patch(worktree, _blocos_de(diff, testes_novos))
        if aplicado.codigo != 0 or aplicado.estourou_prazo:
            return ["git apply dos testes novos falhou no worktree da base"], {"aplicacao_base": _desfecho(aplicado)}
        base = executar(comando, worktree, PRAZO_TESTES_S)
    extras = {"testes_base": _desfecho(base, comando)}
    if base.estourou_prazo:
        return [f"testes novos na base excederam o prazo de {PRAZO_TESTES_S:.0f} s"], extras
    if base.codigo == 0:
        return ["teste novo não falha na base (sem RED)"], extras
    if base.codigo not in (1, 2):
        return [f"testes novos na base terminaram com código {base.codigo}, não com RED (1 ou 2)"], extras
    return [], extras


def _verificar_em_worktree(preparo: Preparo | _ContextoValidacao, diff: str,
                           novos: list[str]) -> tuple[list[str], dict]:
    alvos = [*preparo.testes, *(c for c in novos if c not in preparo.testes)]
    if not alvos:
        return ["nenhum teste para executar: o patch não traz teste novo e nenhum --testes foi indicado"], {}
    testes_novos = [c for c in novos if _teste_novo(c) and c not in preparo.testes]
    extras_base: dict = {}
    if testes_novos:
        motivos, extras_base = _red_na_base(preparo, diff, testes_novos)
        if motivos:
            return motivos, extras_base
    motivos, extras = _green_no_candidato(preparo, diff, alvos)
    return motivos, {**extras_base, **extras}


def _green_no_candidato(preparo: Preparo | _ContextoValidacao, diff: str,
                        alvos: list[str]) -> tuple[list[str], dict]:
    comando = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *alvos]
    with com_worktree(preparo.raiz, preparo.commit) as worktree:
        aplicado = aplicar_patch(worktree, diff)
        if aplicado.codigo != 0 or aplicado.estourou_prazo:
            return ["git apply --check falhou no worktree descartável"], {"aplicacao": _desfecho(aplicado)}
        if motivos := motivos_aplicado(worktree, diff):
            return motivos, {"aplicacao": _desfecho(aplicado)}
        testes = executar(comando, worktree, PRAZO_TESTES_S)
    extras = {"testes": _desfecho(testes, comando)}
    if testes.estourou_prazo:
        return [f"testes excederam o prazo de {PRAZO_TESTES_S:.0f} s"], extras
    if testes.codigo != 0:
        return [f"testes reprovados (código {testes.codigo})"], extras
    return [], extras


def _avaliar(preparo: Preparo, texto: str) -> tuple[list[str], str, RespostaPatch | None, list[str]]:
    """Interpreta e valida o diff como dados; nunca aplica nem executa conteúdo da resposta."""
    try:
        resposta = extrair_resposta(texto)
    except ValueError as exc:
        return [str(exc)], "", None, []
    validacao = validar_patch(resposta.patch, preparo.inventario, preparo.politica, Limites())
    motivos = [*validacao.motivos, *_motivos_escopo(validacao, preparo)]
    if motivos:
        return motivos, resposta.patch, resposta, []
    novos = [c for c in validacao.arquivos if c not in preparo.inventario]
    return [], resposta.patch, resposta, novos


def implementar(preparo: Preparo, *, provider: str, model: str, blue: bool, data_dir: Path) -> Resultado:
    """Envia o pedido e registra a resposta para revisão; não executa código do candidato."""
    with audit_lock(data_dir):
        patch_id = registrar_patch(data_dir, commit_base=preparo.commit, pedido_sha256=_sha(preparo.pedido),
                                   arquivos=list(preparo.alvos))
        try:
            reply = enviar(preparo.prompt, provider, model, blue)
            motivos, diff, resposta, novos = _avaliar(preparo, reply.text)
            desfechos = {"diff": diff, "motivos": motivos, "uso": reply.usage,
                         "testes_solicitados": list(preparo.testes), "testes_novos": novos}
            if resposta is not None:
                desfechos["resposta"] = {
                    "justificativa": resposta.justificativa,
                    "testes_novos": list(resposta.testes_novos),
                    "riscos": list(resposta.riscos),
                }
            if motivos:
                transicionar_patch(data_dir, patch_id, "REJEITADO", recibo_provedor=reply.execution,
                                   desfechos=desfechos, diff_sha256=_sha(diff) if diff else None,
                                   motivo="; ".join(motivos)[:2000] or None)
                estado = "REJEITADO"
            else:
                vincular_proposta(data_dir, patch_id, diff_sha256=_sha(diff), arquivos=_arquivos_diff(diff),
                                  recibo_provedor=reply.execution, desfechos=desfechos)
                estado = "PROPOSTO"
        except BaseException as exc:
            transicionar_patch(data_dir, patch_id, "REJEITADO", somente_de="PROPOSTO",
                               motivo=f"erro: {type(exc).__name__}")
            raise
    return Resultado(patch_id, estado, tuple(motivos), diff, resposta, None)


def diff_proposto(data_dir: Path, patch_id: str) -> tuple[dict, str]:
    """Reconfere selo e sha256 do diff inerte que aguarda revisão."""
    registro = patch_record(data_dir, patch_id)
    verificar_patch(registro)
    if registro["estado"] != "PROPOSTO":
        raise ValueError(f"Só patches PROPOSTO podem ser validados; este está {registro['estado']}.")
    diff = (registro["desfechos"] or {}).get("diff")
    if not isinstance(diff, str) or not diff or _sha(diff) != registro["diff_sha256"]:
        raise ValueError("Falha de integridade: o diff proposto diverge do sha256 registrado.")
    return registro, diff


def _alvos_da_proposta(registro: dict) -> tuple[tuple[str, ...], list[str]]:
    desfechos = registro.get("desfechos")
    if not isinstance(desfechos, dict):
        raise ValueError("Falha de integridade: faltam os alvos de teste da proposta.")
    solicitados, novos = desfechos.get("testes_solicitados"), desfechos.get("testes_novos")
    if not isinstance(solicitados, list) or not isinstance(novos, list):
        raise ValueError("Falha de integridade: alvos de teste inválidos na proposta.")
    if not all(isinstance(c, str) for c in solicitados):
        raise ValueError("Falha de integridade: alvos de teste inválidos na proposta.")
    testes = _alvos_teste(solicitados)
    if (not all(isinstance(c, str) and _teste_novo(c) for c in novos) or len(set(novos)) != len(novos)
            or not set(novos).issubset(registro["arquivos"])):
        raise ValueError("Falha de integridade: testes novos inválidos na proposta.")
    return testes, novos


def validar(data_dir: Path, repo: Path, patch_id: str, *, reviewed_patch_id: str) -> Resultado:
    """Executa a validação somente após aprovação separada vinculada ao ID completo exibido."""
    if reviewed_patch_id != patch_id or not _ID.match(reviewed_patch_id):
        raise ValueError("A validação exige revisão separada e o ID completo exato do patch. Nada foi executado.")
    with audit_lock(data_dir):
        registro, diff = diff_proposto(data_dir, patch_id)
        raiz = repository_root(repo)
        if _head(raiz) != registro["commit_base"]:
            raise ValueError("O HEAD mudou desde a proposta. Peça outro patch antes de validar. Nada foi executado.")
        testes, novos = _alvos_da_proposta(registro)
        contexto = _ContextoValidacao(raiz, registro["commit_base"], testes)
        motivos, extras = _verificar_em_worktree(contexto, diff, novos)
        estado = "REJEITADO" if motivos else "VALIDADO"
        desfechos = {**registro["desfechos"], "motivos": motivos, **extras}
        atualizado = transicionar_patch(data_dir, patch_id, estado, somente_de="PROPOSTO",
                                        desfechos=desfechos, motivo="; ".join(motivos)[:2000] or None)
        if atualizado is None:
            raise ValueError("O estado do patch mudou antes da validação. Nada foi executado novamente.")
    return Resultado(patch_id, estado, tuple(motivos), diff, None, extras.get("testes"))


def _arquivos_diff(diff: str) -> list[str]:
    return [linha.split(" b/", 1)[1] for linha in diff.splitlines() if linha.startswith("diff --git a/")]


def resolver_id(data_dir: Path, texto: str) -> str:
    if _ID.match(texto):
        return texto
    if not _CURTO.match(texto):
        raise ValueError("Informe o ID do patch (patch_…) ou o ID curto de 8 caracteres. Consulte /patches.")
    achados = [r["id"] for r in patches(data_dir, 1000) if id_curto(r["id"]) == texto]
    if not achados:
        raise ValueError("ID curto desconhecido. Consulte /patches.")
    if len(achados) > 1:
        raise ValueError(f"ID curto ambíguo ({len(achados)} patches). Use o ID completo.")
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


def _existentes_em_head(raiz: Path, arquivos: list[str]) -> list[str]:
    if not arquivos:
        return []
    saida = _git(raiz, ["ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *arquivos])
    if saida.codigo != 0 or saida.estourou_prazo:
        raise ValueError("Não foi possível listar os arquivos tocados em HEAD. Nada foi aplicado.")
    return [c for c in saida.saida.split("\0") if c]


def _modo_eol(raiz: Path, existentes: list[str]) -> list[str]:
    """Árvore CRLF sobre índice LF (core.autocrlf só no escopo system, ignorado aqui) exige autocrlf explícito."""
    if not existentes:
        return []
    saida = _git(raiz, ["ls-files", "--eol", "-z", "--", *existentes])
    if saida.codigo != 0 or saida.estourou_prazo:
        raise ValueError("Não foi possível ler os fins de linha dos arquivos tocados. Nada foi aplicado.")
    eols = [entrada.split("\t", 1)[0].split()[:2] for entrada in saida.saida.split("\0") if entrada]
    crlf = [w == "w/crlf" for _, w in eols]
    if not any(crlf):
        return []
    if not all(crlf):
        raise ValueError("Arquivos tocados misturam CRLF e LF na árvore; nada foi aplicado.")
    return ["-c", "core.autocrlf=true"] if all(i == "i/lf" for i, _ in eols) else []


def _conferir_arvore(raiz: Path, extra: list[str], arquivos: list[str], existentes: list[str]) -> None:
    if existentes:
        limpo = _git(raiz, [*extra, "diff", "--quiet", "HEAD", "--", *existentes])
        if limpo.codigo == 1:
            raise ValueError("Arquivos tocados pelo patch têm alterações locais; faça commit ou stash antes. "
                             "Nada foi aplicado.")
        if limpo.codigo != 0 or limpo.estourou_prazo:
            raise ValueError("Não foi possível conferir alterações locais nos arquivos tocados. Nada foi aplicado.")
    if any((raiz / c).exists() for c in arquivos if c not in existentes):
        raise ValueError("Arquivos novos do patch já existem na árvore; mova-os ou remova-os antes. "
                         "Nada foi aplicado.")


def aplicar(data_dir: Path, repo: Path, patch_id: str) -> dict:
    """Aplica só na árvore de trabalho (git apply, sem índice, commit ou push) e marca APLICADO."""
    with audit_lock(data_dir):
        registro, diff = diff_validado(data_dir, patch_id)
        raiz = repository_root(repo)
        if _head(raiz) != registro["commit_base"]:
            raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar.")
        arquivos = list(registro["arquivos"])
        existentes = _existentes_em_head(raiz, arquivos)
        extra = _modo_eol(raiz, existentes)
        _conferir_arvore(raiz, extra, arquivos, existentes)
        dados = diff.encode("utf-8")
        for args in (["apply", "--check", "-"], ["apply", "-"]):
            feito = _git(raiz, [*extra, *args], dados)
            if feito.codigo != 0 or feito.estourou_prazo:
                raise ValueError("git apply recusou o patch na árvore de trabalho: " + feito.saida[-500:].strip())
        try:
            registro = transicionar_patch(data_dir, patch_id, "APLICADO", somente_de="VALIDADO")
        except BaseException as exc:
            if _git(raiz, [*extra, "apply", "-R", "-"], dados).codigo != 0:
                exc.add_note("A aplicação não pôde ser desfeita automaticamente; revise com git diff.")
            raise
        if registro is None:
            if _git(raiz, [*extra, "apply", "-R", "-"], dados).codigo != 0:
                raise ValueError("O estado do patch mudou durante a aplicação e desfazê-la falhou; revise com git diff.")
            raise ValueError("O estado do patch mudou durante a aplicação; a aplicação foi desfeita.")
        return registro


def descartar(data_dir: Path, patch_id: str) -> dict:
    with audit_lock(data_dir):
        estado = patch_record(data_dir, patch_id)["estado"]
        if estado not in {"PROPOSTO", "VALIDADO"}:
            raise ValueError(f"Só patches PROPOSTO ou VALIDADO podem ser descartados; este está {estado}.")
        registro = transicionar_patch(data_dir, patch_id, "DESCARTADO", somente_de=estado)
        if registro is None:
            raise ValueError("O estado do patch mudou antes do descarte.")
    return registro
