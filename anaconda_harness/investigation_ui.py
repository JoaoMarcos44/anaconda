"""Human-facing, local-only operations for a selected investigation."""
from pathlib import Path
from uuid import uuid4

from review_ledger.models import LedgerError

from . import console_ui, investigations
from .display import Cancelled, safe_text as _safe
from .i18n import language, tr, word
from .privacy import display_path
from .inspection import audit_markdown, repository_report, write_markdown
from .ledger import recent_attempts
from .local_tools import _read_json
from .reporting import investigation_sections
from .snapshot import repository_root
from . import theme
from .theme import Field, Line, Note, Title, emit


def _set_case(session, state):
    case_id = state["id"] if state is not None else None
    if session.investigation_id != case_id:
        from .terminal import restart_chat  # lazy: terminal imports this module on demand
        restart_chat(session.chat)
        if session.investigation_id is not None and state is not None and session.audit_id and (
            session.audit_id not in state["unlinked_audits"]
            and not any(item["audit_id"] == session.audit_id for item in state["audits"])
        ):
            session.audit_id = None
    session.investigation_id = case_id


def select_case(session, case_id, *, adopt_scope=False):
    state = investigations.resume(session.data_dir, session.repo, case_id)
    if adopt_scope:
        session.select_repository(session.repo, state["scope"])
    if state["scope"] != session.scope:
        raise ValueError(_scope_mismatch(state, session))
    _set_case(session, state)
    return state


def _scope_mismatch(state, session) -> str:
    """Which scope the case uses, which one the session is on, and how to line them up."""
    case_scope, case_id = _safe(display_path(state["scope"])), _safe(state["id"])
    told = f'Este caso usa o escopo "{case_scope}"; a sessão está em "{_safe(display_path(session.scope))}". '
    shown = f'"{case_scope}"' if " " in case_scope else case_scope
    if getattr(session, "one_shot", False):  # typed in the shell: the shell spelling
        return told + f"Use anaconda caso {case_id} --repo CAMINHO --scope {shown}."
    return told + f"Use /escopo {shown} e repita /caso {case_id}."


def short_case(case_id) -> str:
    """The first 8 characters after ``investigation_`` (display only; commands take the full ID)."""
    text = str(case_id)
    return _safe(text[len("investigation_"):][:8] if text.startswith("investigation_") else text[:8])


_STATUS = {"active": "ativo", "paused": "pausado", "completed": "concluído"}
_NOT_RECORDED = "não registrada"
_BUDGETS = {"prompt_bytes": "bytes de prompt", "source_bytes": "bytes de fonte", "analyzed_bytes": "bytes analisados",
            "attempts": "tentativas", "provider_calls": "chamadas ao provedor", "elapsed_ms": "ms",
            "input_tokens": "tokens de entrada", "output_tokens": "tokens de saída", "total_tokens": "tokens",
            "cached_input_tokens": "tokens lidos do cache", "cache_creation_input_tokens": "tokens gravados no cache",
            "cache_write_input_tokens": "tokens gravados no cache"}


def status_label(status) -> str:
    """``ativo``/``pausado``/``concluído`` (an unknown state is shown as recorded)."""
    return _safe(status) if language() == "en" else _STATUS.get(status, _safe(status))


def _limits(budgets) -> str:
    words = {} if language() == "en" else _BUDGETS
    limits = [f"{words.get(name, _safe(name).replace('_', ' '))} {value}" for name, value in (budgets or {}).items()
              if value is not None]
    return " · ".join(limits) or tr("sem limite")


def _summary(state, provider: str) -> list:
    """Rich /caso: the case at a glance; the full state stays in /caso-exportar and in plain mode."""
    commit = state.get("commit") or ""
    current = state.get("current_commit") or commit  # a case just created is at HEAD
    where = word("atual") if commit == current else tr(f"o HEAD agora é {_safe(current[:12])}")
    status = status_label(state["status"]) + (f" · {word('desatualizado')}" if state.get("stale") else "")
    pending = len(state.get("unlinked_audits") or [])
    audits = f"{len(state['audits'])}" + (f" (+{pending} pendente{'s' if pending > 1 else ''})" if pending else "")
    if state.get("stale"):
        following = "confira commit e política antes de continuar (rebase com /caso-evento)"
    elif state["status"] == "active":
        following = "digite uma pergunta" if provider == "codex" else "/auditar ou digite uma pergunta"
    else:
        following = f"/caso-retomar {_safe(state['id'])}"
    return [Title(f"Caso {_safe(state['id'])}"), Field("Situação", status),
            Field("Hipótese", _safe(state["hypothesis"])), Field("Objetivo", _safe(state["contract"])),
            Field("Escopo", f"{_safe(display_path(state['scope']))} · commit {_safe(commit[:12])} ({where})"),
            Field("Auditorias", audits), Field("Tentativas", len(state["attempts"])),
            Field("Limites", _limits(state.get("budgets"))),
            Field("Próxima ação", _safe(state.get("next_action") or _NOT_RECORDED),
                  tone="" if state.get("next_action") else "muted"),
            Line(f"Próximo: {following} · Tudo: /caso-exportar", "muted")]


_CREATE_HINT = "Crie um com /investigar CLASSE criar ou /caso-criar ARQUIVO_JSON."


def _no_case(session, select: str) -> str:
    """Selecting needs a case: with none in this repository, say how to create one instead of pointing to /casos."""
    try:
        if investigations.list_for_repo(session.data_dir, session.repo):
            return select
    except (LedgerError, ValueError, OSError):
        return select
    return f"Nenhum caso neste repositório. {_CREATE_HINT}"


def _active(session, case_id=None, *, export=False):
    case_id = case_id or session.investigation_id
    if not case_id:
        raise ValueError(_no_case(session, "Selecione primeiro um caso com /caso ID."))
    read_case = investigations.export_state if export else investigations.resume
    state = read_case(session.data_dir, session.repo, case_id)
    if state["scope"] != session.scope:
        raise ValueError(_scope_mismatch(state, session))
    return state


def _preserve_pending_capacity(state, request_id, *, audit_id=None):
    pending = state["unlinked_audits"]
    if not pending or audit_id in pending or any(item["request_id"] == request_id for item in state["revisions"]):
        return
    if len(state["revisions"]) + len(pending) + 1 > investigations.MAX_REVISIONS:
        raise ValueError("As revisões restantes estão reservadas para auditorias pendentes.")
    linked = {item["audit_id"] for item in state["audits"]}
    if audit_id is not None and audit_id not in linked and len(linked) + len(pending) + 1 > investigations.MAX_LINKS:
        raise ValueError("Os vínculos restantes estão reservados para auditorias pendentes.")


def _case_markdown(data_dir, repo, state):
    root = repository_root(repo)
    directory = root / state["authorized_directory"]
    pending = state["unlinked_audits"]
    audit_ids = [item["audit_id"] for item in state["audits"]]
    reports = [repository_report(data_dir, root, audit_id, directory=directory) for audit_id in [*audit_ids, *pending]]
    registered = {item["attempt_id"] for item in state["attempts"]}
    claims = {item["attempt_id"]: [] for item in state["attempts"]}
    for report in reports:
        if isinstance(attempt_id := report.get("attempt_id"), str) and attempt_id:
            claims.setdefault(attempt_id, []).append(report["audit_id"])
    receipts = []
    for attempt_id, audit_ids in claims.items():
        rows = recent_attempts(data_dir, attempt_id)
        if not rows and attempt_id in registered:
            raise ValueError("A tentativa associada ao caso não está disponível.")
        if rows and (attempt_id in registered or rows[0].get("audit_id") in audit_ids):
            receipts.append(rows[0])
        else:
            receipts.append({"attempt_id": attempt_id, "audit_ids": audit_ids, "status": "sem vínculo comprovado"})
    overview, history = investigation_sections({**state, "provider_receipts": receipts})
    sections = [overview]
    for report in reports:
        if report["audit_id"] in pending:
            sections.append("## Auditoria recuperada com vínculo pendente\n")
        sections.append(audit_markdown(data_dir, report, include_investigation=False))
    return "\n---\n\n".join([*sections, history]) + "\n"


def handle_case(session, command, arg, *, authorized, show, path_label):
    if command == "/casos":
        rows = investigations.list_for_repo(session.data_dir, session.repo)
        if not rows:
            emit(Note(f"Nenhum caso encontrado para este repositório. {_CREATE_HINT}", "info"))
        rich = theme.mode().rich
        if rich and rows:
            emit(Title("Investigações", note=str(len(rows)), lead=False))
        for number, row in enumerate(rows):
            if rich and number:
                emit(Line(""))
            show({"ID": row["id"], "Pasta ou arquivo em foco": row["scope"], "Situação": status_label(row["status"]),
                  "Próxima ação": row.get("next_action") or tr(_NOT_RECORDED)})
        return

    if command == "/caso":
        if arg and arg.casefold() == "off":
            _set_case(session, None)
            emit(Note("Caso desvinculado da sessão.", "ok"))
            return
        case_id = arg or session.investigation_id
        if not case_id:
            message = _no_case(session, "Selecione um caso com /caso ID ou consulte /casos.")
            if message.startswith("Nenhum caso"):  # an empty list is information, as in /casos (exit code unchanged)
                raise Cancelled(message)
            raise ValueError(message)
        state = select_case(session, case_id)
        if theme.mode().rich:
            emit(*_summary(state, session.provider))
        else:
            show(state)
        return

    if command == "/caso-criar":
        data = _read_json(Path(arg))
        if not isinstance(data, dict) or not {"hypothesis", "contract"} <= data.keys() <= {"hypothesis", "contract", "budgets"}:
            raise ValueError("O JSON de criação exige hypothesis, contract e budgets opcional.")
        if not authorized and not console_ui.agreed(
                "Registrar este caso local? Digite sim para registrar (Enter cancela): "):
            raise Cancelled("Cancelado. Nada foi registrado.")
        state = investigations.create(session.data_dir, session.repo, session.scope, authorized=True,
                                      hypothesis=data["hypothesis"], contract=data["contract"], budgets=data.get("budgets"))
        _set_case(session, state)
        if theme.mode().rich:
            emit(Note(f"Caso criado: {short_case(state['id'])}", "ok"), *_summary(state, session.provider))
        else:
            show(state)
        return

    def report(message: str, state) -> None:
        """Rich: what happened and the case at a glance. Plain: the whole record, for scripts."""
        if theme.mode().rich:
            emit(Note(message, "ok"), *_summary(state, session.provider))
        else:
            show(state)

    state = _active(session, arg if command == "/caso-retomar" else None,
                    export=command == "/caso-exportar")
    if command == "/caso-evento":
        data = _read_json(Path(arg))
        if not isinstance(data, dict) or set(data) != {"request_id", "event"}:
            raise ValueError("O JSON de evento exige request_id e event.")
        if isinstance(data["event"], dict) and data["event"].get("type") == "resume" and state["stale"]:
            raise ValueError("O caso está desatualizado; revise commit e política antes de retomá-lo.")
        _preserve_pending_capacity(state, data["request_id"])
        result = investigations.update(session.data_dir, session.repo, state["id"], data["event"],
                                       request_id=data["request_id"])
        report("Evento registrado no caso.", result)
    elif command == "/caso-retomar":
        if state["stale"]:
            raise ValueError("O caso está desatualizado; revise commit e política antes de retomá-lo.")
        for audit_id in state["unlinked_audits"]:
            state = investigations.link_audit(session.data_dir, session.repo, state["id"], audit_id, request_id=audit_id)
            emit(Note(f"Auditoria recuperada e vinculada ao caso: {audit_id}", "ok"))
        resumed = state["status"] != "active"
        if not resumed:
            emit(Note("O caso já está ativo.", "info"))
        else:
            state = investigations.update(session.data_dir, session.repo, state["id"], {"type": "resume"},
                                          request_id="console-" + uuid4().hex)
        _set_case(session, state)
        if theme.mode().rich:
            emit(*([Note("Caso retomado.", "ok")] if resumed else []), *_summary(state, session.provider))
            return
        show({"Caso": state["id"], "Status": state["status"], "Hipótese": state["hypothesis"],
              "Próxima ação": state["next_action"] or tr("Não registrada.")})
        emit(Line("Detalhes do caso: /caso", "muted"))
    elif command == "/caso-vincular":
        _preserve_pending_capacity(state, "link-" + arg, audit_id=arg)
        report(f"Análise vinculada ao caso: {arg}", investigations.link_audit(
            session.data_dir, session.repo, state["id"], arg, request_id="link-" + arg))
    elif command == "/caso-exportar":
        content = _case_markdown(session.data_dir, session.repo, state)
        destination = Path(arg or f"anaconda-{state['id']}.md").expanduser()
        try:
            path = write_markdown(content, destination)
        except FileExistsError:
            raise ValueError("O arquivo já existe. Escolha outro caminho para /caso-exportar.") from None
        emit(Note(f"Relatório exportado: {path_label(path)}", "ok"))
