"""Shared text, command help and diagnostic views for a terminal session."""
from __future__ import annotations

import re
import sys
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

from . import motion, theme
from .commands import (
    COMMANDS, COMMAND_EXAMPLES, COMMAND_GROUPS, ENGLISH_COMMANDS, ENGLISH_HELP, HELP_EXAMPLES, HELP_GROUPS, KEYS_HELP,
    KEYS_TOPIC, PORTUGUESE_NAMES, SHORTCUTS, command_name, english_alias, english_name, portuguese_name,
    full_help_topic, shown_description, shown_english_help, shown_param, unknown_command,
)
from .display import Cancelled, ErrorContext, InterruptedRecovery, human_error, readable, safe_text as _safe, source_error
from .i18n import language, tr, usage as tr_usage, using, word
from .local_tools import JOB_FIELDS, JOB_TITLE
from .privacy import display_path
from .report_ui import STATES
from .review import DESTINATIONS
from .theme import Commands, Field, Item, Line, Note, Spans, Title, emit


def _path_label(path) -> str:
    return _safe(display_path(str(path)))


def _scope_field(path) -> Field:
    """Only the display name for the root is a message. A directory can itself be named 'root'."""
    return Field("Scope", "root") if path == "." else Field("Scope", _path_label(path), data=True, hard=True)


_LINES = re.compile(r"([0-9]+)(?:-([0-9]+))?")
_FUNCTION = re.compile(r"[^\W\d][\w$]*(?:(?:\.|::)[^\W\d][\w$]*)*")  # `/ler "src/a b.py":total`


def _read_reference(value: str) -> tuple[str, int | None, int | None]:
    """(path, line, last line) of `src/a.py`, `src/a.py:10` or `src/a.py:10-20`, as an answer cites them."""
    path, separator, lines = value.rpartition(":")
    if not separator or len(path) < 2 or not (match := _LINES.fullmatch(lines)):
        return value, None, None
    if any(len(number) > len(str(sys.maxsize)) or int(number) > sys.maxsize for number in match.groups("0")):
        raise ValueError("Número de linha inválido.")
    first, last = int(match[1]), int(match[2]) if match[2] else None
    if first == 0:
        raise ValueError("Paginação inválida. A numeração começa em 1.")
    if last is not None and last < first:
        raise ValueError("A última linha do intervalo vem antes da primeira.")
    return path, first, last


def _argument(value: str, *, with_line: bool = False, preserve_spaces: bool = False) -> str | None:
    value = value.strip()
    if not value:
        return None
    if value[0] in "\"'":
        suffix = ""
        if with_line:
            path, colon, line = value.rpartition(":")
            if colon and path.endswith(value[0]) and (_LINES.fullmatch(line) or _FUNCTION.fullmatch(line)):
                value, suffix = path, colon + line
        if len(value) < 2 or value[-1] != value[0]:
            raise ValueError("Feche as aspas do argumento e tente novamente.")
        unquoted = value[1:-1] if preserve_spaces or with_line else value[1:-1].strip()
        return unquoted + suffix if unquoted.strip() else None
    return value


def _rich() -> bool:
    return theme.mode().rich


def _working(label: str, *, prompt: bool = False):
    """Show progress only on an interactive terminal outside CI."""
    return motion.Waiting(f"{label} · {motion.HINT}", prompt=prompt)


def _yes(flag) -> str:
    return word("sim" if flag else "não")


def _heading(text: str) -> Line | Title:
    """A list heading: ``Texto:`` in plain, a subtitle in rich."""
    return Title(text, level=2) if _rich() else Line(tr(text) + ":")


def _none(feminine: bool = False) -> Line:
    """The rich empty state of a list (``nenhuma`` for a feminine noun)."""
    return Line("  " + word("nenhuma" if feminine else "nenhum"), "muted")


def _count(number, singular: str, plural: str) -> str:
    return f"{number} {singular if number == 1 else plural}"


def _size(number) -> str:
    """``32 KB`` for a round limit, ``228 bytes`` otherwise."""
    if isinstance(number, int) and number >= 1000 and number % 1000 == 0:
        return f"{number // 1000} KB"
    return f"{number} bytes"


def _amount(number) -> str:
    """Display bytes, or decimal kilobytes with at most one fractional digit."""
    if not isinstance(number, int) or number < 1000:
        return f"{_safe(number)} bytes"
    if number % 1000 == 0:
        return f"{number // 1000} KB"
    return f"{number / 1000:.1f} KB"


def _when(value) -> str:
    """``12/12 03:46`` in local time for a recorded ISO timestamp (``12/12/2025 03:46`` in another year).

    English screens show ``2025-12-12 03:46``, because the order of day and month differs between countries.
    """
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return _safe(value)
    local = moment.astimezone() if moment.tzinfo else moment
    if language() == "en":
        return local.strftime("%Y-%m-%d %H:%M")
    return local.strftime("%d/%m %H:%M" if local.year == datetime.now().year else "%d/%m/%Y %H:%M")


_SESSION_HINT = re.compile(r"/(lenses auto|audit|analyze|report|lentes auto|auditar|analisar|achados|relatorio|exportar)\b")


def _cli(text: str, one_shot: bool) -> str:
    """A hint for where it is read: session commands in the console, ``anaconda ...`` in a one-shot command.

    The catalogue only knows the text with the session command, so the translation comes first.
    """
    return _SESSION_HINT.sub(r"anaconda \1", tr(text)) if one_shot else text


def _plan_hints(provider: str, first: int | None, allowed: bool) -> list[Line]:
    """Keep the same range when the next command checks or submits this plan."""
    if not first:
        if provider == "codex":
            return [Line("Próximo: /privacidade para conferir o lote; /auditar exige o Claude Code (/provedor claude-code).", "muted")]
        return [Line("Próximo: /privacidade para conferir o lote e /auditar para enviar." if allowed else
                     "Use /privacy to check why this selection is blocked.", "muted")]
    check = Line(f"Check with /privacy --from-line={first}.", "muted")
    if provider == "codex":
        return [check, Line("A review requires Claude Code (/provider claude-code).", "muted")]
    if not allowed:
        return [Line(f"Use /privacy --from-line={first} to check why this selection is blocked.", "muted")]
    return [check, Line(f"Request a review with /audit --from-line={first}.", "muted")]


def _excerpt_notes(result: dict, one_shot: bool = False, *, can_continue: bool = True) -> list:
    if result.get("excerpt_blocked"):
        return _blocked_excerpt(result, one_shot)
    if part := result.get("source_excerpt"):
        first, last, total = (part[key] for key in ("first_line", "last_line", "total_lines"))
        notes = [Note(f"Partial review of lines {first}–{last} of {total}.", "warn")]
        if last < total:
            if can_continue:
                notes.append(_next_excerpt(result, last + 1, one_shot))
            else:
                notes.append(Note("Check that the selected file and commit match this report before continuing.", "warn"))
        return notes
    if result.get("skipped", {}).get("file_size"):
        return [Line(_cli("Use /scope FILE and /plan to preview an excerpt of a file up to 768 KiB.", one_shot), "muted")]
    if result.get("skipped", {}).get("prompt_budget") and not result.get("selected"):
        return [Note("No complete source fits. Check the prompt budget or select a shorter line.", "warn")]
    return []


def _blocked_excerpt(result: dict, one_shot: bool) -> list:
    part = result["excerpt_blocked"]
    first, following = part["first_line"], part["next_line"]
    if part["reason"] == "line_size":
        reason = f"Line {first} exceeds the 48 KiB excerpt limit. It was left out."
    elif part["reason"] == "prompt_budget":
        reason = f"Line {first} needs a prompt of at least {part['required_prompt_bytes']} bytes. It was left out."
    elif following:
        reason = f"Only blank lines fit starting at line {first}."
    else:
        reason = f"All lines from line {first} to the end are blank."
    notes = [Note(reason, "warn")]
    if following:
        notes.append(_next_excerpt(result, following, one_shot))
    return notes


def _next_excerpt(result: dict, start: int, one_shot: bool) -> Line:
    """Shell invocations have no memory of the selected scope. Only quote ordinary path characters."""
    if not one_shot:
        return Line(f"Preview the next excerpt with /plan --from-line={start}.", "muted")
    path = result.get("scope") or ""
    if (re.fullmatch(r"[\w./ -]{1,300}", path) and " /" not in path and path != "." and _path_label(path) == path):
        message = tr(f'With the same repository and options, run anaconda plan --from-line={start} --scope="{{}}".')
        return Line(message.format(path), "muted", data=True)
    return Line(f"Keep --scope and the other options when running anaconda plan --from-line={start}.", "muted")


_HELP_FOOTER = ("Use /ajuda COMANDO para consultar a sintaxe, /ajuda investigação para comandos de casos e "
                "/ajuda teclas para atalhos e acessibilidade. Caminhos são relativos à raiz Git.")


def _usage(name: str) -> tuple[str, str]:
    """The Portuguese name first; the English one stays valid and is named after the description."""
    if language() == "en":
        alias = english_name(name)
        param, description = shown_english_help(alias)
        return f"{alias} {param}".rstrip(), description
    param, description = shown_param(name), shown_description(name)
    if name in PORTUGUESE_NAMES:
        return f"{PORTUGUESE_NAMES[name]} {param}".rstrip(), f"{description} (ou {name})"
    return f"{name} {param}".rstrip(), description


def completion_commands() -> dict[str, str]:
    """Lead with the tutorial and local context tools, keeping legacy spellings searchable."""
    names = {name: ENGLISH_HELP[key][1] for key in ("/skill", "/compact", "/context-window", "/help")
             for name in (key, portuguese_name(key))}
    for name in COMMANDS:
        description = shown_description(name)
        if name in PORTUGUESE_NAMES:
            names[PORTUGUESE_NAMES[name]] = description
        names[name] = description
    names.update({alias: row[2] for alias, row in ENGLISH_COMMANDS.items()})
    names.update({alias: shown_description(name) for alias, name in SHORTCUTS.items()})
    names.update({key: description for key, (_, description) in ENGLISH_HELP.items()})
    return names


_HELP_GROUPS_FOOTER = "Use /ajuda COMANDO ou /ajuda GRUPO para os detalhes, /ajuda tudo para a lista completa e /ajuda teclas para atalhos."
_WHOLE_HELP = {"tudo", "todos", "all"}


def patch_actions(reference: str, *, documents: bool, show_diff: bool) -> list[theme.Block]:
    """Keep each review command copyable, dropping help before wrapping an ID."""
    actions = []
    if show_diff:
        actions.append(("/patches", "Show the full diff."))
    if not documents:
        actions.append(("/test", "Test in a temporary copy."))
    actions.extend((("/apply", "Review and apply."), ("/discard", "Discard this proposal.")))
    rows = [(tr_usage(name), tr(description)) for name, description in actions]
    column = max(theme.cells(name) for name, _ in rows) + 1 + theme.cells(reference)
    width = theme.mode().width
    if width >= column + 4 + max(theme.MIN_DESCRIPTION, *(theme.cells(desc) for _, desc in rows)):
        commands = tuple((f"{name} {reference}", desc) for name, desc in rows)
        return [Commands(commands, column=column, data=True)]
    indent = "  " if column + 2 <= width else ""
    return [Spans((("", indent), ("accent", name), ("muted", " " + reference)), data=True)
            for name, _ in rows]


def command_index(names) -> Spans:
    """One group in the short help: the names only, so the whole index fits a screen."""
    parts = [part for name in names for part in (("", "  "), ("accent", name))]
    return Spans(tuple(parts), hang=2)


def command_examples(name: str) -> tuple[Field, Field]:
    """Keep each example copyable without a closing parenthesis or a second command."""
    console, shell = COMMAND_EXAMPLES[name]
    return (Field("Console", tr_usage(tr(console)), data=True),
            Field("Shell", tr_usage(tr(shell)), data=True))


def _help(topic: str | None = None, *, active_skill: str | None = None, short: bool = False, one_shot: bool = False) -> None:
    """``short``: the console shows an index first, because a long list pushes its own start off the screen."""
    if topic and topic.casefold() in _WHOLE_HELP:
        topic, short = None, False
    first, _, subtopic = (topic or "").partition(" ")
    # /repo has the same spelling in both languages and /search predates the English aliases.
    discovery = language() == "pt" and (topic or "").casefold().removeprefix("/") in {"repo", "search"}
    code_help = bool(topic and language() != "source" and command_name(topic) in {"/copiar", "/patches", "/implementar"})
    if first.casefold() == "english" or discovery or code_help or (topic and (english_alias(topic) or full_help_topic(topic))):
        from .skill_ui import show_help
        # "/ajuda english" asks for that language. "/help read" in a Portuguese console does not.
        with using("en") if first.casefold() == "english" else nullcontext():
            show_help(subtopic if first.casefold() == "english" else topic or "", active_skill, short=short)
        return
    group = HELP_GROUPS.get(topic.casefold()) if topic else None
    if topic and topic.casefold().removeprefix("/") == "keys":
        group = KEYS_TOPIC
    if group == KEYS_TOPIC:
        if _rich():
            from .skill_ui import show_keys
            show_keys()
        else:
            emit(Title(KEYS_TOPIC), *(Line(line) for line in KEYS_HELP))
        return
    names = COMMAND_GROUPS[group] if group else None
    if topic and not group:
        name = command_name(topic)
        if name not in COMMANDS:
            raise unknown_command(name, legacy_help=True)
        names = [name]
    if names is not None:  # a group is its commands' individual helps, in order (console and CLI alike)
        rich = _rich()
        for name in names:
            usage, description = _usage(name)
            if rich:
                emit(Commands(((usage, description),), fixed=True))
            else:
                print(f"{tr_usage(usage)} — {tr(description)}")
            if name in COMMAND_EXAMPLES:
                if rich:
                    emit(*command_examples(name))
                else:
                    console, shell = COMMAND_EXAMPLES[name]
                    emit(Line(f"  Exemplo: {tr_usage(tr(console))} (no terminal: {tr_usage(tr(shell))})", "muted"))
        return
    rich = _rich()
    blocks = [Title("Comandos da sessão")]
    if rich:
        blocks += [Title("Exemplos para copiar", level=2), Commands(HELP_EXAMPLES, column=29, fixed=True)]
    if rich and short:
        for group, commands in COMMAND_GROUPS.items():
            named = english_name if language() == "en" else portuguese_name
            blocks += [Title(group, level=2), command_index(map(named, commands))]
        emit(*blocks, Line(""), Line(_HELP_GROUPS_FOOTER, "muted"))
        return
    for group, commands in COMMAND_GROUPS.items():
        blocks += [Title(group, level=2)] if rich else [Line(""), Line(group)]
        # rich: one fixed column for every group; a longer usage prints alone with its description below
        blocks.append(Commands(tuple(_usage(command) for command in commands), stack=True, fixed=True))
    blocks += [Line(""), Line(_HELP_FOOTER, "muted")]
    if one_shot:
        blocks += [Line("Fora do console, escreva anaconda no lugar da barra, como em anaconda analisar.", "muted")]
    emit(*blocks)


_OWN_TEXT = {"notice", "hypothesis", "observation", "recommendation", "contract", "reason"}  # often a message of ours


def _field(label: str, item, indent: str, rich: bool, key: object = "") -> Field:
    if isinstance(item, str):
        shown = _PORTUGUESE_VALUES.get(key, {}).get(item) if language() == "pt" else None
        return Field(label, shown or _safe(item), indent, data=not shown and key not in _OWN_TEXT)
    if item is None:
        return Field(label, word("indisponível"), indent, tone="muted")
    if isinstance(item, (list, dict)):
        return Field(label, "—", indent, tone="muted")
    if rich and isinstance(item, bool):
        return Field(label, _yes(item), indent, tone="ok" if item else "muted")
    return Field(label, _safe(item), indent)


# Portuguese labels for keys of saved records shown by /achados, /estado, /diagnostico and similar views.
_LABELS = {
    "windows_job": JOB_TITLE, **JOB_FIELDS,
    "audit_id": "ID da análise", "repository": "Repositório", "findings": "Achados", "finding_id": "ID do achado",
    "kind": "Tipo", "commit": "Commit", "scope": "Pasta ou arquivo em foco", "model": "Modelo",
    "provider": "Serviço do modelo", "state": "Estado", "history": "Histórico", "note": "Nota",
    "timestamp": "Data", "started_at": "Início", "finished_at": "Fim", "path": "Arquivo", "line": "Linha",
    "quote": "Citação", "observation": "Observação", "recommendation": "Recomendação", "rule_id": "Regra",
    "severity": "Severidade", "summary": "Resumo", "limitations": "Limitações", "from": "De", "to": "Para",
    "python": "Python", "version": "Versão", "executable": "Executável", "package": "Pacote",
    "executables": "Executáveis", "providers": "Serviços do modelo", "available": "Disponível",
    "cli_available": "CLI disponível", "checksum_configured": "Checksum configurado",
    "capabilities": "Recursos", "conversation": "Conversa", "formal_audit": "Revisão pelo modelo",
    "supported": "Suportado", "reason": "Motivo", "identity_check": "Conferência do modelo",
    "coverage": "Cobertura", "eligible_files": "Arquivos elegíveis", "eligible_python": "Python elegíveis",
    "analyzed_python": "Python analisados", "syntax_errors": "Erro de sintaxe", "not_read_python": "Python não lidos",
    "non_python": "Outras linguagens", "unresolved_imports": "Imports não resolvidos",
    "ambiguous_imports": "Imports ambíguos",
    "skipped": "Omitidos", "hypothesis": "Hipótese",
}
# More keys of /critico, /comparar, /vinculos, /integridade, /tokens and /benchmark, only for a Portuguese interface.
_PORTUGUESE_LABELS = {
    "evidence_check": "Conferência da evidência", "method": "Método", "recorded": "Registrada", "notice": "Aviso",
    "questions": "Perguntas", "records": "Registros", "human_decisions": "Decisões humanas",
    "independent_reviews": "Revisões independentes", "limitations_recorded": "Limitações registradas",
    "submitted_count": "Arquivos enviados", "scanned_count": "Arquivos examinados", "analyzed_bytes": "Bytes analisados",
    "selection_status": "Seleção", "extension": "Tipo de arquivo não aceito",
    "graph_seal": "Selo do grafo", "report_integrity": "Integridade do relatório", "algorithm": "Algoritmo",
    "leaves": "Folhas", "root": "Raiz", "status": "Situação", "nodes": "Itens", "edges": "Vínculos", "id": "ID",
    "text": "Texto", "relation": "Relação", "original_commit": "Commit original", "current_commit": "Commit atual",
    "original_scope": "Escopo original", "current_scope": "Escopo atual", "submitted": "Enviados",
    "original_line": "Linha original", "matching_lines": "Linhas atuais", "matching_occurrences": "Ocorrências",
    "provider_usage": "Consumo informado", "input_tokens": "Tokens de entrada",
    "cached_input_tokens": "Tokens lidos do cache", "output_tokens": "Tokens de saída",
    "corpus": "Corpus", "corpus_sha256": "SHA-256 do corpus", "cases": "Casos", "contract": "Contrato", "source": "Fonte",
    "loggedIn": "Sessão ativa", "logged_in": "Sessão ativa",
    "provenance": "Origem", "evidencias": "Evidências", "references": "Referências", "role": "Papel",
    "attempt_id": "ID da tentativa", "attempts": "Tentativas", "request_id": "ID do pedido", "selection_id": "ID da seleção",
    "requested_model": "Modelo pedido", "reported_model": "Modelo informado", "observed_models": "Modelos observados",
    "session_id": "ID da sessão", "provider_session_id": "ID da sessão", "invocation_id": "ID da chamada",
    "configuration_sha256": "SHA-256 da configuração", "request_configuration_sha256": "SHA-256 do pedido",
    "response_sha256": "SHA-256 da resposta", "binary_sha256": "SHA-256 do programa", "identity_status": "Identidade do modelo",
    "client": "Cliente", "cli_version": "Versão da CLI", "provider_execution": "Execução", "provider_calls": "Chamadas ao provedor",
    "evaluation_status": "Avaliação", "outcome": "Desfecho", "category": "Categoria", "phase": "Etapa",
    "usage": "Consumo", "usage_source": "Origem do consumo", "prompt_bytes": "Bytes do prompt", "source_bytes": "Bytes das fontes",
    "elapsed_ms": "Duração (ms)", "total_tokens": "Total de tokens", "cache_creation_input_tokens": "Tokens gravados no cache",
    "cache_write_input_tokens": "Tokens gravados no cache", "budgets": "Orçamentos", "budget_status": "Situação do orçamento",
    "known": "Conhecido", "limit": "Limite", "remaining": "Restante", "unknown_receipts": "Recibos sem consumo",
    "policy": "Política", "allow": "Permitidos", "deny": "Bloqueados", "allow_send": "Envio permitido", "configured": "Configurada",
    "current_policy": "Política atual", "event": "Evento", "type": "Tipo", "revision": "Revisão", "revisions": "Revisões",
    "recorded_at": "Registrado em", "created_at": "Criado em", "updated_at": "Atualizado em", "next_action": "Próxima ação",
    "stop_reason": "Motivo da parada", "completion_reason": "Motivo da conclusão", "targets": "Alvos", "configs": "Configurações",
    "audits": "Análises", "unlinked_audits": "Análises sem vínculo", "unlinked_audits_truncated": "Há mais análises sem vínculo",
    "sources": "Fontes", "source_validation": "Conferência das fontes", "line_ranges": "Linhas", "dependencies": "Dependências",
    "controls": "Controles", "blob_oid": "Objeto Git", "git_blobs": "Objetos Git", "scanned_git_blobs": "Objetos Git examinados",
    "baselines": "Referências anteriores", "authorized_directory": "Pasta autorizada", "authorized": "Autorizado",
    "alternatives": "Alternativas", "stale": "Desatualizado", "stale_reasons": "Motivos da desatualização",
    "can_rebase": "Pode ser atualizado", "receipt_seal": "Selo do recibo", "receipt_integrity": "Integridade do recibo",
    "evidence_seal": "Selo da evidência", "context_omissions": "Omissões do contexto", "metrics": "Métricas",
    "scanned": "Examinados", "syntax_error": "Erro de sintaxe", "count": "Quantidade", "fields": "Campos", "metadata": "Metadados",
    "receipt_version": "Versão do recibo", "mode": "Modo", "synthetic": "Sintético", "association": "Associação", "authenticity": "Autenticidade", "groups": "Grupos",
    "binary": "Programa", "auth_method": "Forma de login", "auth_preference": "Preferência de login", "auth_provider": "Conta",
    "auth_route_compatible": "Login compatível", "observed_plan": "Plano informado", "review_budget": "Orçamento da revisão",
    "upper": "Limite superior", "lower": "Limite inferior", "upper_inclusive": "Inclui o limite superior",
    "mean_confidence": "Confiança média", "observed_fraction": "Fração observada", "calibration": "Calibração", "bins": "Faixas",
    "precision": "Precisão", "recall": "Recall", "tp": "Acertos (TP)", "fp": "Falsos positivos (FP)", "fn": "Perdidos (FN)",
    "ece": "ECE", "brier_score": "Brier",
}
# Fixed words of the saved records, by key, for the same interface. The JSON output keeps the originals.
_PORTUGUESE_VALUES = {
    "state": {**STATES, "started": "iniciada", "completed": "concluída", "interrupted": "interrompida", "failed": "falhou", "refused": "recusada", "unfinished": "sem fim registrado"},
    "identity_status": {"matched": "confere com o modelo pedido", "mismatch": "diverge do modelo pedido",
                        "unreported": "não informada", "not_reported": "não informada", "not_observed": "não observada"},
    "evaluation_status": {"verified": "conferida", "inconclusive": "inconclusiva"},
    "outcome": {"completed": "concluída", "interrupted": "interrompida", "failed": "falhou", "timeout": "tempo esgotado",
                "integrity_mismatch": "resposta diferente do recibo", "model_mismatch": "modelo diferente do pedido",
                "model_unverified": "modelo não confirmado", "network_error": "conexão", "service_unavailable": "serviço fora do ar", "circuit_open": "espera após falhas",
                "transport_error": "falha neste computador", "client_unavailable": "cliente não instalado", "client_outdated": "cliente antigo", "client_crashed": "cliente fechou sozinho", "client_config": "configuração do cliente",
                "binary_integrity": "checksum do cliente"},
    "from": STATES, "to": STATES, "authenticity": {"not_established": "não comprovada"},
    "coverage": {"execution_and_attempt_metadata": "execução e dados da tentativa",
                 "execution_and_binding": "execução e vínculo", "none": "nenhuma"},
    "category": {"integrity": "integridade", "identity": "identidade do modelo", "authentication": "login",
                 "authorization": "acesso ao modelo", "permission": "permissão", "unexpected_tool": "ferramenta inesperada",
                 "incomplete_context": "contexto incompleto", "safety_refusal": "recusa do modelo", "usage_limit": "limite de uso",
                 "incomplete_response": "resposta incompleta", "cancelled": "cancelada", "infrastructure": "infraestrutura"},
    "role": {"source": "origem", "sink": "destino", "guard": "proteção", "call": "chamada", "definition": "definição",
             "context": "contexto"},
    "status": {"active": "ativo", "paused": "pausado", "completed": "concluído", "unsealed": "sem selo", "verified": "conferido", "same_line": "mesma linha", "moved_line": "mudou de linha",
               "evidence_changed": "trecho alterado", "ambiguous": "mais de uma ocorrência",
               "out_of_coverage": "fora da cobertura"},
    "kind": {"hypothesis": "hipótese", "source_quote": "citação do código", "human_decision": "decisão humana",
             "imported_test_coverage": "cobertura de teste importada", "review_execution": "execução da revisão",
             "conversation": "conversa", "audit": "auditoria", "alternative": "explicação alternativa",
             "independent_review": "revisão independente", "test_observation": "observação de teste",
             "negative_control": "controle negativo", "reviewer_note": "nota de revisão", "post_fix_test": "teste após a correção"},
    "relation": {"cites": "cita", "covers": "cobre", "assesses": "avalia", "supports": "sustenta",
                 "contradicts": "contradiz", "inconclusive": "inconclusiva", "alternative_to": "alternativa a",
                 "observed_in": "observada em"},
    "selection_status": {"partial": "parcial", "selected_scope": "todo o escopo"},
    "method": {"literal_source_line": "linha literal do código"},
}

_DOCTOR_VALUES = {"unavailable": "indisponível", "preflight": "conferida antes do envio",
                  "response": "conferida na resposta"}
_ENGLISH_DOCTOR_VALUES = {"unavailable": "not available", "preflight": "checked before sending",
                          "response": "checked in the answer"}


def _doctor_screen(value, plain: bool = False):
    """A copy of ``doctor()`` with its English status words in Portuguese (the JSON keeps them).

    ``plain``: booleans as ``sim``/``não`` too (rich mode already shows them so, with a tone).
    """
    if isinstance(value, dict):
        return {key: _doctor_screen(item, plain) for key, item in value.items()}
    if isinstance(value, list):
        return [_doctor_screen(item, plain) for item in value]
    if plain and isinstance(value, bool):
        return _yes(value)
    if not isinstance(value, str):
        return value
    return (_ENGLISH_DOCTOR_VALUES if language() == "en" else _DOCTOR_VALUES).get(value) or tr(value)


def _doctor_verdict(report: dict, provider: str, one_shot: bool) -> Note:
    """One line after /diagnostico from what ``doctor()`` already knows: it starts no client and checks no login."""
    if provider == "claude":
        return Note("A API deste checkpoint foi retirada. Escolha /provedor claude-code ou /provedor codex.", "warn")
    destination = tr(DESTINATIONS.get(provider, provider))
    if (report.get("executables") or {}).get("git", {}).get("available") is False:
        return Note(human_error("Git executable not found in absolute PATH entries", console=not one_shot), "warn")
    client = (report.get("providers") or {}).get(provider) or {}
    if not client.get("cli_available"):
        from .executables import missing_npm
        command = _install_command(provider)
        message = missing_npm(destination, command, diagnosis=True) or f"Falta instalar o {destination}: rode {command} em um terminal."
        return Note(message, "warn")
    login = "anaconda login" if one_shot else "/login"
    if one_shot and provider == "claude-code":
        login += " claude-code"
    return Note(f"{destination} instalado. Login: confira com {login}", "info")


def _shown_value(key: str, value: str) -> str:
    """A fixed word of a saved record in the interface language."""
    return (_PORTUGUESE_VALUES.get(key, {}).get(value) if language() == "pt" else None) or _safe(value).replace("_", " ")


def _label(key) -> str:
    label = _LABELS.get(key) or (_PORTUGUESE_LABELS.get(key) if language() == "pt" else None)
    return label or _safe(key).replace("_", " ")


def _field_blocks(value, indent: str, rich: bool) -> list:
    if isinstance(value, dict):
        blocks = []
        for key, item in value.items():
            label = _label(key)
            if isinstance(item, (list, dict)) and item:
                blocks.append(Title(label, level=2) if rich and not indent else Line(f"{indent}{label}", "title"))
                blocks += _field_blocks(item, indent + "  ", rich)
            elif rich and key == "source" and isinstance(item, str) and "\n" in item:  # code of a reference case
                blocks.append(Line(f"{indent}{label}", "title"))
                blocks += [Line(f"{indent}  {line}", hard=True) for line in readable(item).rstrip("\n").split("\n")]
            else:
                blocks.append(_field(label, item, indent, rich, key))
        return blocks
    if isinstance(value, list):
        blocks = []
        for index, item in enumerate(value):
            if rich and index and isinstance(item, dict):
                blocks.append(Line(""))  # records are easier to tell apart
            blocks += _field_blocks(item, indent, rich)
        return blocks
    return [Item(_safe(value), indent) if rich else Line(f"{indent}• {tr(_safe(value))}")]


def _fields(value, indent="") -> None:
    """Render small structured inspection results as indented terminal text."""
    emit(*_field_blocks(value, indent, _rich()))


def _numbered(line, content) -> Spans:
    """A source line with its number in a muted gutter."""
    bar = "│" if theme.mode().unicode else "|"  # a cp1252 pipe or file gets the ASCII bar, as in rich mode
    return Spans((("muted", f"{line:>5} {bar} "), ("", _safe(content))), hang=8, data=True)


_NEXT = {  # rich only: the likely next step after an important command
    "/analisar": "Use /report for the details.",
    "/escopo": "Ask a question about the selected scope or use /analyze.",
    "/repo": "Use /analyze to inspect the code or /scope PATH to select a folder.",
    "/auditar": "Use /status ID to see the details of a finding, type “fix ID” to request the patch, or /export to save the report.",
    "/indexar": "Use /read PATH to open a file. Press Tab to complete its path.",
}
_NOTHING_FOUND = "Use /export to save the report."  # after a review without findings
_HUNT = "nada por aqui ainda — /analisar começa a caçada"  # rich only: the last line of an empty state
_EMPTY = {  # rich only: what to do when a list is empty
    "/historico": "  Use /analyze to inspect the current commit locally.",
    "/tentativas": "  As tentativas aparecem aqui depois de /auditar ou de uma pergunta ao modelo.",
}
_SEND_PROMPT = "Type yes to send (Enter cancels): "
_CONFIG_NOTE = ("Com /config on, um .json, .toml ou .yaml do último commit entra quando o escopo é o próprio arquivo, "
                "e os workflows quando o escopo é .github/workflows.")
_DAYBREAK_NOTE = ("O Daybreak Blue exige inscrição aprovada na sua conta; sem ela o provedor recusa o pedido. "
                  "/daybreak off desfaz.")


def client_missing(provider: str) -> str:
    """What to do when the client of a provider is not on this computer. The other one may be."""
    from . import providers  # lazy: the help does not need the clients
    from .executables import missing_npm
    label = providers.get(provider).label
    other = next((item for item in providers.PROVIDERS.values() if item.name != provider and item.installed_path() is not None), None)
    command = _install_command(provider)
    message = missing_npm(label, command) or f"{label} is not installed. Run {command} in a terminal and check with /doctor."
    if other is not None:
        message += f" {other.label} is installed here: to use it, type /provider {other.name}."
    return message


def _install_command(provider: str) -> str:
    from . import codex, executables
    return executables.install_command(DESTINATIONS.get(provider, provider), codex._NEWEST_WINDOWS_RELEASE if provider == "codex" else "")


_RESTARTED = "A conversa recomeçou: as perguntas anteriores não serão enviadas."
_NOT_KEPT = "Possible sensitive data. This answer was left out of chat history."
_IDENTITY = "Could not verify the model used for this answer."
_IDENTITY_AGAIN = "Model identity still unverified."


def restart_chat(chat, *, english: bool = False, **options) -> None:
    """``chat.clear()``, saying so when earlier questions would have gone with the next one."""
    had_history = bool(chat.history or chat.excerpts)
    chat.clear(**options)
    if had_history:
        emit(Note("A new chat started. Previous messages will not be sent." if english else _RESTARTED, "info"))


_NOTHING_SENT = "Cancelado. Nada foi enviado."
_CANCELLED = {"/perguntar": "Question cancelled.", "/privado": "Question cancelled.", "/login": "Login cancelled.", "/auditar": "Review cancelled.",
              "/analisar": "Analysis cancelled.", "/lentes": "Signal search cancelled.", "/buscar": "Search cancelled.",
              "/arquitetura": "Architecture map cancelled.", "/indexar": "Indexing cancelled.", "/cobertura": "Coverage check cancelled.",
              "/implementar": "Patch request cancelled.", "/testar": "Tests cancelled. Nothing was applied.",
              "/aplicar": "Cancelled. Nothing was applied."}  # `implementation.apply` returns the files to what they were, or names those it could not


def _cancelled(command: str, exc: KeyboardInterrupt) -> str | None:
    if isinstance(exc, InterruptedRecovery):
        return "Cancelled. No additional changes were made."
    return _CANCELLED.get(command)


_INSTRUCTION = re.compile(r"(?<=[.?!])\s+(?=(?:Use|Digite|Consulte|Confira|Informe|Escolha|Selecione) )")
_UNKNOWN = re.compile(r"Comando desconhecido\.(?: Você quis dizer (\S+)\?)? Digite /ajuda\.")


def _error_blocks(exc, repo: Path | None = None) -> list:
    """Plain: ``ANACONDA: mensagem``. Rich: ``✗ mensagem`` and the instruction muted on the line below."""
    source = source_error(_safe(exc), console=True, repo=repo, context=ErrorContext.of(exc))
    text = tr(source)
    if isinstance(exc, Cancelled):  # the person said no: information, not a failure
        return [Note(text, "info")]
    if not _rich():
        return [Note(f"ANACONDA: {text}", "error")]
    unknown = _UNKNOWN.fullmatch(source)
    if unknown:
        dot = theme.glyph("dot", theme.mode())
        hint = f" {dot} {tr(f'quis dizer {tr_usage(unknown[1])}?')}" if unknown[1] else ""
        return [Note(tr("Comando desconhecido") + hint, "error"), Line("  Digite /ajuda para ver os comandos.", "muted")]
    message, *rest = _INSTRUCTION.split(text, maxsplit=1)
    return [Note(message, "error"), *([Line("  " + rest[0], "muted")] if rest else [])]
