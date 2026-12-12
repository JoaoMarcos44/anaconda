"""Human-facing, local-only operations for a selected investigation."""
from pathlib import Path
from uuid import uuid4

from review_ledger.models import LedgerError

from . import console_ui, investigations
from .display import Cancelado
from .inspection import audit_markdown, repository_report, write_markdown
from .ledger import recent_attempts
from .local_tools import _read_json
from .reporting import investigation_sections
from .snapshot import repository_root
from . import theme
from .theme import Line, Note, Title, emit


def _set_case(session, state):
    case_id = state["id"] if state is not None else None
    if session.investigation_id != case_id:
        session.chat.clear()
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
        raise ValueError("O escopo do caso não corresponde ao escopo selecionado.")
    _set_case(session, state)
    return state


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
        raise ValueError("O escopo do caso não corresponde ao escopo selecionado.")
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
            show({key: row[key] for key in ("id", "scope", "status", "next_action") if key in row})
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
                raise Cancelado(message)
            raise ValueError(message)
        show(select_case(session, case_id))
        return

    if command == "/caso-criar":
        data = _read_json(Path(arg))
        if not isinstance(data, dict) or not {"hypothesis", "contract"} <= data.keys() <= {"hypothesis", "contract", "budgets"}:
            raise ValueError("O JSON de criação exige hypothesis, contract e budgets opcional.")
        if not authorized and console_ui.ask("Registrar este caso local? Digite sim para registrar (Enter cancela): "
                                             ).strip().casefold() != "sim":
            raise Cancelado("Cancelado. Nada foi registrado.")
        state = investigations.create(session.data_dir, session.repo, session.scope, authorized=True,
                                      hypothesis=data["hypothesis"], contract=data["contract"], budgets=data.get("budgets"))
        _set_case(session, state)
        show(state)
        return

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
        show(result)
    elif command == "/caso-retomar":
        if state["stale"]:
            raise ValueError("O caso está desatualizado; revise commit e política antes de retomá-lo.")
        for audit_id in state["unlinked_audits"]:
            state = investigations.link_audit(session.data_dir, session.repo, state["id"], audit_id, request_id=audit_id)
            emit(Note(f"Auditoria recuperada e vinculada ao caso: {audit_id}", "ok"))
        if state["status"] == "active":
            emit(Note("O caso já está ativo.", "info"))
        else:
            state = investigations.update(session.data_dir, session.repo, state["id"], {"type": "resume"},
                                          request_id="console-" + uuid4().hex)
        _set_case(session, state)
        show({"Caso": state["id"], "Status": state["status"], "Hipótese": state["hypothesis"],
              "Próxima ação": state["next_action"] or "Não registrada."})
        emit(Line("Detalhes do caso: /caso", "muted"))
    elif command == "/caso-vincular":
        _preserve_pending_capacity(state, "link-" + arg, audit_id=arg)
        show(investigations.link_audit(session.data_dir, session.repo, state["id"], arg,
                                       request_id="link-" + arg))
    elif command == "/caso-exportar":
        content = _case_markdown(session.data_dir, session.repo, state)
        destination = Path(arg or f"anaconda-{state['id']}.md").expanduser()
        try:
            path = write_markdown(content, destination)
        except FileExistsError:
            raise ValueError("O arquivo já existe. Escolha outro caminho para /caso-exportar.") from None
        emit(Note(f"Relatório exportado: {path_label(path)}", "ok"))
