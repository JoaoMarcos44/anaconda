"""Shared text, command help and diagnostic views for a terminal session."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from . import motion, theme
from .commands import (
    COMMANDS, COMMAND_EXAMPLES, COMMAND_GROUPS, ENGLISH_COMMANDS, ENGLISH_HELP, HELP_EXAMPLES, HELP_GROUPS, KEYS_HELP,
    KEYS_TOPIC, PORTUGUESE_NAMES, SHORTCUTS, command_name, english_alias, shown_description, shown_param, unknown_command,
)
from .display import Cancelled, ErrorContext, human_error, safe_text as _safe
from .privacy import display_path
from .review import DESTINATIONS
from .theme import Commands, Field, Item, Line, Note, Spans, Title, emit


def _path_label(path) -> str:
    return _safe(display_path(str(path)))


def _argument(value: str, *, with_line: bool = False, preserve_spaces: bool = False) -> str | None:
    value = value.strip()
    if not value:
        return None
    if value[0] in "\"'":
        suffix = ""
        if with_line:
            path, colon, line = value.rpartition(":")
            if colon and path.endswith(value[0]) and line.isascii() and line.isdecimal():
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
    return "sim" if flag else "não"


def _heading(text: str) -> Line | Title:
    """A list heading: ``Texto:`` in plain, a subtitle in rich."""
    return Title(text, level=2) if _rich() else Line(text + ":")


def _none(feminine: bool = False) -> Line:
    """The rich empty state of a list (``nenhuma`` for a feminine noun)."""
    return Line("  nenhuma" if feminine else "  nenhum", "muted")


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
    """``12/12 03:46`` in local time for a recorded ISO timestamp (``12/12/2025 03:46`` in another year)."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return _safe(value)
    local = moment.astimezone() if moment.tzinfo else moment
    return local.strftime("%d/%m %H:%M" if local.year == datetime.now().year else "%d/%m/%Y %H:%M")


_SESSION_HINT = re.compile(r"/(lenses auto|audit|analyze|report|lentes auto|auditar|analisar|achados|relatorio|exportar)\b")


def _cli(text: str, one_shot: bool) -> str:
    """A hint for where it is read: session commands in the console, ``anaconda ...`` in a one-shot command."""
    return _SESSION_HINT.sub(r"anaconda \1", text) if one_shot else text


_HELP_FOOTER = ("Use /ajuda COMANDO para consultar a sintaxe, /ajuda investigação para comandos de casos e "
                "/ajuda teclas para atalhos e acessibilidade. Caminhos são relativos à raiz Git.")


def _usage(name: str) -> tuple[str, str]:
    """The Portuguese name first; the English one stays valid and is named after the description."""
    param, description = shown_param(name), shown_description(name)
    if name in PORTUGUESE_NAMES:
        return f"{PORTUGUESE_NAMES[name]} {param}".rstrip(), f"{description} (ou {name})"
    return f"{name} {param}".rstrip(), description


def completion_commands() -> dict[str, str]:
    """Lead with the tutorial and local context tools, keeping legacy spellings searchable."""
    names = {key: ENGLISH_HELP[key][1] for key in ("/skill", "/compact", "/context-window", "/help")}
    for name in COMMANDS:
        description = shown_description(name)
        if name in PORTUGUESE_NAMES:
            names[PORTUGUESE_NAMES[name]] = description
        names[name] = description
    names.update({alias: row[2] for alias, row in ENGLISH_COMMANDS.items()})
    names.update({alias: shown_description(name) for alias, name in SHORTCUTS.items()})
    names.update({key: description for key, (_, description) in ENGLISH_HELP.items()})
    return names


def _help(topic: str | None = None, *, active_skill: str | None = None) -> None:
    language, _, subtopic = (topic or "").partition(" ")
    if language.casefold() == "english" or (topic and english_alias(topic)):
        from .skill_ui import show_help
        show_help(subtopic if language.casefold() == "english" else topic or "", active_skill)
        return
    group = HELP_GROUPS.get(topic.casefold()) if topic else None
    if group == KEYS_TOPIC:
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
                print(f"{usage} — {description}")
            if name in COMMAND_EXAMPLES:
                console, shell = COMMAND_EXAMPLES[name]
                emit(Line(f"  Exemplo: {console} (no terminal: {shell})", "muted"))
        return
    rich = _rich()
    blocks = [Title("Comandos da sessão")]
    if rich:
        blocks += [Title("Exemplos para copiar", level=2), Commands(HELP_EXAMPLES, column=29, fixed=True)]
    for group, commands in COMMAND_GROUPS.items():
        blocks += [Title(group, level=2)] if rich else [Line(""), Line(group)]
        # rich: one fixed column for every group; a longer usage prints alone with its description below
        blocks.append(Commands(tuple(_usage(command) for command in commands), stack=True, fixed=True))
    blocks += [Line(""), Line(_HELP_FOOTER, "muted")]
    emit(*blocks)


def _field(label: str, item, indent: str, rich: bool) -> Field:
    if item is None:
        return Field(label, "indisponível", indent, tone="muted")
    if isinstance(item, (list, dict)):
        return Field(label, "—", indent, tone="muted")
    if rich and isinstance(item, bool):
        return Field(label, _yes(item), indent, tone="ok" if item else "muted")
    return Field(label, _safe(item), indent)


# Portuguese labels for keys of saved records shown by /achados, /estado, /diagnostico and similar views.
_LABELS = {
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

_DOCTOR_VALUES = {"unavailable": "indisponível", "preflight": "conferida antes do envio",
                  "response": "conferida na resposta"}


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
    return _DOCTOR_VALUES.get(value, value) if isinstance(value, str) else value


def _doctor_verdict(report: dict, provider: str, one_shot: bool) -> Note:
    """One line after /diagnostico from what ``doctor()`` already knows: it starts no client and checks no login."""
    if provider == "claude":
        return Note("A API deste checkpoint foi retirada. Escolha /provedor claude-code ou /provedor codex.", "warn")
    destination = DESTINATIONS.get(provider, provider)
    client = (report.get("providers") or {}).get(provider) or {}
    if not client.get("cli_available"):
        return Note(f"Falta: instalar o {destination} e conferir o PATH.", "warn")
    return Note(f"{destination} instalado. Login: confira com {'anaconda login' if one_shot else '/login'}", "info")


def _label(key) -> str:
    return _LABELS.get(key) or _safe(key).replace("_", " ")


def _field_blocks(value, indent: str, rich: bool) -> list:
    if isinstance(value, dict):
        blocks = []
        for key, item in value.items():
            label = _label(key)
            if isinstance(item, (list, dict)) and item:
                blocks.append(Title(label, level=2) if rich and not indent else Line(f"{indent}{label}", "title"))
                blocks += _field_blocks(item, indent + "  ", rich)
            else:
                blocks.append(_field(label, item, indent, rich))
        return blocks
    if isinstance(value, list):
        return [block for item in value for block in _field_blocks(item, indent, rich)]
    return [Item(_safe(value), indent) if rich else Line(f"{indent}• {_safe(value)}")]


def _fields(value, indent="") -> None:
    """Render small structured inspection results as indented terminal text."""
    emit(*_field_blocks(value, indent, _rich()))


def _numbered(line, content) -> Spans:
    """A source line with its number in a muted gutter."""
    bar = "│" if theme.mode().unicode else "|"  # a cp1252 pipe or file gets the ASCII bar, as in rich mode
    return Spans((("muted", f"{line:>5} {bar} "), ("", _safe(content))), hang=8)


_NEXT = {  # rich only: the likely next step after an important command
    "/analisar": "Use /report for details or /lenses auto for a local review.",
    "/escopo": "Ask a question about the selected scope or use /analyze.",
    "/repo": "Use /analyze to inspect the code or /scope PATH to select a folder.",
    "/auditar": "Próximo: /achados para ver as hipóteses ou /exportar para salvar o relatório.",
    "/indexar": "Use /read PATH to open a file. Press Tab to complete its path.",
    "/plano": "Próximo: /privacidade para conferir o lote e /auditar para enviar.",
}
_NEXT_CODEX = {"/plano": "Próximo: /privacidade para conferir o lote; /auditar exige o Claude Code (/provedor claude-code)."}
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
_CLIENT_MISSING = "{client} is not installed. Install it and check with /doctor."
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
_CANCELLED = {"/perguntar": "Question cancelled.", "/login": "Login cancelled.", "/auditar": "Review cancelled.",
              "/analisar": "Analysis cancelled.", "/lentes": "Signal search cancelled.", "/buscar": "Search cancelled.",
              "/indexar": "Indexing cancelled.", "/cobertura": "Coverage check cancelled.",
              "/implementar": "Patch request cancelled.",
              "/aplicar": "Interrupted. Check git status and git diff. The patch may have been partially applied."}

_INSTRUCTION = re.compile(r"(?<=[.?!])\s+(?=(?:Use|Digite|Consulte|Confira|Informe|Escolha|Selecione) )")
_UNKNOWN = re.compile(r"Comando desconhecido\.(?: Você quis dizer (\S+)\?)? Digite /ajuda\.")


def _error_blocks(exc, repo: Path | None = None) -> list:
    """Plain: ``ANACONDA: mensagem``. Rich: ``✗ mensagem`` and the instruction muted on the line below."""
    text = human_error(_safe(exc), console=True, repo=repo, context=ErrorContext.of(exc))
    if isinstance(exc, Cancelled):  # the person said no: information, not a failure
        return [Note(text, "info")]
    if not _rich():
        return [Note(f"ANACONDA: {text}", "error")]
    unknown = _UNKNOWN.fullmatch(text)
    if unknown:
        dot = theme.glyph("dot", theme.mode())
        hint = f" {dot} quis dizer {unknown.group(1)}?" if unknown.group(1) else ""
        return [Note("Comando desconhecido" + hint, "error"), Line("  Digite /ajuda para ver os comandos.", "muted")]
    message, *rest = _INSTRUCTION.split(text, maxsplit=1)
    return [Note(message, "error"), *([Line("  " + rest[0], "muted")] if rest else [])]
