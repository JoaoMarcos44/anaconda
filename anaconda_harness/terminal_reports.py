"""Render analysis plans, verification reports, coverage and privacy views."""
from __future__ import annotations

import re
import textwrap
from dataclasses import replace
from pathlib import Path

from . import privacy, report_ui, theme
from .display import safe_text as _safe
from .i18n import tr, tr_field, word
from .inspection import audit_markdown
from .ledger import classes_by_finding
from .reporting import classes_section, source_mode, symbol_label
from .review import AUDIT_PROVIDERS, DESTINATIONS
from .snapshot import SECRET_NAME_SKIP
from .static_rules import RULES
from .theme import Field, Item, Line, Meter, Note, Spans, Title, emit

from .terminal_views import _amount, _blocked_excerpt, _cli, _count, _fields, _heading, _next_excerpt, _none, _path_label, _rich, _scope_field, _yes

# Omission reasons recorded by the snapshot and the analysis (keys stay in the JSON; people read these).
_SKIP_REASONS = {
    "privacy": "possível segredo", SECRET_NAME_SKIP: "possível segredo", "privacy_path": "caminho com possível segredo",
    "syntax_error": "erro de sintaxe", "review_budget": "limite de tamanho", "prompt_budget": "limite de tamanho do envio",
    "file_size": "arquivo grande demais", "time_limit": "limite de tempo", "total_size": "limite total de leitura", "file_limit": "limite de arquivos",
    "policy": "bloqueado pela política", "encoding": "codificação de texto não suportada",
    "path_encoding": "nome de arquivo ilegível", "path_length": "caminho longo demais", "invalid_path": "caminho inválido",
    "scope_absent": "pasta ou arquivo ausente do commit",
    "extension": "tipo de arquivo não analisado", "hidden": "arquivo oculto", "binary": "arquivo binário",
    "symlink": "link simbólico", "submodule": "submódulo Git", "other": "tipo especial do Git",
}
_ROUTINE_SKIPS = {
    "extension": ("unsupported file type", "unsupported file types"),
    "hidden": ("hidden file", "hidden files"),
    "binary": ("binary file", "binary files"),
    "symlink": ("symbolic link", "symbolic links"),
    "submodule": ("Git submodule", "Git submodules"),
    "other": ("special Git entry", "special Git entries"),
}
_SKIP_WHY = {
    "privacy": "possible sensitive data", SECRET_NAME_SKIP: "a sensitive file name",
    "privacy_path": "a potentially sensitive path", "syntax_error": "a syntax error",
    "review_budget": "the size limit (use /analyze BYTES to raise it)", "prompt_budget": "the prompt limit",
    "file_size": "the per-file size limit", "total_size": "the total read limit", "file_limit": "the file count limit",
    "policy": "the repository policy", "encoding": "an unsupported text encoding",
    "path_encoding": "an unreadable file name", "path_length": "the path length limit", "invalid_path": "an invalid path",
    "scope_absent": "a file or directory missing from the commit",
}
_LISTED = 5
_BRIEF_FILES = 6


def _skip_label(reason) -> str:
    return tr(_SKIP_REASONS.get(reason, "outro motivo"))


def _listed(paths) -> str:
    shown = ", ".join(_path_label(path) for path in paths[:_LISTED])
    return shown + (tr(f" and {len(paths) - _LISTED} more") if len(paths) > _LISTED else "")


def _nothing_analyzed(result: dict, one_shot: bool = False) -> Note | None:
    """Explain why no files were read without implying that an empty scan was conclusive."""
    if result["coverage"]["scanned"]:
        return None
    if result.get("method") == "static_source":
        return Note("No source files analyzed. Check the selection, limits and exclusions.", "warn")
    skipped = {reason: number for reason, number in result["coverage"].get("skipped", {}).items()
               if number and reason not in _ROUTINE_SKIPS}
    if sum(skipped.values()) == 1 and next(iter(skipped)) in _SKIP_WHY:
        why = tr(_cli(_SKIP_WHY[next(iter(skipped))], one_shot))
        return Note(f"No Python files analyzed. The only file was skipped due to {why}.", "warn")
    if skipped:
        return Note("No Python files analyzed. Check the exclusions below.", "warn")
    return Note("No Python files in this scope.", "info")


def _omission(reason, one_shot: bool) -> str:
    why = _SKIP_WHY.get(reason)
    return f"skipped due to {tr(_cli(why, one_shot))}" if why else "skipped for another reason"


def _skipped_notes(result: dict, paths_by_reason: dict, one_shot: bool = False) -> list:
    """Routine omissions in one muted line, with a warning per reason that limits the analysis."""
    skipped = result["coverage"].get("skipped", {})
    notes, routine = [], [reason for reason in _ROUTINE_SKIPS if skipped.get(reason)]
    if routine:
        number = sum(skipped[reason] for reason in routine)
        files = _count(number, "file", "files")
        reasons = ", ".join(tr(_ROUTINE_SKIPS[key][skipped[key] != 1]) for key in routine)
        notes.append(Line(f"{files} excluded ({reasons}).", "muted"))
    for reason, number in skipped.items():
        if not number or reason in _ROUTINE_SKIPS:
            continue
        paths = paths_by_reason.get(reason) or []
        notes.append(Note(f"{_count(number, 'file', 'files')} {_omission(reason, one_shot)}"
                          + (f": {_listed(paths)}" if paths else "") + ".", "warn"))
    if result.get("selection_status") == "partial" and not notes:
        notes.append(Note("Partial selection. See the report for coverage details.", "warn"))
    return notes


def _batch_hint(result: dict, one_shot: bool = False) -> list:
    """How to reach the files that one capture leaves out."""
    coverage = result["coverage"]
    if coverage.get("source_batch"):
        return []
    skipped, hints = coverage.get("skipped", {}), []
    if any(skipped.get(reason) for reason in ("total_size", "file_limit")):
        hints.append(Line("Use anaconda analyze --batch=1 to go through all the files, one batch at a time." if one_shot
                          else "Use /analyze --batch=1 to go through all the files, one batch at a time.", "muted"))
    if skipped.get("file_size") and result.get("scope"):
        hints.append(Line(_cli("Use /analyze PATH to inspect one file of up to 768 KiB locally.", one_shot), "muted"))
    return hints


def _skipped_block(result: dict, paths_by_reason: dict, one_shot: bool = False) -> list:
    """Group excluded files by reason and highlight limits on the analysis."""
    skipped = {reason: number for reason, number in result["coverage"].get("skipped", {}).items() if number}
    if not skipped:
        if result.get("selection_status") == "partial":
            return [Note("Partial selection. See the report for coverage details.", "warn")]
        return []
    total = sum(skipped.values())
    limiting = any(reason not in _ROUTINE_SKIPS for reason in skipped)
    blocks = [Field("Excluded", _count(total, "file", "files"), tone="warn" if limiting else "muted")]
    for reason, number in skipped.items():
        label = _ROUTINE_SKIPS[reason][number != 1] if reason in _ROUTINE_SKIPS else _omission(reason, one_shot)
        paths = paths_by_reason.get(reason) or []
        blocks.append(Item(f"{_safe(number)} {label}" + (f": {_listed(paths)}" if paths else "")))
    return blocks


def _rules_note(result: dict, one_shot: bool = False) -> Line:
    number = len(result.get("rule_ids") or RULES)
    rules = "The local rule checks" if number == 1 else f"The {number} local rules check"
    return Line(_cli(f"{rules} for common Python mistakes, such as ignored exceptions. "
                     "Use /lenses auto for a local review or /audit to request a model review.", one_shot), "muted")


def _closing(result: dict, one_shot: bool) -> list:
    if result.get("method") == "static_source":
        return [Line("No source code was executed. Python rules apply only to .py files. "
                     "Static inspection cannot establish whether a program is safe.", "muted")]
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


def _numbered_fragments(rows, mark: int | None = None, last: int | None = None) -> list:
    """Rich only: source lines with a muted number gutter; continuations get the ``┆`` marker.

    The ``mark`` line, or each one from it to ``last``, gets ``▸`` in the gutter, in accent.
    """
    m = theme.mode()
    bar, cont = ("│" if m.unicode else "|"), theme.glyph("cont", m)
    out = []
    for number, content in rows:
        for index, part in enumerate(theme.wrap(_safe(content), max(1, m.width - 8), hard=True)):
            gutter = f"{number:>5} {bar}" if index == 0 else f"{'':>5} {cont}"
            style = "class:muted"
            if index == 0 and mark is not None and mark <= number <= (last or mark):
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


def _excerpt_notes(result, one_shot=False):
    if result.get("excerpt_blocked"):
        return _blocked_excerpt(result, one_shot)
    if part := result.get("source_excerpt"):
        first, last, total = (part[key] for key in ("first_line", "last_line", "total_lines"))
        notes = [Note(f"Partial review of lines {first}–{last} of {total}.", "warn")]
        if last < total:
            notes.append(Line(_next_excerpt(result, last + 1, one_shot), "muted"))
        return notes
    if result.get("skipped", {}).get("file_size"):
        return [Line(_cli("Use /scope FILE and /plan to preview an excerpt of a file up to 768 KiB.", one_shot), "muted")]
    if result.get("skipped", {}).get("prompt_budget") and not result.get("selected"):
        return [Note("No complete source fits. Check the prompt budget or select a shorter line.", "warn")]
    return []


def _show_plan(result: dict, one_shot: bool = False) -> None:
    header = [Field(label, _path_label(result[key]) if key in {"repository", "scope"} else _safe(result[key]),
                    data=key in {"repository", "model"} or key == "scope" and result[key] != ".")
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
    files = [Item(_path_label(path), data=True) for path in selected]
    if result.get("review_order") == "sensitive_code_first":
        files.append(Line("Ordem: arquivos novos ou alterados, depois código com operações sensíveis. Testes e arquivos quase vazios ficam por último.", "muted"))
    planning = result["planning"]
    reserve, budget = planning["prompt_reserve_bytes"], planning["budget_tokens"]
    reserve_field = Field("Reserva do prompt", f"{reserve} de {budget} bytes UTF-8")
    meter = [Meter(reserve, budget)] if isinstance(reserve, int) and isinstance(budget, int) else []
    partial = _excerpt_notes(result, one_shot)
    if result.get("selection_status") == "partial" and not partial:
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
    """Readable Markdown with localized omission reasons and statuses."""
    lines, omissions = [], False
    for line in _screen_markdown(text).split("\n"):
        if line in {"Omissões registradas:", "Recorded omissions:"}:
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
        if row.get("method") == "static_source" or row.get("model") == "anaconda-source/1":
            return "local source analysis"
        number = len(row.get("rule_ids") or RULES)
        return f"local ({_count(number, 'rule', 'rules')})"
    return f"{tr(_MODEL_SERVICES.get(row.get('provider'), _safe(row.get('provider'))))} · {_safe(row.get('model'))}"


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
    fit = tuple(map(tr, fit))
    rows = [(tr(label), parts) for label, parts in rows]
    width = max(theme.cells(label) for label, _ in rows)
    room = max(theme.MIN_WIDTH, theme.mode().width - width - 4)
    return [Spans((("", "  "), ("label", label + " " * (width - theme.cells(label) + 2)),
                   *(((style, _fit_tail(text, room)) for style, text in parts) if label in fit else parts)),
                  hang=width + 4)
            for label, parts in rows]


def _language_summary(counts: dict) -> str:
    ordered = sorted(counts.items(), key=lambda item: -item[1])  # the main language of the project first
    return ", ".join(f"{_safe(language)} ({_safe(count)})" for language, count in ordered)


def _batch_lines(coverage: dict) -> list:
    batch = coverage.get("source_batch")
    if not batch:
        return []
    number, count = batch["number"], batch["count"]
    message = (f"Batch {number} of {count} · {batch['files']} of {batch['eligible_files']} eligible "
               "sources before reading.")
    if number < count:
        message += f" Continue with --batch={number + 1} on the same commit with the same filters."
    return [Line(message, "muted")]


def _forensic_blocks(result: dict, *, brief: bool = False, one_shot: bool = False) -> list:
    """The committed files with their structure. A `brief` screen names the first ones and points to the report."""
    evidence = result.get("forensics")
    if not evidence or not evidence["files"]:
        return []
    blocks = [Title("Committed sources", level=2), Field("Languages", _language_summary(evidence["languages"]))]
    if structure := evidence.get("structure"):
        blocks.append(Field("Structure", f"{structure['parsed_files']} parsed · {structure['text_files']} text only"))
    files = evidence["files"][:_BRIEF_FILES] if brief else evidence["files"]
    for item in files:
        path = _path_label(item["path"])
        size = tr(_count(item["lines"], "line", "lines"))
        blocks.append(Item(f"{path} · {_safe(item['language'])} · {size}" if brief else
                           f"{path} · {_safe(item['language'])} · {source_mode(item)} · {size} · SHA-256 {_safe(item['sha256'][:12])}…"))
        if item["spans"]:
            samples = [f"{_safe(symbol_label(span))} {span['line']}–{span['end_line']}"
                       for span in item["spans"][:4]]
            others = len(item["spans"]) - len(samples) + item["omitted_spans"]
            blocks.append(Line("    " + ", ".join(samples) + (tr(f" and {others} more") if others else ""), "muted"))
        if imports := item.get("imports"):
            samples = [f"{_safe(ref['module'])} ({ref['line']})" for ref in imports[:3]]
            others = len(imports) - len(samples) + item.get("omitted_imports", 0)
            blocks.append(Line("    Imports · " + ", ".join(samples) + (tr(f" and {others} more") if others else ""), "muted"))
    if rest := len(evidence["files"]) - len(files):
        more = _count(rest, "more file", "more files")
        blocks.append(Line(f"… and {more}. Use anaconda report {_safe(result['audit_id'])} to see all of them." if one_shot
                           else f"… and {more}. Use /report to see all of them.", "muted"))
    return blocks


def _report_blocks(result: dict, one_shot: bool = False) -> list:
    """Rich /relatorio: a summary on top, then compact findings (the full Markdown is for /exportar)."""
    findings = result.get("findings") or []
    coverage = result.get("coverage")
    if not isinstance(coverage, dict):
        coverage = {}
    rows = [("Achados", report_ui.count_spans(findings))]
    if isinstance(coverage.get("scanned"), list):
        rows.append(("Arquivos", (("", tr(_count(len(coverage["scanned"]), "arquivo analisado", "arquivos analisados"))),)))
    sent, eligible = coverage.get("submitted"), result.get("eligible_count")
    partial = bool(sent) and isinstance(sent, list) and type(eligible) is int and len(sent) < eligible
    if partial:
        rows.append(("Arquivos", (("", tr(f"{len(sent)} enviados de {eligible} do escopo")),)))
    rows += [("Repositório", (("", _path_label(result.get("repository"))),)),
             ("Commit", (("", _safe(str(result.get("commit"))[:12])),)),
             ("Escopo", (("", tr_field("Escopo", ".")[1] if result.get("scope") == "." else _path_label(result.get("scope"))),)),
             ("Método", (("", tr(_method(result))),))]
    blocks = [Title("Relatório", note=_short_audit(result["audit_id"])), *_summary_rows(rows, fit=("Repositório",))]
    blocks += _excerpt_notes(result, one_shot)
    blocks += _batch_lines(coverage)
    if partial:
        blocks.append(Line("A revisão leu só uma parte do escopo. Repita a auditoria para ler o próximo lote: o que já foi enviado fica para o fim.", "muted"))
    blocks += _forensic_blocks(result)
    reviewed = result.get("provider") not in {None, "local"}  # the local rules have the same summary and limitations for every project
    if reviewed and isinstance(result.get("summary"), str) and result["summary"].strip():
        blocks += [Title("Resumo", level=2), Spans((("", "  "), ("", _safe(result["summary"].strip()))), hang=2, data=True)]
    if not findings:
        return blocks + [Line(""), Note("Nenhuma observação registrada. A ausência de observações não comprova "
                                        "segurança.", "info")]
    where = _cli(f"/exportar {_safe(result['audit_id'])} para o relatório completo", one_shot)
    blocks += [Title("Achados", level=2), *report_ui.detailed_list(findings, where=where)]
    if reviewed and (limits := [str(text) for text in result.get("limitations") or () if str(text).strip()]):
        blocks += [Title("Limitações", level=2), *(Item(_safe(text)) for text in limits)]
    return blocks


def _show_report(result: dict, data_dir: Path, one_shot: bool = False) -> None:
    if _rich():
        emit(*_report_blocks(result, one_shot))
        labels = classes_by_finding(data_dir, [f["finding_id"] for f in result.get("findings", [])])
        if labels:
            emit(Title("Classes de falha", level=2),
                 *(Spans((("", "  "), ("accent", report_ui.short_id(finding_id)), ("", "  " + ", ".join(f"{_safe(item['class_id'])} ({word(item['origin'])})" for item in classes))), hang=12, data=True)
                   for finding_id, classes in labels.items()))
        return
    emit(Title(f"Relatório da análise {_safe(result['audit_id'])}"))
    print(_screen_report(audit_markdown(data_dir, result, screen=True)))
    labels = classes_by_finding(data_dir, [f["finding_id"] for f in result.get("findings", [])])
    if labels:
        print(_screen_markdown("\n".join(classes_section(result, labels, screen=True))))


def _folders(paths: list[str]) -> list[tuple[str, int]]:
    """Up to 20 folders that hold the files, the largest ones split first; [] when a folder list would say nothing."""
    def children(folder, inside):
        groups: dict[str, list[str]] = {}
        for path in inside:
            name, separator, _ = path[len(folder):].partition("/")
            groups.setdefault(folder + name + "/" if separator else folder, []).append(path)
        return groups

    shown, closed = children("", paths), set()
    while len(shown) < 12:
        largest = max((folder for folder in shown if folder and folder not in closed), key=lambda folder: len(shown[folder]), default=None)
        if largest is None or len(shown[largest]) < 20:
            break
        groups = children(largest, shown[largest])
        if len(shown) - 1 + len(groups) > 20 or set(groups) == {largest}:
            closed.add(largest)
            continue
        if largest in groups:
            closed.add(largest)  # the files that are in the folder itself
        del shown[largest]
        shown.update(groups)
    return sorted(((folder, len(inside)) for folder, inside in shown.items()), key=lambda item: (-item[1], item[0])) if len(shown) > 1 else []


def _show_index(result: dict) -> None:
    mode = theme.mode()
    label = "Eligible" if mode.rich and mode.width < 45 else "Eligible files"
    blocks = [Title("Local index"), Field("Commit", _safe(result["commit"][:12])),
              _scope_field(result["scope"]),
              Field(label, _safe(result["eligible_count"]))]
    if result.get("languages"):
        blocks.append(Field("Languages by filename", _language_summary(result["languages"])))
    blocks += _batch_lines(result)
    many = len(result["files"]) > 60
    if many and mode.rich and (folders := _folders([item["path"] for item in result["files"]])):
        prefix = "" if result["scope"] == "." else result["scope"] + "/"
        blocks += [Spans((("accent", "  " + _path_label(folder or prefix or "./")), ("muted", f"  {_count(count, 'file', 'files')}")), hang=4)
                   for folder, count in folders[:20]]
        blocks.append(Note("Use /scope FOLDER to focus on one of them. Tab in /read completes any file.", "info"))
        many = False
    else:
        blocks += [Item(f"{_path_label(item['path'])} ({_safe(item['bytes'])} bytes)") for item in result["files"][:60]]
    if many:
        blocks.append(Note("Showing the first 60. Use Tab in /read for the remaining paths.", "info"))
    skipped = result["skipped"]
    if skipped:
        labels = {reason: _ROUTINE_SKIPS[reason][count != 1] if reason in _ROUTINE_SKIPS else _omission(reason, False)
                  for reason, count in skipped.items()}
        details = ", ".join(f"{tr(labels[reason])}: {_safe(count)}" for reason, count in skipped.items())
        blocks.append(Field("Excluded", details, tone="warn"))
    else:
        blocks.append(Field("Excluded", "no files", tone="muted"))
    emit(*blocks)


# Privacy flag rules (keys stay in the JSON; people read these).
_PRIVACY_REASONS = {
    privacy.PRIVATE_SPAN_RULE: "trecho marcado como privado",
    privacy.SENSITIVE_PATH_RULE: "caminho com possível segredo", privacy.PRIVATE_KEY_HEADER_RULE: "cabeçalho de chave privada",
    privacy.RECOGNIZED_TOKEN_RULE: "token de acesso reconhecido", privacy.SENSITIVE_ASSIGNMENT_RULE: "atribuição com possível segredo",
    privacy.CREDENTIAL_URL_RULE: "endereço com usuário e senha", privacy.INVALID_CONFIGURATION_RULE: "configuração ilegível (não conferida)",
}


def _privacy_reason(rule) -> str:
    return tr(_PRIVACY_REASONS[rule]) if rule in _PRIVACY_REASONS else _safe(rule)


def _show_privacy(result: dict, one_shot: bool = False) -> None:
    rich = _rich()
    blocks = [Title("Privacidade local"), Field("Commit", _safe(result["commit"])),
              Field("Escopo", _path_label(result["scope"]), data=result["scope"] != "."), _heading("Arquivos selecionados")]
    blocks += [Item(_path_label(path), data=True) for path in result["selected"]]
    if rich and not result["selected"]:
        blocks.append(_none())
    blocks.append(_heading("Sinais encontrados"))
    if not rich and not result["flags"]:
        blocks.append(_none())
    for flag in result["flags"]:
        location = _safe(flag["path"])
        if flag["line"] is not None:
            location += ":" + _safe(flag["line"])
        blocks.append(Item(f"{location} — {_privacy_reason(flag['rule'])}", data=True))
    if rich and not result["flags"]:
        blocks.append(_none())
    allowed = result["allowed_to_send"]
    if result["flags"] and not allowed:  # the detection is unchanged; only its reading is
        blocks.append(Note("Envio bloqueado: possível segredo. Próximo: /escopo outra pasta ou remova o segredo e faça "
                           "commit.", "error"))
    else:
        blocks.append(Note(f"Permitido enviar: {_yes(allowed)} (política, privacidade e limites)",
                           "ok" if allowed else "error"))
    if notes := _excerpt_notes(result, one_shot):
        blocks.extend(notes)
    elif result.get("selection_status") == "partial":
        blocks.append(Note("Seleção parcial. O plano mostra as dependências e os arquivos omitidos.", "warn"))
    blocks += _limits(result)
    if result.get("serving_model_metadata") == "unavailable":
        blocks.append(Note("Com o Codex, só a conversa e a análise local estão disponíveis: ele não informa o "
                           "modelo efetivo exigido por /auditar.", "warn"))
    emit(*blocks)


def _show_policy(result: dict) -> None:
    policy = result["policy"]
    blocks = [Title("Política local"), Field("Repositório", _path_label(result["repository"]), data=True),
              Field("Configurada", _yes(policy["configured"]), tone="ok" if policy["configured"] else "muted"),
              Field("Envio permitido", _yes(policy["allow_send"]),
                    tone="ok" if policy["allow_send"] else "error")]
    for key, label in (("allow", "Permitir"), ("deny", "Negar")):
        blocks.append(_heading(label))
        blocks += [Item("whole repository" if pattern == "." and _rich() else _path_label(pattern), data=pattern != ".")
                   for pattern in policy[key]]
        if not policy[key] and _rich():
            blocks.append(_none())
    emit(*blocks)


_CONTEXT_BEFORE = 3  # /ler CAMINHO:LINHA shows these lines above the target (rich)
_TAB = 4  # /ler, answers and diffs show a tab as spaces up to this stop
_OTHER_LANGUAGES = "For other languages, try /index and /forensics --language=Java in the selected scope."


def _analysis_blocks(result: dict, paths_by_reason: dict | None = None, one_shot: bool = False) -> list:
    """Rich /analisar: the summary as fields, the size meter, warnings, the findings, then what was searched."""
    planning = result["planning"]
    spent, budget = planning["spent_bytes"], planning["budget_bytes"]
    mixed = result.get("method") == "static_source"
    blocks = [Title("Local analysis"), *([Field("Findings", len(result["findings"]))] if result["coverage"]["scanned"] else []),
              Field("Files examined" if mixed else "Python files", len(result["coverage"]["scanned"])),
              Field("Analysis ID", _safe(result["audit_id"])),
              Field("Analyzed size", f"{_amount(spent)} of {_amount(budget)}")]
    blocks += _batch_lines(result["coverage"])
    empty = _nothing_analyzed(result, one_shot)
    if empty is not None:  # a 0% bar would look like a failure
        blocks.append(empty)
    elif isinstance(spent, int) and isinstance(budget, int):
        blocks.append(Meter(spent, budget))
    if mixed:
        blocks += _forensic_blocks(result, brief=True, one_shot=one_shot)
    metrics = result["cyclomatic_complexity"]
    if metrics["functions"]:
        peak = metrics["functions"][0]
        blocks.append(Field("Complexity", f"{_count(metrics['total'], 'function', 'functions')} · maximum "
                                            f"{peak['complexity']} at {_path_label(peak['path'])}:{peak['line']} "
                                            f"({_safe(peak['name'])})"))
    blocks += _skipped_block(result, paths_by_reason or {}, one_shot) + _batch_hint(result, one_shot)
    if empty is not None:
        return blocks
    if result.get("omitted_findings"):
        blocks.append(Note(f"Findings omitted due to the report limit: {result['omitted_findings']}.", "warn"))
    if result["findings"]:
        blocks.append(Title("Achados", note=report_ui.counts(result["findings"]), level=2))
        where = f"anaconda achados {_safe(result['audit_id'])}" if one_shot else "/achados mostra todos"
        blocks += report_ui.finding_list(result["findings"], where=where)
        if not one_shot:
            blocks += [Line(""), Line(report_ui.NEXT, "muted")]
        blocks += [Line(""), *_closing(result, one_shot)]
        return blocks
    if mixed:
        return blocks + _closing(result, one_shot)
    number = len(result.get("rule_ids") or RULES)
    rules = _count(number, "local rule", "local rules")
    blocks += [Line(""), Line(_cli(f"0 findings from {rules}. Use /lenses auto for a local review.", one_shot), "muted")]
    return blocks + ([] if one_shot else [Line(_OTHER_LANGUAGES, "muted")])


def _by_path(hits) -> list:
    """Show whole names and their callees before fragments, retaining natural order in each group."""
    return sorted(hits, key=lambda hit: (not hit.get("declares"), not hit.get("exact_match"), not hit.get("called_by_match"),
                                         report_ui.natural(hit["path"]),
                                         hit["start_line"] if isinstance(hit.get("start_line"), int) else 0))


def _search_location(hit: dict) -> str:
    location = f"{_path_label(hit['path'])}:{hit['start_line']}"
    if hit.get("snippet_truncated"):
        location += tr(f"  (excerpt, col. {hit['snippet_start_column']})")
    return location


def _snippet(hit: dict) -> str:
    """The line of a result. The record escapes control characters, and a tab is only a blank here. After a quote, `\\u0009` can be the code itself."""
    code = _BEFORE_TEXT.match(text := str(hit["snippet"])).end()
    return text[:code].replace(r"\u0009", "    ") + text[code:]


_BEFORE_TEXT = re.compile(r"""[^"'`\[]*""")


def _more_results(found: dict, one_shot: bool) -> list:
    shown, before = found["coverage"]["returned_results"], found["coverage"].get("results_before", 0)
    if not found["coverage"].get("omitted_results"):
        return []
    if not one_shot:
        total = _count(found["coverage"]["candidate_results"], "result", "results")
        if before + shown >= found["coverage"]["candidate_results"]:
            return [Note(f"Showing {before + 1} to {before + shown} of {total}.", "info")]
        text = f"Showing {before + 1} to {before + shown} of {total}. Use /more to continue or /scope PATH to focus on one directory."
        if more := found.get("more_results"):
            files = ", ".join(f"{_path_label(path)} ({count})" for path, count in more["files"].items())
            others = tr(f" and {_count(more['other_files'], 'other file', 'other files')}") if more["other_files"] else ""
            return [Note(text, "info"), Line(f"The rest is in {files}{others}.", "muted")]
        return [Note(text, "info")]
    if more := found.get("more_results"):
        files = ", ".join(f"{_path_label(path)} ({count})" for path, count in more["files"].items())
        others = tr(f" and {_count(more['other_files'], 'other file', 'other files')}") if more["other_files"] else ""
        return [Note(f"Showing the first {shown}. The rest is in {files}{others}. Use anaconda search with --scope PATH to see one of them.", "info")]
    return [Note(f"Showing the first {shown}. Use --scope PATH to focus on one directory.", "info")]


def _search_hint(one_shot: bool) -> Line:
    action = "anaconda read PATH:LINE with the same options" if one_shot else "/read PATH:LINE"
    return Line(f"To read the full line, use {action}.", "muted")


def _search_scope_hint(coverage: dict, one_shot: bool) -> Note | None:
    skipped = coverage.get("skipped", {})
    reasons = []
    if skipped.get("file_limit") or skipped.get("total_size"):
        reasons.append("read limit reached")
    if count := coverage.get("python_ast_limit"):
        reasons.append(f"Python analysis limit reached in {_count(count, 'file', 'files')}")
    if coverage.get("relations_limit_reached"):
        reasons.append("function relation limit reached")
    narrow = bool(reasons)
    if count := skipped.get("file_size"):
        reasons.append(f"per-file size limit exceeded in {_count(count, 'file', 'files')}")
    if (count := coverage.get("withheld_files")) and ("unrelated_calls" in coverage or not coverage.keys() & {"matched_functions", "matched_imports"}):
        reasons.append(f"privacy checks withheld {_count(count, 'file', 'files')}")
    if count := coverage.get("python_syntax_errors"):
        reasons.append(f"syntax error in {_count(count, 'Python file', 'Python files')}")
    if count := coverage.get("definition_files_unavailable"):
        reasons.append(f"source structure unavailable in {_count(count, 'file', 'files')}")
    if count := coverage.get("methods_without_owner"):
        reasons.append(f"unknown owner for {_count(count, 'matching method', 'matching methods')}")
    if count := coverage.get("import_files_unavailable"):
        reasons.append(f"unverified imports in {_count(count, 'file', 'files')}")
    if not reasons:
        return None
    action = "Repeat the search with --scope PATH" if one_shot else "Use /scope PATH and repeat /search"
    detail = ", ".join(map(tr, reasons))
    hint = f" {action} to focus on one directory or file." if narrow else ""
    return Note(f"Partial search · {detail}.{hint}", "warn")


def _search_function_hint(found: dict, query: str, one_shot: bool) -> Line | None:
    """Help distinguish homonyms without echoing a path outside the visible results."""
    coverage = found["coverage"]
    if found.get("direction") == "imports":
        if not coverage["matched_imports"]:
            return Line("No matching import was identified in this batch.", "muted")
        return None
    count = coverage.get("matched_declarations", coverage.get("matched_functions"))
    if count is None:
        if coverage.get("relation_files") is None or not coverage["seeded_functions"]:
            return None
        files = _count(coverage["relation_files"], "Python file", "Python files")
        return Line(f"Calls were checked in {files}. Use anaconda search callers:NAME for the whole project." if one_shot
                    else f"Calls were checked in {files}. Use /search callers:NAME for the whole project.", "muted")
    if not count:
        if methods := coverage.get("qualified_methods"):
            listed, first = ", ".join(map(_safe, methods[:_LISTED])), _safe(methods[0])
            return Line(f"There are methods with this name: {listed}. Use anaconda search defs:{first} to see one." if one_shot
                        else f"There are methods with this name: {listed}. Use /search defs:{first} to see one.", "muted")
        if found.get("direction") == "defs":
            return Line("No matching declaration was identified in this batch.", "muted")
        if found.get("direction") == "calls" and not coverage["searchable_python"]:
            return Line("calls: follows Python functions. In other languages, use callers:NAME for the uses of a function.", "muted")
        return Line("No matching module function was identified in this batch.", "muted")
    selector = query.partition(":")[2].strip()
    if count > 1 and not selector.endswith("*") and "@" not in selector:
        name = _safe(selector.removesuffix("()"))
        if found.get("direction") == "defs":
            return Line("Append @PATH to the name to filter by file.", "muted")
        return Line(f"Use anaconda search defs:{name} to list the files. Append @PATH.py to the name to choose a definition." if one_shot
                    else f"Use /search defs:{name} to list the files. Append @PATH.py to the name to choose a definition.", "muted")
    return None


def _unresolved_label(found: dict) -> str:
    if found.get("direction") == "callers":
        return "Unresolved calls in the batch"
    return "Unresolved calls"


def _search_fragments(found: dict, query: str = "", one_shot: bool = False) -> list:
    """Rich /buscar: a summary on top, ``caminho:linha`` in accent, the code below, then relations."""
    m = theme.mode()
    coverage, arrow = found["coverage"], theme.glyph("prompt", m)
    partial = (coverage["returned_results"] < coverage["candidate_results"]
               or coverage["searchable_files"] < coverage["eligible_files"])
    dot = theme.glyph("dot", m)
    summary = (f"  {coverage['returned_results']} of "
               f"{_count(coverage['candidate_results'], 'result', 'results')} {dot} "
               f"{coverage['searchable_files']} of {_count(coverage['eligible_files'], 'file', 'files')}"
               + (" (limited)" if partial else ""))
    title = query
    matches = coverage.get("matched_imports", coverage.get("matched_declarations", coverage.get("matched_functions")))
    if found.get("direction") and "@" in query and not matches:
        title = query.partition("@")[0] + "@…"
    fragments = theme.render([Line(""), Spans((("accent", theme.glyph("marker", m) + " "),
                                               ("title", f'Search "{_safe(title)}"'),
                                               ("warn" if partial else "muted", summary)), hang=2)], m)
    fragments += theme.render(_batch_lines(coverage), m)
    shown = 0
    # Every caller of one function has the same destination: say it once.
    targets = {(relation["target_path"], relation["target_line"]) for hit in found["results"] for relation in hit["relations"]}
    target = next(iter(targets)) if found.get("direction") == "callers" and len(targets) == 1 else None
    for hit in _by_path(found["results"]):
        snippet = textwrap.dedent(_snippet(hit).expandtabs(4)).strip("\n")
        fragments += theme.render([Line(""), Spans((("accent", _search_location(hit)),))], m)
        fragments += code_fragments([(line, "") for line in snippet.split("\n")], indent=4)
        relations = [Spans((("muted", "    call "),
                            ("", f"{_path_label(relation['source_path'])}:{relation['source_line']}"),
                            ("muted", f" {arrow} "),
                            ("", f"{_path_label(relation['target_path'])}:{relation['target_line']}")), hang=6)
                     for relation in hit["relations"][:2]]
        shown += len(relations)
        fragments += theme.render([] if target else relations, m)
    if any(hit.get("snippet_truncated") for hit in found["results"]):
        fragments += theme.render([_search_hint(one_shot)], m)
    fragments += theme.render(_more_results(found, one_shot), m)
    if hint := _search_scope_hint(coverage, one_shot):
        fragments += theme.render([hint], m)
    if not found["results"] and not found.get("direction"):
        fragments += theme.render([Line(_cli("  No matches. Try a different term or run /analyze.", one_shot), "muted")], m)
    if function_hint := _search_function_hint(found, query, one_shot):
        fragments += theme.render([function_hint], m)
    if found.get("direction") == "imports":
        return fragments + theme.render([Line(""), Field("Commit", _safe(found["commit"][:12])),
                                         Field("Imports", coverage["matched_imports"])], m)
    if found.get("direction") == "defs":
        return fragments + theme.render([Line(""), Field("Commit", _safe(found["commit"][:12])),
                                         Field("Definitions", coverage.get("matched_declarations", coverage["matched_functions"]))], m)
    if not (coverage["relations"] or coverage["unresolved_calls"] or coverage.get("matched_functions")):
        return fragments + theme.render([Line(""), Field("Commit", _safe(found["commit"][:12]))], m)
    if target:
        fragments += theme.render([Field("Defined in", f"{_path_label(target[0])}:{target[1]}", data=True)], m)
    if "matched_functions" in coverage:
        fragments += theme.render([Field("Matching functions", coverage["matched_functions"])], m)
    fragments += theme.render([Line(""), Field("Commit", _safe(found["commit"][:12])),
                               Field("Confirmed relations", coverage["relations"]),
                               Field("Calls shown", f"{shown} of {coverage['relations']}"),
                               Field(_unresolved_label(found), coverage["unresolved_calls"])], m)
    return fragments


def _metric(value: float | None) -> str:
    """Shorten display noise without turning a near-perfect score into 1."""
    if value is None:
        return "indisponível"
    text = f"{value:.6g}"
    return str(value) if text in {"0", "1"} else text


def _show_benchmark(result: dict) -> None:
    groups = result.get("groups", {})
    if not any("thresholds" in group.get("calibration", {}) for group in groups.values()):
        _fields(result)
        return
    _fields({key: value for key, value in result.items() if key != "groups"})
    for group_id, group in groups.items():
        emit(Title(f"Grupo {_safe(group_id)}", level=2))
        _fields({key: _metric(value) if key in {"precision", "recall"} else value
                 for key, value in group.items() if key != "calibration"})
        calibration = group.get("calibration")
        if calibration is None:
            continue
        if "thresholds" not in calibration:
            _fields({"calibration": calibration})
            continue
        emit(Title("Calibração", level=2), Field("Observações", calibration["count"]),
             Field("Brier", _metric(calibration["brier_score"])), Field("ECE", _metric(calibration["ece"])),
             Title("Faixas observadas", level=2))
        for bin_ in calibration["bins"]:
            if bin_["count"]:
                end = "]" if bin_["upper_inclusive"] else ")"
                emit(Item(f"Faixa [{_safe(bin_['lower'])}, {_safe(bin_['upper'])}{end} · "
                          f"{_count(bin_['count'], 'observação', 'observações')} · "
                          f"confiança {_metric(bin_['mean_confidence'])} · fração observada {_metric(bin_['observed_fraction'])}"))
        emit(Title("Limiares", level=2))
        for row in calibration["thresholds"]:
            scores = " · ".join(f"{label} {_metric(row[key])}"
                                for key, label in (("precision", "precisão"), ("recall", "recall"), ("f1", "F1")))
            counts = " · ".join(f"{label} {_safe(row[key])}"
                                for key, label in (("tp", "VP"), ("fp", "FP"), ("fn", "FN"), ("tn", "VN")))
            emit(Item(f"Limiar {_safe(row['threshold'])} · {scores} · {counts}"))
    emit(Line("Veja o JSON completo com anaconda --benchmark ARQUIVO --format json.", "muted"))


def _show_minimum(result: dict) -> None:
    reduced = result["reduced"]
    minima = result["minimum_observed_count"]
    emit(Title("Minimização"), Field("Assinatura da falha", _safe(result["failure_id"])),
         Field("Tamanho da reprodução", f"{len(reduced)} de {_count(len(result['original']), 'condição', 'condições')}"),
         Field("Reproduções mínimas observadas", f"{minima} (empate)" if minima > 1 else "1"),
         Field("Remoções verificadas", _yes(result["one_minimal"])), Title("Condições da reprodução", level=2))
    if reduced:
        emit(*(Item(_safe(name)) for name in reduced))
    else:
        emit(Line("Nenhuma condição."))
    emit(Title("Próximos testes", note=_count(result["unresolved_neighbors"], "pendente", "pendentes"), level=2))
    statuses = {"absent": "ausente", "unresolved": "inconclusivo"}
    for row in result["unresolved_neighbor_details"]:
        emit(Item(f"Remover {_safe(row['remove'])} · resultado {statuses[row['status']]}"))
    if not result["unresolved_neighbors"]:
        emit(Line("Nenhum teste pendente."))
    if omitted := result["unresolved_neighbor_details_omitted"]:
        emit(Field("Testes omitidos", omitted))
