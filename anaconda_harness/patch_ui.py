"""Handle patch requests, two-step confirmation, dismissal and listing in the console."""
from __future__ import annotations

import os
import re
import shlex
import sys

from . import console_ui, implementation, motion, theme
from .display import Cancelled, readable, safe_text as _safe
from .ledger import patches
from .privacy import display_path
from .review import DESTINATIONS, validate_settings
from .snapshot import repository_root
from .theme import Field, Item, Line, Note, Spans, Title, emit


def _rich() -> bool:
    return theme.mode().rich


def _interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


_TEST_OPTION = re.compile(r"\s*--(?:testes|tests)=(\S*)\s?")


def _split_tests(arg: str) -> tuple[tuple[str, ...], str]:
    """Consume only the leading options and their separator. Keep code examples verbatim."""
    tests = []
    position = 0
    while option := _TEST_OPTION.match(arg, position):
        targets = option[1].split(",")
        if not all(targets):
            raise ValueError("Alvo de teste inválido. Use --testes=CAMINHO[,CAMINHO].")
        tests.extend(targets)
        position = option.end()
    request = arg[position:]
    if not request.strip():
        raise ValueError("Use /implementar [--testes=CAMINHO[,CAMINHO]] TEXTO.")
    return tuple(tests), request


def _rich_summary(session, preparation) -> None:
    blocks = [Title("Pedido de patch"), Field("Destino", DESTINATIONS[session.provider]),
              Field("Modelo", _safe(session.model))]
    if session.provider == "codex":
        blocks.append(Note("O Codex não informa o modelo efetivo: a identidade do patch ficará inconclusiva.", "warn"))
    tests = ", ".join(preparation.tests) or "somente os testes novos do patch"
    blocks += [Field("Repositório", _safe(display_path(str(preparation.root)))),
               Field("Diretório autorizado", _safe(display_path(str(preparation.location)))),
               Field("Commit base", preparation.commit),
               Field("Prompt", f"{preparation.bytes} bytes UTF-8"),
               Field("Custo estimado", f"≈ {preparation.estimated_tokens} tokens de entrada"),
               Field("Testes", f"{_safe(tests)} · worktree descartável"),
               Title("Arquivos-alvo", note=str(len(preparation.targets)), level=2)]
    blocks += [Item(_safe(path)) for path in preparation.targets]
    mapped = [path for path in preparation.mapping if path not in preparation.targets]
    if mapped:
        blocks += [Title("Mapa a enviar (somente nomes)", note=str(len(mapped)), level=2)]
        blocks += [Item(_safe(path)) for path in mapped]
    emit(*blocks)


def _summary(session, preparation) -> None:
    if _rich():
        _rich_summary(session, preparation)
        return
    blocks = [Line(""), Field("Destino", f"{DESTINATIONS[session.provider]} · {_safe(session.model)}")]
    if session.provider == "codex":
        blocks.append(Note("O Codex não informa o modelo efetivo: a identidade do patch ficará inconclusiva.", "warn"))
    blocks += [Field("Repositório", _safe(display_path(str(preparation.root)))),
               Field("Diretório autorizado", _safe(display_path(str(preparation.location)))),
               Field("Commit base", preparation.commit),
               Line(f"Arquivos-alvo ({len(preparation.targets)}):")]
    blocks += [Item(_safe(path)) for path in preparation.targets]
    mapped = [path for path in preparation.mapping if path not in preparation.targets]
    if mapped:
        blocks += [Line(f"Mapa a enviar (somente nomes, {len(mapped)}):")]
        blocks += [Item(_safe(path)) for path in mapped]
    tests = ", ".join(preparation.tests) or "somente os testes novos do patch"
    blocks += [Field("Prompt", f"{preparation.bytes} bytes UTF-8 · custo estimado ≈ {preparation.estimated_tokens} "
                               "tokens de entrada"),
               Field("Testes no worktree descartável", _safe(tests))]
    emit(*blocks)


def _diff_style(line: str) -> str:
    if line.startswith(("+++", "---")):
        return "muted"
    if line.startswith("+"):
        return "diff.add"
    if line.startswith("-"):
        return "diff.del"
    if line.startswith("@@"):
        return "diff.hunk"
    return ""


_OUTPUT = 1500  # characters of test output shown
_REASON = 120  # characters of a reason in /patches


def _cutoff(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _diff_summary(lines: list[str]) -> str:
    """``2 arquivos · +12 −3`` (files from the ``+++`` headers)."""
    files = sum(1 for line in lines if line.startswith("+++ "))
    more = sum(1 for line in lines if line.startswith("+") and not line.startswith("+++"))
    less = sum(1 for line in lines if line.startswith("-") and not line.startswith("---"))
    m = theme.mode()
    return (f"{files} {'arquivo' if files == 1 else 'arquivos'} {theme.glyph('dot', m)} "
            f"+{more} {'−' if m.unicode else '-'}{less}")


def _lines(diff: str) -> list[str]:
    """Lines of the diff (LF only), a CRLF's ``\\r`` dropped and tabs as spaces (readable, still escaped later)."""
    return [readable(line.removesuffix("\r")) for line in diff.removesuffix("\n").split("\n")]


def _show_diff(diff: str) -> None:
    lines = _lines(diff)  # only LF splits: safe_text shows any other break as \u000d etc.
    if _rich():  # broken by cell, the line style kept, a continuation marker in the sign column
        from .terminal import code_fragments
        theme.emit_fragments(code_fragments([(line, _diff_style(line)) for line in lines], indent=2))
        return
    emit(*(Spans((("", "  "), (_diff_style(line), _safe(line))), hang=4) for line in lines))


def _situation(tests: dict) -> Note:
    situation = "prazo estourado" if tests["estourou_prazo"] else f"código {tests['codigo']}"
    approved = not tests["estourou_prazo"] and tests["codigo"] == 0
    return Note(f"{situation} em {tests['tempo']:.1f} s", "ok" if approved else "error")


def _patch_title(patch_id: str, state: str) -> list:
    """Rich: ``▸ Patch <curto>  ESTADO`` (the state in its tone) and the full ID as a field."""
    m = theme.mode()
    return [Line(""), Spans((("accent", theme.glyph("marker", m) + " "),
                             ("title", f"Patch {implementation.short_id(patch_id)}"), ("", "  "),
                             (_STATES.get(state, ""), _safe(state))), hang=2),
            Field("ID", _safe(patch_id))]


def _working(label: str):
    """The snake while the provider or the tests run (rich terminal only)."""
    return motion.Waiting(f"{label} · {motion.HINT}")


def _show_output(tests: dict, label: str) -> None:
    """Show the test exit code, elapsed time and escaped output tail."""
    note = _situation(tests)
    output = readable(tests.get("saida") or "")[-_OUTPUT:]
    clipped = len(tests.get("saida") or "") > _OUTPUT
    emit(Note(f"{label}: {note.text}", note.kind))
    if _rich():
        from .terminal import code_fragments
        if clipped:
            emit(Line(f"  (últimos {_OUTPUT} caracteres)", "muted"))
        theme.emit_fragments(code_fragments([(line, "muted") for line in output.splitlines()], indent=2))
    else:  # Line keeps the output's line breaks (safe_text with keep_newlines)
        emit(*([Line(f"(últimos {_OUTPUT} caracteres)", "muted")] if clipped else []), Line(output, "muted"))


def _show_result(result) -> None:
    rich = _rich()
    if rich:
        blocks = _patch_title(result.patch_id, result.state)
    else:
        blocks = [Title(f"Patch {result.patch_id} (ID curto {implementation.short_id(result.patch_id)}) · "
                        f"{result.state}")]
    if result.response is not None:
        blocks.append(Field("Justificativa", _safe(result.response.justificativa)))
        blocks += [Field("Risco", _safe(risk), indent="  ", tone="warn") for risk in result.response.riscos]
    blocks += [Field("Motivo", _safe(reason), indent="  ", tone="error") for reason in result.reasons]
    emit(*blocks)
    if result.diff:
        emit(Title("Diff proposto", note=_diff_summary(_lines(result.diff)), level=2) if rich
             else Line("Diff proposto:", "title"))
        _show_diff(result.diff)
    if result.tests:
        _show_output(result.tests, "Testes")
    if result.state == "VALIDADO":
        short = implementation.short_id(result.patch_id)
        emit(Note("Nada foi aplicado ou executado. Revise o diff acima.", "warn"),
             Line(f"Próximo: /aplicar {short} ou /descartar {short}", "muted"))


def _implement(session, arg: str, authorized: bool) -> None:
    tests, request = _split_tests(arg)
    validate_settings(session.provider, session.model, session.blue, None)
    preparation = implementation.prepare(session.repo, session.scope, session.data_dir, request, tests,
                                      include_config=session.include_config)
    _summary(session, preparation)
    if not authorized and console_ui.ask("Enviar este pedido de patch? Digite sim para enviar (Enter cancela): "
                                         ).strip().casefold() != "sim":
        raise Cancelled("Cancelado. Nada foi enviado.")
    with _working(f"Pedindo o patch ao {DESTINATIONS[session.provider]}"):
        result = implementation.implement(preparation, provider=session.provider, model=session.model,
                                               blue=session.blue, data_dir=session.data_dir)
    _show_result(result)


def _confirm_application(session, patch_id: str) -> None:
    reviewed = getattr(session, "reviewed", None)
    if reviewed is not None:
        if reviewed != patch_id:
            raise ValueError("--yes-i-reviewed deve repetir exatamente o ID completo do patch. Nada foi aplicado.")
        return
    if not _interactive():
        raise ValueError("Aplicar exige confirmação em terminal interativo ou --yes-i-reviewed PATCH_ID. "
                         "Nada foi aplicado.")
    question = ("Revise o diff acima. Executar os testes do candidato com sua autoridade local e, se aprovados, "
                "aplicar o patch (sem commit)? Digite sim para continuar (Enter cancela): ")
    if console_ui.ask(question).strip().casefold() != "sim":
        raise Cancelled("Cancelado. Nada foi aplicado.")
    answer = console_ui.ask("Digite o ID curto do patch para confirmar (Enter cancela): ").strip()
    if not answer:
        raise Cancelled("Cancelado. Nada foi aplicado.")
    if answer != implementation.short_id(patch_id):
        raise ValueError("ID curto não confere. Nada foi aplicado.")


def _apply(session, arg: str) -> None:
    patch_id = implementation.resolve_id(session.data_dir, arg)
    record, diff = implementation.validated_diff(session.data_dir, patch_id)
    head = implementation._head(repository_root(session.repo))
    if _rich():
        emit(*_patch_title(patch_id, record["estado"]), Field("Commit base", _safe(record["commit_base"])),
             Field("HEAD", _safe(head), tone="" if head == record["commit_base"] else "error"))
    else:
        emit(Title(f"Patch {patch_id} · ID curto {implementation.short_id(patch_id)} · base {record['commit_base']}"
                   f" · HEAD {head}"))
    if head != record["commit_base"]:
        raise ValueError("O HEAD mudou desde a validação. Revalide com /implementar antes de aplicar. "
                         "Nada foi aplicado.")
    tests = (record["desfechos"] or {}).get("testes") or {}
    if tests:
        emit(Field("Testes na validação", f"código {tests.get('codigo')} · "
                                          f"{_safe(' '.join(tests.get('comando', [])[3:]))}"))
    else:
        emit(Note("Testes: aguardando revisão do diff; nenhum código candidato foi executado.", "info"))
    if _rich():
        emit(Line("  " + _diff_summary(_lines(diff)), "muted"))
    _show_diff(diff)
    _confirm_application(session, patch_id)
    with _working("Rodando os testes revisados no worktree descartável"):
        reasons, verification = implementation.verify_after_review(session.data_dir, session.repo, patch_id)
    if reasons:
        if verification.get("testes"):
            _show_output(verification["testes"], "Testes após revisão")
        elif verification.get("testes_base"):  # the new tests on the base commit (they must fail there)
            _show_output(verification["testes_base"], "Testes novos na base")
        raise ValueError("Patch REJEITADO após os testes revisados: " + "; ".join(reasons)
                         + ". Próximo: /implementar de novo, ajustando o pedido ou --testes=CAMINHO.")
    if tests_reviewed := verification.get("testes"):
        note = _situation(tests_reviewed)
        emit(Note(f"Testes após revisão: {note.text}", note.kind))
    applied = implementation.apply(session.data_dir, session.repo, patch_id, verification=verification)
    emit(Note(f"Patch {patch_id} APLICADO na árvore de trabalho. Nada foi commitado; revise com git diff.", "ok"))
    emit(*_undo_blocks(*_applied_files(session.repo, applied or record)))


def _applied_files(repo, record: dict) -> tuple[list[str], list[str]]:
    """(changed, new) among the record's validated files: a file absent from HEAD was created by the patch."""
    files = list(record.get("arquivos") or [])
    existing = set(implementation._existing_in_head(repository_root(repo), files))
    return [c for c in files if c in existing], [c for c in files if c not in existing]


def _cited(path: str) -> str:
    """One literal argument for the explicitly labelled POSIX-shell instruction."""
    return shlex.quote(path)


def _undo_blocks(changed: list[str], new: list[str]) -> list:
    """What changed and how to review or undo it, as text only: nothing here is run."""
    blocks = [Field("Alterados", _safe(", ".join(changed)))] if changed else []
    if new:
        blocks.append(Field("Novos", _safe(", ".join(new))))
    blocks.append(Line("Revisar: git diff", "muted"))
    if changed:
        if os.name == "posix":
            blocks.append(Line(_safe(f"Desfazer (sh/Bash): git --literal-pathspecs restore -- "
                                     f"{' '.join(map(_cited, changed))}"), "muted"))
        else:
            blocks.append(Line("Desfazer: restaure com o Git os arquivos listados em Alterados.", "muted"))
    if new:
        blocks.append(Line("Para desfazer os arquivos novos, remova manualmente os caminhos listados em Novos.",
                           "muted"))
    return blocks


def _card(r: dict) -> list:
    """Rich /patches: ``curto  ESTADO  data hora  arquivos``, then the full ID (and the reason) in muted."""
    blocks = [Spans((("accent", f"{implementation.short_id(r['id'])}  "), (_STATES.get(r["estado"], ""),
                     f"{_safe(r['estado']):<10}  "), ("muted", f"{_safe(r['criado_em'][:16]).replace('T', ' ')}  "),
                     ("", _safe(", ".join(r["arquivos"])))), hang=4),
              Line(f"  {_safe(r['id'])}", "muted")]
    if r["motivo"]:
        blocks.append(Spans((("muted", f"  {_safe(_cutoff(r['motivo'], _REASON))}"),), hang=2))
    return blocks


def _list(session) -> None:
    records = patches(session.data_dir)
    if not records:
        emit(Note("Nenhum patch registrado no histórico local. Peça um com /implementar TEXTO.", "info"))
    if _rich():
        if records:
            emit(Title("Patches", note=str(len(records)), lead=False),
                 *(block for number, r in enumerate(records) for block in ([Line("")] if number else []) + _card(r)))
        return
    emit(*(Spans((("accent", f"{implementation.short_id(r['id'])}  "), ("muted", f"{r['id']}  "),
                  (_STATES.get(r["estado"], ""), f"{r['estado']:<10} "), ("muted", f"{r['criado_em'][:19]}  "),
                  ("", _safe(", ".join(r["arquivos"]))),
                  ("muted", f" · {_safe(_cutoff(r['motivo'], _REASON))}" if r["motivo"] else "")), hang=2)
           for r in records))


_STATES = {"VALIDADO": "info", "APLICADO": "ok", "REJEITADO": "error", "DESCARTADO": "muted"}


def handle_patch(session, command: str, arg: str | None, *, authorized: bool = False) -> None:
    if command == "/implementar":
        _implement(session, arg or "", authorized)
    elif command == "/aplicar":
        _apply(session, arg)
    elif command == "/descartar":
        record = implementation.discard(session.data_dir, implementation.resolve_id(session.data_dir, arg))
        emit(Note(f"Patch {record['id']} DESCARTADO.", "ok"))
    else:
        _list(session)
