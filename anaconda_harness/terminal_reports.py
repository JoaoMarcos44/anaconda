"""Render analysis plans, verification reports, coverage and privacy views."""
from __future__ import annotations

import re
import textwrap
from dataclasses import replace
from pathlib import Path

from . import privacy, report_ui, theme
from .display import safe_text as _safe
from .inspection import audit_markdown
from .ledger import classes_by_finding
from .reporting import classes_section
from .review import AUDIT_PROVIDERS, DESTINATIONS
from .snapshot import SECRET_NAME_SKIP
from .static_rules import RULES
from .theme import Field, Item, Line, Meter, Note, Spans, Title, emit

from .terminal_views import _HUNT, _amount, _cli, _count, _fields, _heading, _none, _path_label, _rich, _yes

# Omission reasons recorded by the snapshot and the analysis (keys stay in the JSON; people read these).
_SKIP_REASONS = {
    "privacy": "possível segredo", SECRET_NAME_SKIP: "possível segredo", "privacy_path": "caminho com possível segredo",
    "syntax_error": "erro de sintaxe", "review_budget": "limite de tamanho", "prompt_budget": "limite de tamanho do envio",
    "file_size": "arquivo grande demais", "total_size": "limite total de leitura", "file_limit": "limite de arquivos",
    "policy": "bloqueado pela política", "encoding": "codificação de texto não suportada",
    "path_encoding": "nome de arquivo ilegível", "path_length": "caminho longo demais", "invalid_path": "caminho inválido",
    "scope_absent": "pasta ou arquivo ausente do commit",
    "extension": "tipo de arquivo não analisado", "hidden": "arquivo oculto", "binary": "arquivo binário",
    "symlink": "link simbólico", "submodule": "submódulo Git", "other": "tipo especial do Git",
}
_SKIP_WHY = {"privacy": "por conter possível segredo", SECRET_NAME_SKIP: "por ter nome de arquivo de segredo",
             "syntax_error": "por erro de sintaxe",
             "review_budget": "pelo limite de tamanho (use /analisar BYTES para ampliar)"}
_ROUTINE_SKIPS = ("extension", "hidden", "binary", "symlink", "submodule", "other")  # expected, not a warning
_LISTED = 5


def _skip_label(reason) -> str:
    return _SKIP_REASONS.get(reason, "outro motivo")


def _listed(paths) -> str:
    shown = ", ".join(_path_label(path) for path in paths[:_LISTED])
    return shown + (f" e mais {len(paths) - _LISTED}" if len(paths) > _LISTED else "")


def _nothing_analyzed(result: dict) -> Note | None:
    """Why ``Arquivos Python 0`` is not a failure: what left the analysis with nothing to read."""
    if result["coverage"]["scanned"]:
        return None
    skipped = {reason: number for reason, number in result["coverage"].get("skipped", {}).items()
               if reason not in _ROUTINE_SKIPS}
    if sum(skipped.values()) == 1 and next(iter(skipped)) in _SKIP_WHY:
        why = _SKIP_WHY[next(iter(skipped))]
        return Note(f"Nenhum arquivo Python analisado: o único foi ignorado {why}.", "warn")
    if skipped:
        return Note("Nenhum arquivo Python analisado; veja os arquivos ignorados abaixo.", "warn")
    return Note("Nenhum arquivo Python neste escopo.", "info")


def _skipped_notes(result: dict, paths_by_reason: dict, one_shot: bool = False) -> list:
    """Routine omissions in one muted line; a warning per reason that limits the analysis, naming files."""
    skipped = result["coverage"].get("skipped", {})
    notes, routine = [], [reason for reason in _ROUTINE_SKIPS if skipped.get(reason)]
    if routine:
        number = sum(skipped[reason] for reason in routine)
        noun = "arquivo fora da análise" if number == 1 else "arquivos fora da análise"
        notes.append(Line(f"{_safe(number)} {noun} ({', '.join(_SKIP_REASONS[reason] for reason in routine)}).",
                          "muted"))
    for reason, number in skipped.items():
        if reason in _ROUTINE_SKIPS:
            continue
        noun = "arquivo ignorado" if number == 1 else "arquivos ignorados"
        why = _SKIP_WHY.get(reason, f"({_skip_label(reason)})" if reason in _SKIP_REASONS else "por outro motivo")
        paths = paths_by_reason.get(reason) or []
        notes.append(Note(f"{_safe(number)} {noun} {_cli(why, one_shot)}" + (f": {_listed(paths)}" if paths else "")
                          + ".", "warn"))
    if result.get("selection_status") == "partial" and not notes:
        notes.append(Note("Seleção parcial. Consulte as omissões na cobertura do relatório.", "warn"))
    return notes


# Rich block "Fora da análise": what each reason means for a person (singular, plural).
_OUT_REASONS = {
    "extension": ("de tipo não analisado", "de tipo não analisado"), "hidden": ("oculto", "ocultos"),
    "binary": ("binário", "binários"), "symlink": ("link simbólico", "links simbólicos"),
    "submodule": ("submódulo Git", "submódulos Git"), "other": ("de tipo especial do Git", "de tipo especial do Git"),
    "review_budget": ("pelo limite de leitura — use /analisar BYTES para ampliar",) * 2,
    "file_size": ("grande demais", "grandes demais"), "privacy": ("com possível segredo",) * 2,
    SECRET_NAME_SKIP: ("com nome de arquivo de segredo",) * 2, "syntax_error": ("com erro de sintaxe",) * 2,
}


def _skipped_block(result: dict, paths_by_reason: dict, one_shot: bool = False) -> list:
    """Rich: one block ``Fora da análise  ! 74 arquivos`` with a ``•`` line per reason (no repeated counts)."""
    skipped = {reason: number for reason, number in result["coverage"].get("skipped", {}).items() if number}
    if not skipped:
        if result.get("selection_status") == "partial":
            return [Note("Seleção parcial. Consulte as omissões na cobertura do relatório.", "warn")]
        return []
    total = sum(skipped.values())
    limiting = any(reason not in _ROUTINE_SKIPS for reason in skipped)
    blocks = [Field("Fora da análise", _count(total, "arquivo", "arquivos"), tone="warn" if limiting else "muted")]
    for reason, number in skipped.items():
        one, many = _OUT_REASONS.get(reason, (f"por {_skip_label(reason)}",) * 2)
        paths = paths_by_reason.get(reason) or []
        blocks.append(Item(_cli(f"{_safe(number)} {one if number == 1 else many}", one_shot)
                           + (f": {_listed(paths)}" if paths else "")))
    return blocks


def _rules_note(result: dict, one_shot: bool = False) -> Line:
    """What the local rules look for, and where security flaws are searched instead."""
    number = len(result.get("rule_ids") or RULES)
    rules = "A regra local procura" if number == 1 else f"As {number} regras locais procuram"
    return Line(_cli(f"{rules} erros comuns de Python (ex.: exceção silenciada). Falhas de segurança, como SQL "
                     "injection, aparecem em /lentes auto (sem enviar) ou /auditar.", one_shot), "muted")


def _closing(result: dict, one_shot: bool) -> list:
    """What was searched and, in the console, how to look at other languages (needs /escopo, a session command)."""
    return [_rules_note(result, one_shot)] + ([] if one_shot else [Line(_OTHER_LANGUAGES, "muted")])


def code_fragments(lines, indent: int = 0) -> list:
    """Rich only: ``(text, style)`` lines of code, diff or test output, broken by cell below ``indent``.

    Each continuation keeps the line style and starts with a muted marker in the sign column.
    """
    m = theme.mode()
    inner = replace(m, width=max(theme.MIN_WIDTH, m.width - indent))
    out, at_start = [], True
    for style, text in theme.render([Line(text, style, hard=True) for text, style in lines], inner):
        if at_start and indent and text != "\n":
            out.append(("", " " * indent))
        out.append((style, text))
        at_start = text.endswith("\n")
    return out


def _numbered_fragments(rows, mark: int | None = None) -> list:
    """Rich only: source lines with a muted number gutter; continuations get the ``┆`` marker.

    The ``mark`` line gets ``▸`` in the gutter, in accent.
    """
    m = theme.mode()
    bar, cont = ("│" if m.unicode else "|"), theme.glyph("cont", m)
    out = []
    for number, content in rows:
        for index, part in enumerate(theme.wrap(_safe(content), max(1, m.width - 8), hard=True)):
            gutter = f"{number:>5} {bar}" if index == 0 else f"{'':>5} {cont}"
            style = "class:muted"
            if index == 0 and number == mark:
                gutter, style = theme.glyph("marker", m) + f"{number:>4} {bar}", "class:accent"
            out += [(style, gutter + " "), ("", part)] if part else [(style, gutter)]
            out.append(("", "\n"))
    return out


def _limits(result: dict) -> list:
    blocks = []
    if result.get("exhausted_budgets"):
        blocks.append(Note("Limite de tamanho acumulado insuficiente: " + ", ".join(result["exhausted_budgets"]), "warn"))
    if result.get("capacity_blockers"):
        blocks.append(Note("Limite de registros do caso: " + ", ".join(_safe(item) for item in result["capacity_blockers"]),
                           "warn"))
    return blocks


def _omissions(skipped: dict) -> Field:
    if skipped:
        return Field("Omissões", ", ".join(f"{_skip_label(reason)}: {_safe(count)}" for reason, count in skipped.items()),
                     tone="warn")
    return Field("Omissões", "nenhuma registrada", tone="muted")


def _show_plan(result: dict) -> None:
    header = [Field(label, _path_label(result[key]) if key in {"repository", "scope"} else _safe(result[key]))
              for key, label in (("repository", "Repositório"), ("commit", "Commit"),
                                 ("scope", "Escopo"), ("model", "Modelo"))]
    header.append(Field("Serviço do modelo", _MODEL_SERVICES.get(result["provider"], _safe(result["provider"]))))
    formal = []
    if result.get("serving_model_metadata") == "unavailable":
        formal.append(Note("Com o Codex, só a conversa e a análise local estão disponíveis.", "warn"))
    focus = [Field("Foco", _safe(result["skill"]))] if result.get("skill") else []
    program = _program(result["access_program_requested"] == "daybreak_blue")
    eligible = Field("Arquivos elegíveis", f"{result['eligible_count']} · Arquivos lidos: {result['read_count']}")
    rich = _rich()
    if rich:
        eligible = [Field("Arquivos elegíveis", result["eligible_count"]), Field("Arquivos lidos", result["read_count"])]
    selected = result["selected"]
    files = [Item(_path_label(path)) for path in selected]
    planning = result["planning"]
    reserve, budget = planning["prompt_reserve_bytes"], planning["budget_tokens"]
    reserve_field = Field("Reserva do prompt", f"{reserve} de {budget} bytes UTF-8")
    meter = [Meter(reserve, budget)] if isinstance(reserve, int) and isinstance(budget, int) else []
    partial = []
    if result.get("selection_status") == "partial":
        partial.append(Note("Seleção parcial. Consulte as omissões antes de avaliar a hipótese.", "warn"))
    context = result.get("context_selection")
    context_omissions = context["omissions"] if context else ()
    omitted = [Item(f"{_path_label(omission.get('path') or omission.get('source'))} · {_safe(omission['reason'])}")
               for omission in context_omissions]
    omissions = _omissions(result["skipped"])
    if rich:  # one aligned block of fields, then the file lists, then every warning on its own line
        bullet = theme.glyph("bullet", theme.mode())
        omitted = [Title("Omitidos do contexto", note=str(len(context_omissions)), level=2)] if context_omissions else []
        omitted += [Spans((("", "  "), ("muted", bullet + " "),
                           ("", _path_label(omission.get("path") or omission.get("source"))),
                           ("muted", f" · {_safe(omission['reason'])}")), hang=4) for omission in context_omissions]
        blocks = [Title("Plano offline"), *header, *focus, program, *eligible, omissions, reserve_field, *meter,
                  Title("Arquivos selecionados", note=str(len(selected)), level=2), *files, *omitted,
                  *formal, *partial, *_limits(result)]
    else:
        blocks = [Title("Plano offline"), *header, *formal, *focus, program, eligible,
                  Field("Arquivos selecionados", len(selected)), *files, reserve_field, *partial, *omitted,
                  *_limits(result), omissions]
    emit(*blocks)


_MODEL_SERVICES = {AUDIT_PROVIDERS[name]: DESTINATIONS[name] for name in AUDIT_PROVIDERS}


def _program(blue: bool) -> Field:
    return Field("Programa solicitado", "Daybreak Blue" if blue else "padrão")


def _show_program(blue: bool) -> None:
    emit(_program(blue))


_MARKDOWN_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+.!|~=>:\-])")


def _screen_markdown(text: str) -> str:
    """The exported Markdown, readable on screen: no ``\\`` escapes, no ``&lt;`` entities.

    The export keeps the escapes. Control characters were already written as ``\\uXXXX`` text,
    and one pass of each replacement cannot rebuild them.
    """
    text = _MARKDOWN_ESCAPE.sub(r"\1", text)
    return _safe(text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"), keep_newlines=True)


_OMISSION = re.compile(r"- ([A-Za-z0-9_]+): (\d+)")
_SCREEN_LINES = {  # exported wording -> what a beginner reads on screen
    "- Integridade local do relatório: verified": "- Integridade local do relatório: verificada",
    "- Nenhum arquivo registrado.": "- Nenhum arquivo analisado; veja as omissões.",
}


def _screen_report(text: str) -> str:
    """The report on screen: readable Markdown, omission reasons and statuses in Portuguese."""
    lines, omissions = [], False
    for line in _screen_markdown(text).split("\n"):
        if line == "Omissões registradas:":
            omissions = True
        elif omissions and (match := _OMISSION.fullmatch(line)):
            line = f"- {_skip_label(match.group(1))}: {match.group(2)}"
        elif not line.startswith("- "):
            omissions = False
        line = _SCREEN_LINES.get(line, line)
        if line.startswith("- Arquivos lidos no lote: "):  # read, then some were left out (see the omissions)
            line = line.replace("Arquivos lidos no lote", "Arquivos lidos (antes das omissões)", 1)
        lines.append(line)
    return "\n".join(lines)


def _short_audit(audit_id) -> str:
    """``audit_1a2b3c4d…`` on screens; the full ID stays in exports and in /historico's JSON."""
    text = _safe(audit_id)
    return text[:14] + theme.glyph("ellipsis", theme.mode()) if len(text) > 14 else text


def _method(row: dict) -> str:
    if row.get("provider") == "local":
        number = len(row.get("rule_ids") or RULES)
        return f"local ({_count(number, 'regra', 'regras')})"
    return f"{_MODEL_SERVICES.get(row.get('provider'), _safe(row.get('provider')))} · {_safe(row.get('model'))}"


def _fit_tail(text: str, room: int) -> str:
    """``…/fim/do/caminho`` in at most ``room`` cells (a path keeps its end, the part people recognise)."""
    if theme.cells(text) <= room:
        return text
    ellipsis = theme.glyph("ellipsis", theme.mode())
    tail = ""
    for char in reversed(text):
        if theme.cells(ellipsis + char + tail) > room:
            break
        tail = char + tail
    return ellipsis + tail


def _summary_rows(rows, fit: tuple[str, ...] = ()) -> list:
    """Rich: aligned ``label  value`` lines whose values carry their own tones; ``fit`` labels never wrap."""
    width = max(theme.cells(label) for label, _ in rows)
    room = max(theme.MIN_WIDTH, theme.mode().width - width - 4)
    return [Spans((("", "  "), ("label", label + " " * (width - theme.cells(label) + 2)),
                   *(((style, _fit_tail(text, room)) for style, text in parts) if label in fit else parts)),
                  hang=width + 4)
            for label, parts in rows]


def _report_blocks(result: dict, one_shot: bool = False) -> list:
    """Rich /relatorio: a summary on top, then compact findings (the full Markdown is for /exportar)."""
    findings = result.get("findings") or []
    coverage = result.get("coverage") if isinstance(result.get("coverage"), dict) else {}
    rows = [("Achados", report_ui.count_spans(findings))]
    if isinstance(coverage.get("scanned"), list):
        rows.append(("Arquivos", (("", _count(len(coverage["scanned"]), "arquivo analisado", "arquivos analisados")),)))
    rows += [("Repositório", (("", _path_label(result.get("repository"))),)),
             ("Commit", (("", _safe(str(result.get("commit"))[:12])),)),
             ("Escopo", (("", _path_label(result.get("scope"))),)), ("Método", (("", _method(result)),))]
    blocks = [Title("Relatório", note=_short_audit(result["audit_id"])), *_summary_rows(rows, fit=("Repositório",))]
    if not findings:
        return blocks + [Line(""), Note("Nenhuma observação registrada. A ausência de observações não comprova "
                                        "segurança.", "info")]
    where = _cli(f"/exportar {_safe(result['audit_id'])} para o relatório completo", one_shot)
    return blocks + [Title("Achados", level=2), *report_ui.detailed_list(findings, where=where)]


def _show_report(result: dict, data_dir: Path, one_shot: bool = False) -> None:
    if _rich():
        emit(*_report_blocks(result, one_shot))
        labels = classes_by_finding(data_dir, [f["finding_id"] for f in result.get("findings", [])])
        if labels:
            print(_screen_markdown("\n".join(classes_section(result, labels))))
        return
    emit(Title(f"Relatório da análise {_safe(result['audit_id'])}"))
    print(_screen_report(audit_markdown(data_dir, result)))
    labels = classes_by_finding(data_dir, [f["finding_id"] for f in result.get("findings", [])])
    if labels:
        print(_screen_markdown("\n".join(classes_section(result, labels))))


def _show_index(result: dict) -> None:
    mode = theme.mode()
    label = "Elegíveis" if mode.rich and mode.width < 45 else "Arquivos elegíveis"
    blocks = [Title("Índice local"), Field("Commit", _safe(result["commit"][:12])),
              Field("Escopo", _path_label(result["scope"])),
              Field(label, _safe(result["eligible_count"]))]
    blocks += [Item(f"{_path_label(item['path'])} ({_safe(item['bytes'])} bytes)")
               for item in result["files"][:60]]
    if len(result["files"]) > 60:
        blocks.append(Note("Exibindo os primeiros 60. Use Tab em /ler para consultar os demais caminhos.", "info"))
    blocks.append(_omissions(result["skipped"]))
    emit(*blocks)


# Privacy flag rules (keys stay in the JSON; people read these).
_PRIVACY_REASONS = {
    privacy.SENSITIVE_PATH_RULE: "caminho com possível segredo", privacy.PRIVATE_KEY_HEADER_RULE: "cabeçalho de chave privada",
    privacy.RECOGNIZED_TOKEN_RULE: "token de acesso reconhecido", privacy.SENSITIVE_ASSIGNMENT_RULE: "atribuição com possível segredo",
    privacy.CREDENTIAL_URL_RULE: "endereço com usuário e senha", privacy.INVALID_CONFIGURATION_RULE: "configuração ilegível (não conferida)",
}


def _privacy_reason(rule) -> str:
    return _PRIVACY_REASONS.get(rule, _safe(rule))


def _show_privacy(result: dict) -> None:
    rich = _rich()
    blocks = [Title("Privacidade local"), Field("Commit", _safe(result["commit"])),
              Field("Escopo", _path_label(result["scope"])), _heading("Arquivos selecionados")]
    blocks += [Item(_path_label(path)) for path in result["selected"]]
    if rich and not result["selected"]:
        blocks.append(_none())
    blocks.append(_heading("Sinais encontrados"))
    if not rich and not result["flags"]:
        blocks.append(Line("  nenhum"))
    for flag in result["flags"]:
        location = _safe(flag["path"])
        if flag["line"] is not None:
            location += ":" + _safe(flag["line"])
        blocks.append(Item(f"{location} — {_privacy_reason(flag['rule'])}"))
    if rich and not result["flags"]:
        blocks.append(_none())
    allowed = result["allowed_to_send"]
    if result["flags"] and not allowed:  # the detection is unchanged; only its reading is
        blocks.append(Note("Envio bloqueado: possível segredo. Próximo: /escopo outra pasta ou remova o segredo e faça "
                           "commit.", "error"))
    else:
        blocks.append(Note(f"Permitido enviar: {_yes(allowed)} (política, privacidade e limites)",
                           "ok" if allowed else "error"))
    if result.get("selection_status") == "partial":
        blocks.append(Note("Seleção parcial. O plano mostra as dependências e os arquivos omitidos.", "warn"))
    blocks += _limits(result)
    if result.get("serving_model_metadata") == "unavailable":
        blocks.append(Note("Com o Codex, só a conversa e a análise local estão disponíveis: ele não informa o "
                           "modelo efetivo exigido por /auditar.", "warn"))
    emit(*blocks)


def _show_policy(result: dict) -> None:
    policy = result["policy"]
    blocks = [Title("Política local"), Field("Repositório", _path_label(result["repository"])),
              Field("Configurada", _yes(policy["configured"]), tone="ok" if policy["configured"] else "muted"),
              Field("Envio permitido pela política", _yes(policy["allow_send"]),
                    tone="ok" if policy["allow_send"] else "error")]
    for key, label in (("allow", "Permitir"), ("deny", "Negar")):
        blocks.append(_heading(label))
        blocks += [Item(_path_label(pattern)) for pattern in policy[key]]
        if not policy[key] and _rich():
            blocks.append(_none())
    emit(*blocks)


_CONTEXT_BEFORE = 3  # /ler CAMINHO:LINHA shows these lines above the target (rich)
_TAB = 4  # /ler, answers and diffs show a tab as spaces up to this stop
_OTHER_LANGUAGES = ("Para investigar Java ou outras linguagens, use /indexar, selecione o arquivo com /escopo "
                    "e faça a pergunta com /perguntar.")


def _analysis_blocks(result: dict, paths_by_reason: dict | None = None, one_shot: bool = False) -> list:
    """Rich /analisar: the summary as fields, the size meter, warnings, the findings, then what was searched."""
    planning = result["planning"]
    spent, budget = planning["spent_bytes"], planning["budget_bytes"]
    blocks = [Title("Análise local"), Field("Achados", len(result["findings"])),
              Field("Arquivos Python", len(result["coverage"]["scanned"])),
              Field("ID da análise", _safe(result["audit_id"])),
              Field("Tamanho analisado", f"{_amount(spent)} de {_amount(budget)}")]
    empty = _nothing_analyzed(result)
    if empty is not None:  # a 0% bar would look like a failure
        blocks.append(empty)
    elif isinstance(spent, int) and isinstance(budget, int):
        blocks.append(Meter(spent, budget))
    metrics = result["cyclomatic_complexity"]
    if metrics["functions"]:
        peak = metrics["functions"][0]
        blocks.append(Field("Complexidade", f"{_count(metrics['total'], 'função', 'funções')} · máxima "
                                            f"{peak['complexity']} em {_path_label(peak['path'])}:{peak['line']} "
                                            f"({_safe(peak['name'])})"))
    blocks += _skipped_block(result, paths_by_reason or {}, one_shot)
    if result.get("omitted_findings"):
        blocks.append(Note(f"Achados omitidos pelo limite do relatório: {result['omitted_findings']}.", "warn"))
    if result["findings"]:
        blocks.append(Title("Achados", note=report_ui.counts(result["findings"]), level=2))
        where = f"anaconda achados {_safe(result['audit_id'])}" if one_shot else "/achados mostra todos"
        blocks += report_ui.finding_list(result["findings"], where=where)
        blocks += [Line(""), *_closing(result, one_shot)]
        return blocks
    number = len(result.get("rule_ids") or RULES)
    blocks += [Line(""), Line(_cli(f"0 achados {'da regra local' if number == 1 else f'das {number} regras locais'} — "
                                   "/lentes auto busca falhas de segurança", one_shot), "muted")]
    return blocks + ([] if one_shot else [Line(_OTHER_LANGUAGES, "muted")])


def _by_path(hits) -> list:
    """Show whole names and their callees before fragments, retaining natural order in each group."""
    return sorted(hits, key=lambda hit: (not hit.get("exact_match"), not hit.get("called_by_match"),
                                         report_ui.natural(hit["path"]),
                                         hit["start_line"] if isinstance(hit.get("start_line"), int) else 0))


def _search_location(hit: dict) -> str:
    location = f"{_path_label(hit['path'])}:{hit['start_line']}"
    if hit.get("snippet_truncated"):
        location += f"  (trecho, col. {hit['snippet_start_column']})"
    return location


def _search_hint(one_shot: bool) -> Line:
    action = "anaconda ler CAMINHO:LINHA com as mesmas opções" if one_shot else "/ler CAMINHO:LINHA"
    return Line(f"Para ler a linha completa, use {action}.", "muted")


def _search_scope_hint(coverage: dict, one_shot: bool) -> Note | None:
    skipped = coverage.get("skipped", {})
    if not (skipped.get("file_limit") or skipped.get("total_size")):
        return None
    action = "Repita a busca com --scope CAMINHO" if one_shot else "Use /escopo CAMINHO e repita /buscar"
    return Note(f"Busca parcial. {action} para focar uma pasta ou arquivo.", "warn")


def _unresolved_label(found: dict) -> str:
    if found.get("direction") == "callers":
        return "Unresolved calls in the batch"
    return "Unresolved calls" if found.get("direction") else "Chamadas sem resolução"


def _search_fragments(found: dict, query: str = "", one_shot: bool = False) -> list:
    """Rich /buscar: a summary on top, ``caminho:linha`` in accent, the code below, then relations."""
    m = theme.mode()
    coverage, arrow = found["coverage"], theme.glyph("prompt", m)
    partial = (coverage["returned_results"] < coverage["candidate_results"]
               or coverage["searchable_files"] < coverage["eligible_files"])
    dot = theme.glyph("dot", m)
    summary = (f"  {coverage['returned_results']} de "
               f"{_count(coverage['candidate_results'], 'resultado', 'resultados')} {dot} "
               f"{coverage['searchable_files']} de {_count(coverage['eligible_files'], 'arquivo', 'arquivos')}"
               + (" (limite)" if partial else ""))
    fragments = theme.render([Line(""), Spans((("accent", theme.glyph("marker", m) + " "),
                                               ("title", f'Busca "{_safe(query)}"'),
                                               ("warn" if partial else "muted", summary)), hang=2)], m)
    shown = 0
    for hit in _by_path(found["results"]):
        snippet = textwrap.dedent(str(hit["snippet"]).expandtabs(4)).strip("\n")
        fragments += theme.render([Line(""), Spans((("accent", _search_location(hit)),))], m)
        fragments += code_fragments([(line, "") for line in snippet.split("\n")], indent=4)
        relations = [Spans((("muted", "    chamada "),
                            ("", f"{_path_label(relation['source_path'])}:{relation['source_line']}"),
                            ("muted", f" {arrow} "),
                            ("", f"{_path_label(relation['target_path'])}:{relation['target_line']}")), hang=6)
                     for relation in hit["relations"][:2]]
        shown += len(relations)
        fragments += theme.render(relations, m)
    if any(hit.get("snippet_truncated") for hit in found["results"]):
        fragments += theme.render([_search_hint(one_shot)], m)
    if hint := _search_scope_hint(coverage, one_shot):
        fragments += theme.render([hint], m)
    elif not found["results"]:
        fragments += theme.render([_none(), Line("  " + _cli(_HUNT, one_shot), "muted")], m)
    if "matched_functions" in coverage:
        fragments += theme.render([Field("Matching functions", coverage["matched_functions"])], m)
    fragments += theme.render([Line(""), Field("Commit", _safe(found["commit"][:12])),
                               Field("Relações confirmadas", coverage["relations"]),
                               Field("Chamadas exibidas", f"{shown} de {coverage['relations']}"),
                               Field(_unresolved_label(found), coverage["unresolved_calls"])], m)
    return fragments


def _show_architecture(graph: dict) -> None:
    """Rich /arquitetura: one title, a subtitle per section and the empty states in muted."""
    arrow = "→" if theme.mode().unicode else "->"
    blocks = [Title("Arquitetura", note=f"{_path_label(graph['scope'])} · {_safe(graph['commit'][:12])}"),
              Title("Diretórios", level=2)]
    blocks += [Item(f"{_path_label(item['path'])}  ({item['direct_files']} arquivos diretos)")
               for item in graph["directories"]] or [_none()]
    blocks.append(Title("Dependências Python", level=2))
    blocks += [Item(f"{_safe(edge['source'])} {arrow} {_safe(edge['target'])}") for edge in graph["edges"]] or [_none(True)]
    blocks.append(Title("Componentes em ordem de dependência", level=2))
    emit(*blocks)
    _fields(graph["topology"]["dependency_order"], "  ")
    emit(Title("Dependências circulares", level=2), *([] if graph["topology"]["cycles"] else [_none(True)]))
    _fields(graph["topology"]["cycles"], "  ")
