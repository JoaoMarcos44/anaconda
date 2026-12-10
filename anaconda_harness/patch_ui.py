"""Console de patches: propor, revisar, validar, aplicar, descartar e listar."""
from __future__ import annotations

import sys

from . import implementation
from .display import safe_text as _safe
from .ledger import patches
from .privacy import display_path
from .review import DESTINATIONS
from .snapshot import repository_root


def _interativo() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def _separar_testes(arg: str) -> tuple[tuple[str, ...], str]:
    partes, testes = arg.split(), []
    while partes and partes[0].startswith("--testes="):
        testes.extend(t for t in partes.pop(0)[len("--testes="):].split(",") if t)
    if not partes:
        raise ValueError("Use /implementar [--testes=CAMINHO[,CAMINHO]] TEXTO.")
    return tuple(testes), " ".join(partes)


def _resumo(session, preparo) -> None:
    print(f"\nDestino: {DESTINATIONS[session.provider]} · {_safe(session.model)}")
    if session.provider == "codex":
        print("O Codex não informa o modelo efetivo: a identidade do patch ficará inconclusiva.")
    print(f"Repositório: {_safe(display_path(str(preparo.raiz)))}\nCommit base: {preparo.commit}")
    print(f"Arquivos-alvo ({len(preparo.alvos)}):")
    for caminho in preparo.alvos:
        print(f"  - {_safe(caminho)}")
    print(f"Prompt: {preparo.bytes} bytes UTF-8 · custo estimado ≈ {preparo.tokens_estimados} tokens de entrada")
    testes = ", ".join(preparo.testes) or "somente os testes novos do patch"
    print(f"Testes no worktree descartável: {_safe(testes)}")


def _mostrar_diff(diff: str) -> None:
    for linha in diff.splitlines():
        print("  " + _safe(linha))


def _mostrar_resultado(resultado) -> None:
    print(f"\nPatch {resultado.patch_id} (ID curto {implementation.id_curto(resultado.patch_id)}) · {resultado.estado}")
    if resultado.resposta is not None:
        print(f"Justificativa: {_safe(resultado.resposta.justificativa)}")
        for risco in resultado.resposta.riscos:
            print(f"  risco: {_safe(risco)}")
    for motivo in resultado.motivos:
        print(f"  motivo: {_safe(motivo)}")
    if resultado.diff:
        print("Diff proposto:")
        _mostrar_diff(resultado.diff)
    if resultado.testes:
        situacao = "prazo estourado" if resultado.testes["estourou_prazo"] else f"código {resultado.testes['codigo']}"
        print(f"Testes: {situacao} em {resultado.testes['tempo']:.1f} s")
        print(_safe(resultado.testes["saida"][-1500:]))
    if resultado.estado == "PROPOSTO":
        print("Nenhum código do patch foi executado. Revise o diff completo e use /validar ID.")
    elif resultado.estado == "VALIDADO":
        print("Nada foi aplicado. Revise o diff e use /aplicar ID ou /descartar ID.")


def _implementar(session, arg: str, authorized: bool) -> None:
    testes, pedido = _separar_testes(arg)
    preparo = implementation.preparar(session.repo, session.scope, session.data_dir, pedido, testes,
                                      include_config=session.include_config)
    _resumo(session, preparo)
    if not authorized and input("Autoriza enviar este pedido de patch? Digite sim: ").strip().casefold() != "sim":
        raise ValueError("Pedido de patch cancelado. Nada foi enviado.")
    resultado = implementation.implementar(preparo, provider=session.provider, model=session.model,
                                           blue=session.blue, data_dir=session.data_dir)
    _mostrar_resultado(resultado)


def _confirmar_validacao(session, patch_id: str) -> str:
    revisado = getattr(session, "revisado", None)
    if revisado is not None:
        if revisado != patch_id:
            raise ValueError("--yes-i-reviewed deve repetir exatamente o ID completo do patch. Nada foi executado.")
        return patch_id
    if not _interativo():
        raise ValueError("Validar exige confirmação em terminal interativo ou --yes-i-reviewed PATCH_ID. "
                         "Nada foi executado.")
    if input("Executar os testes deste diff após a revisão? Digite sim: ").strip().casefold() != "sim":
        raise ValueError("Validação cancelada. Nenhum código do patch foi executado.")
    if input("Digite o ID curto do patch revisado para confirmar: ").strip() != implementation.id_curto(patch_id):
        raise ValueError("ID curto não confere. Nenhum código do patch foi executado.")
    return patch_id


def _validar(session, arg: str) -> None:
    patch_id = implementation.resolver_id(session.data_dir, arg)
    registro, diff = implementation.diff_proposto(session.data_dir, patch_id)
    head = implementation._head(repository_root(session.repo))
    print(f"\nPatch {patch_id} · ID curto {implementation.id_curto(patch_id)} · base {registro['commit_base']}"
          f" · HEAD {head}")
    if head != registro["commit_base"]:
        raise ValueError("O HEAD mudou desde a proposta. Peça outro patch antes de validar. Nada foi executado.")
    print("Diff completo aguardando revisão:")
    _mostrar_diff(diff)
    revisado = _confirmar_validacao(session, patch_id)
    resultado = implementation.validar(session.data_dir, session.repo, patch_id, reviewed_patch_id=revisado)
    _mostrar_resultado(resultado)


def _confirmar_aplicacao(session, patch_id: str) -> None:
    revisado = getattr(session, "revisado", None)
    if revisado is not None:
        if revisado != patch_id:
            raise ValueError("--yes-i-reviewed deve repetir exatamente o ID completo do patch. Nada foi aplicado.")
        return
    if not _interativo():
        raise ValueError("Aplicar exige confirmação em terminal interativo ou --yes-i-reviewed PATCH_ID. "
                         "Nada foi aplicado.")
    if input("Aplicar este patch na árvore de trabalho (sem commit)? Digite sim: ").strip().casefold() != "sim":
        raise ValueError("Aplicação cancelada.")
    if input("Digite o ID curto do patch para confirmar: ").strip() != implementation.id_curto(patch_id):
        raise ValueError("ID curto não confere. Aplicação cancelada.")


def _aplicar(session, arg: str) -> None:
    patch_id = implementation.resolver_id(session.data_dir, arg)
    registro, diff = implementation.diff_validado(session.data_dir, patch_id)
    head = implementation._head(repository_root(session.repo))
    print(f"\nPatch {patch_id} · ID curto {implementation.id_curto(patch_id)} · base {registro['commit_base']}"
          f" · HEAD {head}")
    if head != registro["commit_base"]:
        raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar. "
                         "Nada foi aplicado.")
    testes = (registro["desfechos"] or {}).get("testes") or {}
    print(f"Testes na validação: código {testes.get('codigo')} · {_safe(' '.join(testes.get('comando', [])[3:]))}")
    _mostrar_diff(diff)
    _confirmar_aplicacao(session, patch_id)
    implementation.aplicar(session.data_dir, session.repo, patch_id)
    print(f"Patch {patch_id} APLICADO na árvore de trabalho. Nada foi commitado; revise com git diff.")


def _listar(session) -> None:
    registros = patches(session.data_dir)
    if not registros:
        print("Nenhum patch registrado neste perfil.")
    for r in registros:
        motivo = f" · {_safe(r['motivo'][:120])}" if r["motivo"] else ""
        print(f"{implementation.id_curto(r['id'])}  {r['id']}  {r['estado']:<10} {r['criado_em'][:19]}  "
              f"{_safe(', '.join(r['arquivos']))}{motivo}")


def handle_patch(session, command: str, arg: str | None, *, authorized: bool = False) -> None:
    if command == "/implementar":
        _implementar(session, arg or "", authorized)
    elif command == "/validar":
        _validar(session, arg)
    elif command == "/aplicar":
        _aplicar(session, arg)
    elif command == "/descartar":
        registro = implementation.descartar(session.data_dir, implementation.resolver_id(session.data_dir, arg))
        print(f"Patch {registro['id']} DESCARTADO.")
    else:
        _listar(session)
