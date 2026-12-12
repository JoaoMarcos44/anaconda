"""Console de patches: /implementar, /aplicar (dupla confirmação), /descartar e /patches."""
from __future__ import annotations

import sys

from . import console_ui, implementation, motion, theme
from .display import Cancelado, readable, safe_text as _safe
from .ledger import patches
from .privacy import display_path
from .review import DESTINATIONS
from .snapshot import repository_root
from .theme import Field, Item, Line, Note, Spans, Title, emit


def _rich() -> bool:
    return theme.mode().rich


def _interativo() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def _separar_testes(arg: str) -> tuple[tuple[str, ...], str]:
    partes, testes = arg.split(), []
    while partes and partes[0].startswith("--testes="):
        testes.extend(t for t in partes.pop(0)[len("--testes="):].split(",") if t)
    if not partes:
        raise ValueError("Use /implementar [--testes=CAMINHO[,CAMINHO]] TEXTO.")
    return tuple(testes), " ".join(partes)


def _resumo_rico(session, preparo) -> None:
    blocks = [Title("Pedido de patch"), Field("Destino", DESTINATIONS[session.provider]),
              Field("Modelo", _safe(session.model))]
    if session.provider == "codex":
        blocks.append(Note("O Codex não informa o modelo efetivo: a identidade do patch ficará inconclusiva.", "warn"))
    testes = ", ".join(preparo.testes) or "somente os testes novos do patch"
    blocks += [Field("Repositório", _safe(display_path(str(preparo.raiz)))), Field("Commit base", preparo.commit),
               Field("Prompt", f"{preparo.bytes} bytes UTF-8"),
               Field("Custo estimado", f"≈ {preparo.tokens_estimados} tokens de entrada"),
               Field("Testes", f"{_safe(testes)} · worktree descartável"),
               Title("Arquivos-alvo", note=str(len(preparo.alvos)), level=2)]
    blocks += [Item(_safe(caminho)) for caminho in preparo.alvos]
    emit(*blocks)


def _resumo(session, preparo) -> None:
    if _rich():
        _resumo_rico(session, preparo)
        return
    blocks = [Line(""), Field("Destino", f"{DESTINATIONS[session.provider]} · {_safe(session.model)}")]
    if session.provider == "codex":
        blocks.append(Note("O Codex não informa o modelo efetivo: a identidade do patch ficará inconclusiva.", "warn"))
    blocks += [Field("Repositório", _safe(display_path(str(preparo.raiz)))), Field("Commit base", preparo.commit),
               Line(f"Arquivos-alvo ({len(preparo.alvos)}):")]
    blocks += [Item(_safe(caminho)) for caminho in preparo.alvos]
    testes = ", ".join(preparo.testes) or "somente os testes novos do patch"
    blocks += [Field("Prompt", f"{preparo.bytes} bytes UTF-8 · custo estimado ≈ {preparo.tokens_estimados} "
                               "tokens de entrada"),
               Field("Testes no worktree descartável", _safe(testes))]
    emit(*blocks)


def _estilo_diff(linha: str) -> str:
    if linha.startswith(("+++", "---")):
        return "muted"
    if linha.startswith("+"):
        return "diff.add"
    if linha.startswith("-"):
        return "diff.del"
    if linha.startswith("@@"):
        return "diff.hunk"
    return ""


_SAIDA = 1500  # characters of test output shown
_MOTIVO = 120  # characters of a reason in /patches


def _corte(texto: str, limite: int) -> str:
    return texto if len(texto) <= limite else texto[:limite - 1].rstrip() + "…"


def _resumo_diff(linhas: list[str]) -> str:
    """``2 arquivos · +12 −3`` (files from the ``+++`` headers)."""
    arquivos = sum(1 for linha in linhas if linha.startswith("+++ "))
    mais = sum(1 for linha in linhas if linha.startswith("+") and not linha.startswith("+++"))
    menos = sum(1 for linha in linhas if linha.startswith("-") and not linha.startswith("---"))
    m = theme.mode()
    return (f"{arquivos} {'arquivo' if arquivos == 1 else 'arquivos'} {theme.glyph('dot', m)} "
            f"+{mais} {'−' if m.unicode else '-'}{menos}")


def _linhas(diff: str) -> list[str]:
    """Lines of the diff (LF only), a CRLF's ``\\r`` dropped and tabs as spaces (readable, still escaped later)."""
    return [readable(linha.removesuffix("\r")) for linha in diff.removesuffix("\n").split("\n")]


def _mostrar_diff(diff: str) -> None:
    linhas = _linhas(diff)  # only LF splits: safe_text shows any other break as \u000d etc.
    if _rich():  # broken by cell, the line style kept, a continuation marker in the sign column
        from .terminal import code_fragments
        theme.emit_fragments(code_fragments([(linha, _estilo_diff(linha)) for linha in linhas], indent=2))
        return
    emit(*(Spans((("", "  "), (_estilo_diff(linha), _safe(linha))), hang=4) for linha in linhas))


def _situacao(testes: dict) -> Note:
    situacao = "prazo estourado" if testes["estourou_prazo"] else f"código {testes['codigo']}"
    aprovado = not testes["estourou_prazo"] and testes["codigo"] == 0
    return Note(f"{situacao} em {testes['tempo']:.1f} s", "ok" if aprovado else "error")


def _titulo_patch(patch_id: str, estado: str) -> list:
    """Rich: ``▸ Patch <curto>  ESTADO`` (the state in its tone) and the full ID as a field."""
    m = theme.mode()
    return [Line(""), Spans((("accent", theme.glyph("marker", m) + " "),
                             ("title", f"Patch {implementation.id_curto(patch_id)}"), ("", "  "),
                             (_ESTADOS.get(estado, ""), _safe(estado))), hang=2),
            Field("ID", _safe(patch_id))]


def _working(label: str):
    """The snake while the provider or the tests run (rich terminal only)."""
    return motion.Waiting(f"{label} · {motion.HINT}")


def _mostrar_saida(testes: dict, rotulo: str) -> None:
    """``Testes: código 1 em 1.5 s`` and the last characters of the output (escaped)."""
    nota = _situacao(testes)
    saida = readable(testes.get("saida") or "")[-_SAIDA:]
    cortada = len(testes.get("saida") or "") > _SAIDA
    emit(Note(f"{rotulo}: {nota.text}", nota.kind))
    if _rich():
        from .terminal import code_fragments
        if cortada:
            emit(Line(f"  (últimos {_SAIDA} caracteres)", "muted"))
        theme.emit_fragments(code_fragments([(linha, "muted") for linha in saida.splitlines()], indent=2))
    else:  # Line keeps the output's line breaks (safe_text with keep_newlines)
        emit(*([Line(f"(últimos {_SAIDA} caracteres)", "muted")] if cortada else []), Line(saida, "muted"))


def _mostrar_resultado(resultado) -> None:
    rich = _rich()
    if rich:
        blocks = _titulo_patch(resultado.patch_id, resultado.estado)
    else:
        blocks = [Title(f"Patch {resultado.patch_id} (ID curto {implementation.id_curto(resultado.patch_id)}) · "
                        f"{resultado.estado}")]
    if resultado.resposta is not None:
        blocks.append(Field("Justificativa", _safe(resultado.resposta.justificativa)))
        blocks += [Field("Risco", _safe(risco), indent="  ", tone="warn") for risco in resultado.resposta.riscos]
    blocks += [Field("Motivo", _safe(motivo), indent="  ", tone="error") for motivo in resultado.motivos]
    emit(*blocks)
    if resultado.diff:
        emit(Title("Diff proposto", note=_resumo_diff(_linhas(resultado.diff)), level=2) if rich
             else Line("Diff proposto:", "title"))
        _mostrar_diff(resultado.diff)
    if resultado.testes:
        _mostrar_saida(resultado.testes, "Testes")
    if resultado.estado == "VALIDADO":
        curto = implementation.id_curto(resultado.patch_id)
        emit(Note("Nada foi aplicado ou executado. Revise o diff acima.", "warn"),
             Line(f"Próximo: /aplicar {curto} ou /descartar {curto}", "muted"))


def _implementar(session, arg: str, authorized: bool) -> None:
    testes, pedido = _separar_testes(arg)
    preparo = implementation.preparar(session.repo, session.scope, session.data_dir, pedido, testes,
                                      include_config=session.include_config)
    _resumo(session, preparo)
    if not authorized and console_ui.ask("Enviar este pedido de patch? Digite sim para enviar (Enter cancela): "
                                         ).strip().casefold() != "sim":
        raise Cancelado("Cancelado. Nada foi enviado.")
    with _working(f"Pedindo o patch ao {DESTINATIONS[session.provider]}"):
        resultado = implementation.implementar(preparo, provider=session.provider, model=session.model,
                                               blue=session.blue, data_dir=session.data_dir)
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
    pergunta = ("Revise o diff acima. Executar os testes do candidato com sua autoridade local e, se aprovados, "
                "aplicar o patch (sem commit)? Digite sim para continuar (Enter cancela): ")
    if console_ui.ask(pergunta).strip().casefold() != "sim":
        raise Cancelado("Cancelado. Nada foi aplicado.")
    if console_ui.ask("Digite o ID curto do patch para confirmar: ").strip() != implementation.id_curto(patch_id):
        raise ValueError("ID curto não confere. Nada foi aplicado.")


def _aplicar(session, arg: str) -> None:
    patch_id = implementation.resolver_id(session.data_dir, arg)
    registro, diff = implementation.diff_validado(session.data_dir, patch_id)
    head = implementation._head(repository_root(session.repo))
    if _rich():
        emit(*_titulo_patch(patch_id, registro["estado"]), Field("Commit base", _safe(registro["commit_base"])),
             Field("HEAD", _safe(head), tone="" if head == registro["commit_base"] else "error"))
    else:
        emit(Title(f"Patch {patch_id} · ID curto {implementation.id_curto(patch_id)} · base {registro['commit_base']}"
                   f" · HEAD {head}"))
    if head != registro["commit_base"]:
        raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar. "
                         "Nada foi aplicado.")
    testes = (registro["desfechos"] or {}).get("testes") or {}
    if testes:
        emit(Field("Testes na validação", f"código {testes.get('codigo')} · "
                                          f"{_safe(' '.join(testes.get('comando', [])[3:]))}"))
    else:
        emit(Note("Testes: aguardando revisão do diff; nenhum código candidato foi executado.", "info"))
    if _rich():
        emit(Line("  " + _resumo_diff(_linhas(diff)), "muted"))
    _mostrar_diff(diff)
    _confirmar_aplicacao(session, patch_id)
    with _working("Rodando os testes revisados no worktree descartável"):
        motivos, verificacao = implementation.verificar_apos_revisao(session.data_dir, session.repo, patch_id)
    if motivos:
        if verificacao.get("testes"):
            _mostrar_saida(verificacao["testes"], "Testes após revisão")
        elif verificacao.get("testes_base"):  # the new tests on the base commit (they must fail there)
            _mostrar_saida(verificacao["testes_base"], "Testes novos na base")
        raise ValueError("Patch REJEITADO após os testes revisados: " + "; ".join(motivos)
                         + ". Próximo: /implementar de novo, ajustando o pedido ou --testes=CAMINHO.")
    if testes_revisados := verificacao.get("testes"):
        nota = _situacao(testes_revisados)
        emit(Note(f"Testes após revisão: {nota.text}", nota.kind))
    aplicado = implementation.aplicar(session.data_dir, session.repo, patch_id, verificacao=verificacao)
    emit(Note(f"Patch {patch_id} APLICADO na árvore de trabalho. Nada foi commitado; revise com git diff.", "ok"))
    emit(*_desfazer_blocos(*_arquivos_aplicados(session.repo, aplicado or registro)))


def _arquivos_aplicados(repo, registro: dict) -> tuple[list[str], list[str]]:
    """(changed, new) among the record's validated files: a file absent from HEAD was created by the patch."""
    arquivos = list(registro.get("arquivos") or [])
    existentes = set(implementation._existentes_em_head(repository_root(repo), arquivos))
    return [c for c in arquivos if c in existentes], [c for c in arquivos if c not in existentes]


def _citado(caminho: str) -> str:
    """A path as typed in a shell: in double quotes when it has a space or a shell character."""
    return f'"{caminho}"' if any(c.isspace() or c in "'\"$`&|;<>()*?[]{}#~!" for c in caminho) else caminho


def _desfazer_blocos(alterados: list[str], novos: list[str]) -> list:
    """What changed and how to review or undo it, as text only: nothing here is run."""
    blocks = [Field("Alterados", _safe(", ".join(alterados)))] if alterados else []
    if novos:
        blocks.append(Field("Novos", _safe(", ".join(novos))))
    desfazer = [f"git restore {' '.join(map(_citado, alterados))}"] if alterados else []
    if novos:
        desfazer.append(f"apague {' '.join(map(_citado, novos))}")
    blocks += [Line("Revisar: git diff", "muted"), Line(_safe("Desfazer: " + " ; ".join(desfazer)), "muted")]
    return blocks


def _cartao(r: dict) -> list:
    """Rich /patches: ``curto  ESTADO  data hora  arquivos``, then the full ID (and the reason) in muted."""
    blocks = [Spans((("accent", f"{implementation.id_curto(r['id'])}  "), (_ESTADOS.get(r["estado"], ""),
                     f"{_safe(r['estado']):<10}  "), ("muted", f"{_safe(r['criado_em'][:16]).replace('T', ' ')}  "),
                     ("", _safe(", ".join(r["arquivos"])))), hang=4),
              Line(f"  {_safe(r['id'])}", "muted")]
    if r["motivo"]:
        blocks.append(Spans((("muted", f"  {_safe(_corte(r['motivo'], _MOTIVO))}"),), hang=2))
    return blocks


def _listar(session) -> None:
    registros = patches(session.data_dir)
    if not registros:
        emit(Note("Nenhum patch registrado no histórico local. Peça um com /implementar TEXTO.", "info"))
    if _rich():
        if registros:
            emit(Title("Patches", note=str(len(registros)), lead=False),
                 *(block for numero, r in enumerate(registros) for block in ([Line("")] if numero else []) + _cartao(r)))
        return
    emit(*(Spans((("accent", f"{implementation.id_curto(r['id'])}  "), ("muted", f"{r['id']}  "),
                  (_ESTADOS.get(r["estado"], ""), f"{r['estado']:<10} "), ("muted", f"{r['criado_em'][:19]}  "),
                  ("", _safe(", ".join(r["arquivos"]))),
                  ("muted", f" · {_safe(_corte(r['motivo'], _MOTIVO))}" if r["motivo"] else "")), hang=2)
           for r in registros))


_ESTADOS = {"VALIDADO": "info", "APLICADO": "ok", "REJEITADO": "error", "DESCARTADO": "muted"}


def handle_patch(session, command: str, arg: str | None, *, authorized: bool = False) -> None:
    if command == "/implementar":
        _implementar(session, arg or "", authorized)
    elif command == "/aplicar":
        _aplicar(session, arg)
    elif command == "/descartar":
        registro = implementation.descartar(session.data_dir, implementation.resolver_id(session.data_dir, arg))
        emit(Note(f"Patch {registro['id']} DESCARTADO.", "ok"))
    else:
        _listar(session)
