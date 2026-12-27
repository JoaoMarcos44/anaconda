"""Inspect saved records and render decisions, findings and history."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from pathlib import Path
from typing import TYPE_CHECKING

from . import finding_patches, report_ui, theme
from .commands import AUDIT_PREFIX
from .display import safe_text as _safe
from .i18n import tr, tr_field, word
from .inspection import export_report, history, inspect_report, repository_report, require_finding_directory
from .review import TIMEOUT_SECONDS
from .snapshot import repository_root
from .theme import Field, Line, Note, Spans, Title, emit
from .workflow import finding_detail, next_states, resolve_finding_id, status, transition

from .terminal_reports import _method, _short_audit
from .terminal_views import _EMPTY, _HUNT, _argument, _cli, _count, _fields, _path_label, _rich, _shown_value, _when

if TYPE_CHECKING:
    from .terminal import Session


def inspect_saved(session: Session, command, arg):
    root = repository_root(session.repo)
    if command in {"/estado", "/decidir"}:
        if command == "/decidir":
            parts = _decision_parts(arg)
            if len(parts) != 3:
                raise ValueError("Use /decidir ID_DO_ACHADO ESTADO NOTA.")
            note = _argument(parts[2])
            if not note:
                raise ValueError("Informe uma justificativa para a decisão.")
            finding_id = resolve_finding_id(session.data_dir, parts[0], repository=root)
            require_finding_directory(session.data_dir, root, finding_id, directory=session.repo)
            target = _target_state(session, finding_id, parts[1], root)
            decision = transition(session.data_dir, finding_id, target, note, repository=root)
        else:
            finding_id = resolve_finding_id(session.data_dir, arg, repository=root)
            require_finding_directory(session.data_dir, root, finding_id, directory=session.repo)
            decision = status(session.data_dir, finding_id, repository=root)
        if _rich():
            emit(*_state_blocks(session, decision))
            return
        _fields(decision)
        emit(Field("Próximos estados", ", ".join(next_states(decision["state"]))))
    elif command == "/historico":
        rows = history(session.data_dir, root, directory=session.repo, include_selection=True,
                       include_rule_ids=_rich())
        if not rows:
            emit(Note("No saved analyses for this repository.", "info"),
                 Line(_cli(_EMPTY["/historico"], session.one_shot), "muted"))
            return
        if _rich():
            emit(*_history_blocks(session, rows))
            return
        blocks = []
        for row in rows:
            selection = {"partial": "partial", "selected_scope": "selected scope"}.get(
                row["selection_status"], "not recorded")
            blocks.append(Spans((("accent", f"{_safe(row['audit_id'])}  "), ("muted", f"{_when(row['started_at'])}  "),
                                 ("", f"{_path_label(row['scope'])}  {_safe(row['model'])}  "),
                                 ("warn" if row["selection_status"] == "partial" else "muted",
                                  f"selection: {selection}")), hang=2))
        emit(*blocks)
    elif command == "/exportar":
        # Validate the ID before using it in a filename.
        parts = arg.split(maxsplit=1)
        audit_id = parts[0]
        if not re.fullmatch(r"audit_[0-9a-f]{32}", audit_id):
            raise ValueError("Identificador de auditoria inválido.")
        dest = _argument(parts[1]) if len(parts) == 2 else f"anaconda-{audit_id}.md"
        if not dest:
            raise ValueError("Informe um caminho para o relatório.")
        try:
            result = export_report(session.data_dir, root, audit_id, Path(dest).expanduser(), directory=session.repo)
        except FileExistsError:
            raise ValueError("O arquivo já existe. Use /exportar ID_DA_ANÁLISE OUTRO_ARQUIVO.md.") from None
        emit(Note(f"Relatório exportado: {_path_label(result['path'])}", "ok"))
    else:
        report = inspect_report(session.data_dir, root, arg, command[1:], directory=session.repo)
        empty = command == "/findings" and not report.get("findings")
        if command == "/findings" and _rich():
            emit(*_findings_blocks(report, repository_report(session.data_dir, root, arg, directory=session.repo)))
        elif _rich():
            from . import evidence_views
            if command == "/critico":
                emit(*evidence_views.critic(report, repository_report(session.data_dir, root, arg, directory=session.repo)))
            else:
                emit(*(evidence_views.evidence if command == "/evidencias" else evidence_views.usage)(report))
        else:
            _fields({key: value for key, value in report.items()
                     if key != "kind" and not (empty and key == "findings")})
        if empty:
            emit(Note("Nenhum achado nesta análise.", "info"),
                 *([Line("  " + _cli(_HUNT, session.one_shot), "muted")] if _rich() else []))
        session.audit_id = arg


def _findings_blocks(states_report: dict, report: dict) -> list:
    """Rich /achados: title with counts, the analysis and repository, then one sorted line per finding."""
    findings = report.get("findings") or []
    states = {item["finding_id"]: item["state"] for item in states_report.get("findings") or []}
    blocks = [report_ui.findings_title(findings), Field("Análise", _short_audit(report["audit_id"])),
              Field("Repositório", _path_label(report["repository"]))]
    if findings:
        blocks.append(Line(""))
        blocks += report_ui.finding_list(findings, states=states, limit=None)  # every ID: /estado needs them
        blocks += [Line(""), Line(report_ui.NEXT, "muted")]
    return blocks


def _target_state(session: Session, finding_id: str, typed: str, root) -> str:
    """The canonical state for /decidir (Portuguese names too), refused in Portuguese when not allowed."""
    target = report_ui.typed_state(typed)
    current = status(session.data_dir, finding_id, repository=root)["state"]
    allowed = next_states(current)
    if target in allowed:
        return target
    options = ", ".join(f"{report_ui.state_word(name)} ({name})" for name in allowed)
    what = (f"Estado desconhecido: {_safe(typed)}." if target is None
            else f"De {report_ui.state(current)} não se passa a {report_ui.state(target)}.")
    raise ValueError(f"{what} A partir de {report_ui.state(current)}, use: {options}.")


def _state_blocks(session: Session, decision: dict) -> list:
    """Rich /estado and /decidir: one aligned block, states in Portuguese, the next /decidir to type."""
    finding_id, current = decision["finding_id"], decision["state"]
    short = report_ui.short_id(finding_id)
    blocks: list = [Title(f"Achado {short}")]
    detail = finding_detail(session.data_dir, finding_id) or {}
    label, tone = report_ui.severity(detail.get("severity"))
    if detail.get("rule_id"):
        blocks.append(Field("Regra", f"{_safe(detail['rule_id'])} · {label}"))
    elif detail.get("severity"):
        blocks.append(Field("Severidade", label))
    if detail.get("path"):
        blocks.append(Field("Local", report_ui.where(detail)))
    if detail.get("observation"):
        blocks.append(Field("Observação", report_ui.finding_text(detail, "observation"), data=True))
    blocks += report_ui.reasons(detail)
    blocks.append(Field("Estado", report_ui.state(current)))
    blocks += finding_patches.fields(session.data_dir, finding_id, _when)
    events = decision.get("history") or []
    if not events:
        blocks.append(Field("Histórico", "nenhuma decisão registrada", tone="muted"))
    arrow = "→" if theme.mode().unicode else "->"
    for number, event in enumerate(events):
        blocks.append(Field("Histórico" if number == 0 else "",
                            f"{_when(event['timestamp'])}  {report_ui.state(event['from'])} {arrow} "
                            f"{report_ui.state(event['to'])} · {_safe(event['note'])}"))
    targets = next_states(current)
    if targets:
        words = "|".join(report_ui.state_word(name) for name in targets)
        blocks += [Line(""), Line(f"Próximo: /decidir {short} {words} NOTA", "muted")]
    return blocks


_ATTEMPT_ID = re.compile(r"((?:attempt|chat)_[0-9a-f]{6,})(?:…|\.{3})?")
_ATTEMPTS_SHOWN = 20


def _abandoned(row) -> bool:
    """Whether an attempt should have ended by now: the console was closed or the computer stopped in the middle of it."""
    if row.get("state") != "started":
        return False
    try:
        started = datetime.fromisoformat(str(row["started_at"]))
        return (datetime.now(timezone.utc) - started).total_seconds() > 2 * TIMEOUT_SECONDS
    except (TypeError, ValueError):
        return False


def show_attempts(rows: list, asked: str) -> None:
    """One line per attempt. The full receipt, with its seals, is one ID away."""
    if asked:
        found = [row for row in rows if str(row["attempt_id"]).startswith(asked)]
        if not found:
            raise ValueError(f"ID de tentativa não encontrado: {asked}. Use /tentativas para ver a lista.")
        if len(found) > 1:
            raise ValueError(f"ID de tentativa ambíguo: {asked}. Use /tentativas para ver a lista.")
        _fields(found[0])
        return
    blocks = [Title("Tentativas", note=str(len(rows)))]
    for row in rows[:_ATTEMPTS_SHOWN]:
        execution = row.get("provider_execution") or {}
        usage = execution.get("usage") or {}
        state = "unfinished" if _abandoned(row) else str(row.get("state") or "")
        parts = [("", "  "), ("muted", f"{_when(row['started_at'])}  "), ("accent", f"{_short_attempt(row['attempt_id'])}  "),
                 ("", f"{word('conversa' if row.get('kind') == 'conversation' else 'auditoria')}  "),
                 ("", f"{_safe(row.get('model') or '')}  "),
                 ("ok" if state == "completed" else "warn", _shown_value("state", state))]
        if state != "completed" and isinstance(category := execution.get("category"), str):
            outcome = execution.get("outcome")  # `infrastructure` is anything from the network to an old client
            reason = _shown_value("outcome", outcome) if category == "infrastructure" and outcome not in (None, "provider_error", state) else _shown_value("category", category)
            parts.append(("warn", f" ({reason})"))
        if isinstance(usage.get("input_tokens"), int) and isinstance(usage.get("output_tokens"), int):
            parts.append(("muted", f"  {usage['input_tokens']} + {usage['output_tokens']} tokens"))
        blocks.append(Spans(tuple(parts), hang=4))
    if len(rows) > _ATTEMPTS_SHOWN:
        blocks.append(Line(f"Mostrando as {_ATTEMPTS_SHOWN} mais recentes.", "muted"))
    emit(*blocks, Line("Use /tentativas ID para ver o recibo completo de uma tentativa.", "muted"))


def _short_attempt(attempt_id) -> str:
    match = re.match(r"(?:attempt|chat)_[0-9a-f]{8}", str(attempt_id))
    return match[0] + theme.glyph("ellipsis", theme.mode()) if match else _safe(attempt_id)


def attempt_prefix(arg: str) -> str:
    """The prefix copied from the list, or empty for a complete ID or any other text."""
    match = _ATTEMPT_ID.fullmatch(arg.strip())
    return match[1] if match and len(match[1].rpartition("_")[2]) < 32 else ""


def _history_blocks(session: Session, rows: list) -> list:
    """Show one compact line for each saved analysis."""
    blocks = [Title("Analysis history", note=_count(len(rows), "analysis", "analyses"))]
    for row in rows:
        parts = [("", "  "), ("muted", f"{_when(row['started_at'])}  "), ("accent", f"{_short_audit(row['audit_id'])}  "),
                 ("", f"{tr(_method(row))}  "), ("muted", "scope: "),
                 ("", tr_field("Scope", "root")[1] if row["scope"] == "." else _path_label(row["scope"]))]
        if row.get("selection_status") == "partial":
            parts.append(("warn", "  selection: partial"))
        blocks.append(Spans(tuple(parts), hang=4))
    return blocks + [Line(_cli("Use /report AUDIT_ID to open a saved analysis.", session.one_shot), "muted")]


def latest_audit(session: Session) -> str | None:
    """The newest analysis of this repository for the selected scope (a new session has none in memory)."""
    try:
        root = repository_root(session.repo)
    except (ValueError, OSError):
        return None
    rows = history(session.data_dir, root, limit=1, directory=session.repo, scope=session.scope)
    return rows[0]["audit_id"] if rows else None


def resolve_audit_argument(session: Session, arg: str) -> str:
    """Expand a copied screen ID only when unique within the authorized directory."""
    text, *rest = arg.split(maxsplit=1)
    match = AUDIT_PREFIX.fullmatch(text)
    if not match:
        return arg
    rows = history(session.data_dir, repository_root(session.repo), limit=2, directory=session.repo,
                   audit_prefix=match[1])
    if not rows:
        raise ValueError(f"ID de análise não encontrado: {match[1]}.")
    if len(rows) > 1:
        raise ValueError(f"ID de análise ambíguo: {match[1]}. Use mais dígitos ou o ID completo.")
    return " ".join([rows[0]["audit_id"], *rest])


def _decision_parts(arg: str) -> list[str]:
    """``ID ESTADO NOTA`` where ESTADO may be several words (``em revisão``, ``verificado por humano``)."""
    parts = arg.split(maxsplit=2)
    if len(parts) == 3:
        for size in (3, 2):
            words = arg.split(maxsplit=size + 1)
            if len(words) == size + 2 and report_ui.typed_state(" ".join(words[1:size + 1])):
                return [words[0], " ".join(words[1:size + 1]), words[-1]]
    return parts
