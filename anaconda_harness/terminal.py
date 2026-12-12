"""Interactive, local-first terminal for the existing ANACONDA commands."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext, redirect_stderr
from dataclasses import dataclass, field, replace
from datetime import datetime
import io
from pathlib import Path
import re
import sys
import textwrap
import time

from review_ledger.models import LedgerError

from . import claude_code, cli, cli_views, codex, motion, theme
from .architecture import module_graph
from .claims import claim_graph
from .triage import AstCache
from .commands import (COMMAND_EXAMPLES, COMMAND_GROUPS, COMMANDS, HELP_EXAMPLES, HELP_GROUPS, KEYS_HELP, KEYS_TOPIC,
                       PORTUGUESE_NAMES, command_name, first_steps, parse_command, shown_description,
                       shown_param, unknown_command)
from . import console_ui
from .console_ui import interactive_console
from .conversation import ChatSettings, Conversation, GitScope, SourceContext
from .display import Cancelado, activity, human_error, print_answer, repository_hint, safe_text as _safe
from .inspection import audit_markdown, export_report, history, inspect_report, repository_report, require_finding_directory
from .local_tools import benchmark, benchmark_cases, doctor
from .locking import audit_lock
from .policy import policy_for
from .privacy import display_path, privacy_flags
from .provider_usage import TOTAL_INPUT, token_counts
from .ledger import classes_por_achado
from .reader import read_source
from .reporting import classes_section
from .review import AUDIT_PROVIDERS, DEFAULT_MODELS, DESTINATIONS, SKILLS, provider_capabilities, validate_settings
from .session_state import checkpoint, resume
from .snapshot import _scope, head_kind, inventory, read_inventory, repository_root, repository_state
from .static_rules import RULES
from .theme import Commands, Field, Item, Line, Meter, Note, Spans, Title, emit
from .workflow import next_states, prior_git_blobs, status, transition


def _path_label(path) -> str:
    return _safe(display_path(str(path)))


def _argument(value: str, *, with_line: bool = False) -> str | None:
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
        unquoted = value[1:-1].strip()
        return unquoted + suffix if unquoted else None
    return value


def _read_reference(value: str) -> tuple[str, int | None]:
    path, separator, line = value.rpartition(":")
    if separator and len(path) > 1 and line.isascii() and line.isdecimal():
        if len(line) > len(str(sys.maxsize)) or int(line) > sys.maxsize:
            raise ValueError("Número de linha inválido.")
        return path, int(line)
    return value, None


def _run(args: list[str], *, ast_cache=None) -> dict | None:
    """Use the CLI's validation and services, formatting its JSON for people."""
    values, error = [], io.StringIO()
    with redirect_stderr(error):
        code = cli.main(args, ast_cache=ast_cache, on_json=values.append)
    if code == 130:
        raise KeyboardInterrupt
    if code:
        raise ValueError(error.getvalue().strip().removeprefix("ANACONDA: ") or "O comando falhou.")
    return values[0]


def _rich() -> bool:
    return theme.mode().rich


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


def _when(value) -> str:
    """``12/12 03:46`` in local time for a recorded ISO timestamp (``12/12/2025 03:46`` in another year)."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return _safe(value)
    local = moment.astimezone() if moment.tzinfo else moment
    return local.strftime("%d/%m %H:%M" if local.year == datetime.now().year else "%d/%m/%Y %H:%M")


# Omission reasons recorded by the snapshot and the analysis (keys stay in the JSON; people read these).
_SKIP_REASONS = {
    "privacy": "possível segredo", "secret": "possível segredo", "privacy_path": "caminho com possível segredo",
    "syntax_error": "erro de sintaxe", "review_budget": "limite de tamanho", "prompt_budget": "limite de tamanho do envio",
    "file_size": "arquivo grande demais", "total_size": "limite total de leitura", "file_limit": "limite de arquivos",
    "policy": "bloqueado pela política", "encoding": "codificação de texto não suportada",
    "path_encoding": "nome de arquivo ilegível", "path_length": "caminho longo demais", "invalid_path": "caminho inválido",
    "scope_absent": "pasta ou arquivo ausente do commit",
    "extension": "tipo de arquivo não analisado", "hidden": "arquivo oculto", "binary": "arquivo binário",
    "symlink": "link simbólico", "submodule": "submódulo Git", "other": "tipo especial do Git",
}
_SKIP_WHY = {"privacy": "por conter possível segredo", "secret": "por ter nome de arquivo de segredo",
             "syntax_error": "por erro de sintaxe",
             "review_budget": "pelo limite de tamanho (use /analisar BYTES para ampliar)"}
_ROUTINE_SKIPS = ("extension", "hidden", "binary", "symlink", "submodule", "other")  # expected, not a warning
_LISTED = 5


def _skip_label(reason) -> str:
    return _SKIP_REASONS.get(reason, "outro motivo")


def _listed(paths) -> str:
    shown = ", ".join(_path_label(path) for path in paths[:_LISTED])
    return shown + (f" e mais {len(paths) - _LISTED}" if len(paths) > _LISTED else "")


_SESSION_HINT = re.compile(r"/(lentes auto|auditar|analisar)\b")


def _cli(text: str, one_shot: bool) -> str:
    """A hint for where it is read: session commands in the console, ``anaconda ...`` in a one-shot command."""
    return _SESSION_HINT.sub(r"anaconda \1", text) if one_shot else text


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


def _numbered_fragments(rows) -> list:
    """Rich only: source lines with a muted number gutter; continuations get the ``┆`` marker."""
    m = theme.mode()
    bar, cont = ("│" if m.unicode else "|"), theme.glyph("cont", m)
    out = []
    for number, content in rows:
        for index, part in enumerate(theme.wrap(_safe(content), max(1, m.width - 8), hard=True)):
            gutter = f"{number:>5} {bar}" if index == 0 else f"{'':>5} {cont}"
            out += [("class:muted", gutter + " "), ("", part)] if part else [("class:muted", gutter)]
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


def _show_report(result: dict, data_dir: Path) -> None:
    emit(Title(f"Relatório da análise {_safe(result['audit_id'])}"))
    print(_screen_report(audit_markdown(data_dir, result)))
    labels = classes_por_achado(data_dir, [f["finding_id"] for f in result.get("findings", [])])
    if labels:
        print(_screen_markdown("\n".join(classes_section(result, labels))))


def _show_index(result: dict) -> None:
    blocks = [Title("Índice local"), Field("Commit", _safe(result["commit"])),
              Field("Escopo", _path_label(result["scope"])),
              Field("Arquivos elegíveis", _safe(result["eligible_count"]))]
    blocks += [Item(f"{_path_label(item['path'])} ({_safe(item['bytes'])} bytes)")
               for item in result["files"][:60]]
    if len(result["files"]) > 60:
        blocks.append(Note("Exibindo os primeiros 60. Use Tab em /ler para consultar os demais caminhos.", "info"))
    blocks.append(_omissions(result["skipped"]))
    emit(*blocks)


# Privacy flag rules (keys stay in the JSON; people read these).
_PRIVACY_REASONS = {
    "sensitive_path": "caminho com possível segredo", "private_key_header": "cabeçalho de chave privada",
    "recognized_token": "token de acesso reconhecido", "sensitive_assignment": "atribuição com possível segredo",
    "credential_url": "endereço com usuário e senha", "invalid_configuration": "configuração ilegível (não conferida)",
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


_HELP_FOOTER = ("Use /ajuda COMANDO para consultar a sintaxe, /ajuda investigação para comandos de casos e "
                "/ajuda teclas para atalhos e acessibilidade. Caminhos são relativos à raiz Git.")


def _usage(name: str) -> tuple[str, str]:
    """The Portuguese name first; the English one stays valid and is named after the description."""
    param, description = shown_param(name), shown_description(name)
    if name in PORTUGUESE_NAMES:
        return f"{PORTUGUESE_NAMES[name]} {param}".rstrip(), f"{description} (ou {name})"
    return f"{name} {param}".rstrip(), description


def completion_commands() -> dict[str, str]:
    """Names offered by Tab: each Portuguese name right before the English command it stands for."""
    names = {}
    for name in COMMANDS:
        description = shown_description(name)
        if name in PORTUGUESE_NAMES:
            names[PORTUGUESE_NAMES[name]] = description
        names[name] = description
    return names


def _help(topic: str | None = None) -> None:
    group = HELP_GROUPS.get(topic.casefold()) if topic else None
    if group == KEYS_TOPIC:
        emit(Title(KEYS_TOPIC), *(Line(line) for line in KEYS_HELP))
        return
    names = COMMAND_GROUPS[group] if group else None
    if topic and not group:
        name = command_name(topic)
        if name not in COMMANDS:
            raise unknown_command(name)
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
    "skipped": "Omitidos",
}


_DOCTOR_VALUES = {"unavailable": "indisponível", "preflight": "conferida antes do envio",
                  "response": "conferida na resposta"}


def _doctor_screen(value):
    """A copy of ``doctor()`` with its English status words in Portuguese (the JSON keeps them)."""
    if isinstance(value, dict):
        return {key: _doctor_screen(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_doctor_screen(item) for item in value]
    return _DOCTOR_VALUES.get(value, value) if isinstance(value, str) else value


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
    return Spans((("muted", f"{line:>5} │ "), ("", _safe(content))), hang=8)


_OTHER_LANGUAGES = ("Para investigar Java ou outras linguagens, use /indexar, selecione o arquivo com /escopo "
                    "e faça a pergunta com /perguntar.")


def _analysis_blocks(result: dict, paths_by_reason: dict | None = None, one_shot: bool = False) -> list:
    """Rich /analisar: the summary as fields, the size meter, warnings, the findings, then what was searched."""
    planning = result["planning"]
    spent, budget = planning["spent_bytes"], planning["budget_bytes"]
    blocks = [Title("Análise local"), Field("Achados", len(result["findings"])),
              Field("Arquivos Python", len(result["coverage"]["scanned"])),
              Field("ID da análise", _safe(result["audit_id"])),
              Field("Tamanho analisado", f"{_safe(spent)} bytes (limite {_size(budget)})")]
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
    blocks += _skipped_notes(result, paths_by_reason or {}, one_shot)
    if result.get("omitted_findings"):
        blocks.append(Note(f"Achados omitidos pelo limite do relatório: {result['omitted_findings']}.", "warn"))
    if result["findings"]:
        blocks.append(Title("Achados", note=str(len(result["findings"])), level=2))
        blocks += [Spans((("", "  "), ("warn", f"{_safe(finding['rule_id'])}  "),
                          ("accent", f"{_path_label(finding['path'])}:{finding['line']}  "),
                          ("", _safe(finding["observation"]))), hang=4) for finding in result["findings"]]
    blocks += [Line(""), *_closing(result, one_shot)]
    return blocks


def _search_fragments(found: dict) -> list:
    """Rich /buscar: ``caminho:linha`` in accent, the code below (dedented, broken by cell), then relations."""
    m = theme.mode()
    coverage, arrow = found["coverage"], theme.glyph("prompt", m)
    fragments = theme.render([Title("Busca", note=_safe(found["commit"][:12]))], m)
    shown = 0
    for hit in found["results"]:
        snippet = textwrap.dedent(str(hit["snippet"]).expandtabs(4)).strip("\n")
        fragments += theme.render([Line(""), Spans((("accent", f"{_path_label(hit['path'])}:{hit['start_line']}"),))], m)
        fragments += code_fragments([(line, "") for line in snippet.split("\n")], indent=4)
        relations = [Spans((("muted", "    chamada "),
                            ("", f"{_path_label(relation['source_path'])}:{relation['source_line']}"),
                            ("muted", f" {arrow} "),
                            ("", f"{_path_label(relation['target_path'])}:{relation['target_line']}")), hang=6)
                     for relation in hit["relations"][:2]]
        shown += len(relations)
        fragments += theme.render(relations, m)
    if not found["results"]:
        fragments += theme.render([_none(), Line("  " + _HUNT, "muted")], m)
    fragments += theme.render([Line(""),
                               Field("Arquivos pesquisados", f"{coverage['searchable_files']} de {coverage['eligible_files']}"),
                               Field("Resultados", f"{coverage['returned_results']} de {coverage['candidate_results']}"),
                               Field("Relações confirmadas", coverage["relations"]),
                               Field("Exibidas", shown), Field("Omitidas", coverage["relations"] - shown),
                               Field("Chamadas sem resolução", coverage["unresolved_calls"])], m)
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


_NEXT = {  # rich only: the likely next step after an important command
    "/analisar": ("Próximo: /relatorio para ver o detalhe ou /lentes auto para buscar falhas de segurança "
                  "(sem enviar)."),
    "/escopo": "Próximo: digite uma pergunta sobre este trecho ou use /analisar.",
    "/repo": "Próximo: /analisar para examinar o código ou /escopo para focar uma pasta.",
    "/auditar": "Próximo: /achados para ver as hipóteses ou /exportar para salvar o relatório.",
    "/indexar": "Próximo: /ler CAMINHO para abrir um arquivo (Tab completa o caminho).",
    "/plano": "Próximo: /privacidade para conferir o lote e /auditar para enviar.",
}
_NEXT_CODEX = {"/plano": "Próximo: /privacidade para conferir o lote; /auditar exige o Claude Code (/provedor claude-code)."}
_HUNT = "nada por aqui ainda — /analisar começa a caçada"  # rich only: the last line of an empty state
_EMPTY = {  # rich only: what to do when a list is empty
    "/historico": "  Use /analisar para uma análise local ou /auditar para uma revisão pelo modelo.",
    "/tentativas": "  As tentativas aparecem aqui depois de /auditar ou de uma pergunta ao modelo.",
}
_SEND_PROMPT = "Digite sim para enviar (Enter cancela): "
_CLIENT_MISSING = "O Codex CLI não está instalado. Instale-o e confira com /diagnostico."


def _client_present(provider: str) -> bool:
    """Presence only (PATH lookup): integrity is still checked by the provider before any call."""
    return provider != "codex" or codex.installed_path() is not None


client_present = _client_present  # the suite replaces this hook: CI machines have no Codex
_NOTHING_SENT = "Cancelado. Nada foi enviado."
_CANCELLED = {"/perguntar": "Pergunta cancelada.", "/login": "Login cancelado.", "/auditar": "Auditoria cancelada.",
              "/analisar": "Análise cancelada.", "/implementar": "Pedido de patch cancelado.",
              "/aplicar": "Interrompido. Confira git status e git diff: o patch pode ter sido aplicado em parte."}


@dataclass
class Session:
    repo: Path = field(default_factory=Path.cwd)
    scope: str = "."
    model: str = cli.DEFAULT_MODEL
    budget: int = 32_000
    data_dir: Path = field(default_factory=lambda: Path.cwd() / ".anaconda")
    paths: tuple[str, ...] = ()
    page: dict | None = None
    audit_id: str | None = None
    investigation_id: str | None = None
    blue: bool = False
    provider: str = "codex"
    skill: str | None = None
    lentes: tuple[str, ...] = ()
    use_sources: bool = False
    include_config: bool = False
    slice_line: int | None = None
    ast_cache: AstCache = field(default_factory=AstCache)
    chat: Conversation = field(default_factory=Conversation)
    clear_input_history: Callable[[], None] | None = None
    revisado: str | None = None
    last_ast_usage: dict | None = None
    one_shot: bool = False  # one command from the shell: hints name ``anaconda ...``, not session commands
    commands_run: int = 0
    started: float = field(default_factory=time.monotonic)

    def chat_settings(self) -> ChatSettings:
        return ChatSettings(self.provider, self.model, self.blue, self.skill, self.budget)

    def confirm_sources(self, context: SourceContext | None) -> bool:
        if _rich():
            emit(Field("Destino da conversa", DESTINATIONS[self.provider]), Field("Modelo", _safe(self.model)))
        else:
            print(f"Destino da conversa: {DESTINATIONS[self.provider]} · {_safe(self.model)}")
        if context is None:
            return console_ui.ask("Enviar esta pergunta e o histórico da conversa? " + _SEND_PROMPT).strip().casefold() in {
                "enviar", "sim"}
        revision = context.revision
        if _rich():
            self._show_sources(context)
            return console_ui.ask("Usar estas fontes nas perguntas desta conversa? " + _SEND_PROMPT).strip().casefold() in {
                "enviar", "sim"}
        _show_program(self.blue)
        print(f"Repositório: {_path_label(revision.root)}\nCommit: {revision.commit}\nEscopo: {_path_label(revision.scope)}")
        for path in context.paths:
            role = " (referência)" if path in context.reference_paths else ""
            print(f"  - {_path_label(path)}{role}")
        excerpts = [(path, lines) for path, lines in context.lines_by_path if lines is not None]
        for path, lines in excerpts:
            where = f" em {_path_label(path)}" if len(excerpts) > 1 else ""
            print(f"Linhas da fatia{where}: " + ", ".join(map(str, lines)))
        for path, lines in context.restorable:
            print(f"Imports omitidos por estarem nas dependências, enviados se uma dependência sair, "
                  f"em {_path_label(path)}: " + ", ".join(map(str, lines)))
        if context.may_reduce:
            subset = "parte destas linhas" if excerpts else "parte do arquivo"
            print(f"O limite de tamanho pode reduzir o envio a {subset}.")
        return console_ui.ask("Usar estas fontes nas perguntas desta conversa? " + _SEND_PROMPT).strip().casefold() in {
            "enviar", "sim"}

    def _show_sources(self, context: SourceContext) -> None:
        """Rich confirmation of the Git sources a conversation will use (same facts as the plain text)."""
        revision = context.revision
        blocks = [_program(self.blue), Field("Repositório", _path_label(revision.root)),
                  Field("Commit", _safe(revision.commit)), Field("Escopo", _path_label(revision.scope)),
                  Title("Fontes", note=str(len(context.paths)), level=2)]
        blocks += [Item(_path_label(path) + (" (referência)" if path in context.reference_paths else ""))
                   for path in context.paths]
        excerpts = [(path, lines) for path, lines in context.lines_by_path if lines is not None]
        for path, lines in excerpts:
            where = f" em {_path_label(path)}" if len(excerpts) > 1 else ""
            blocks.append(Field(f"Linhas da fatia{where}", ", ".join(map(str, lines)), indent="  "))
        for path, lines in context.restorable:
            blocks.append(Note(f"Imports omitidos por estarem nas dependências, enviados se uma dependência sair, "
                               f"em {_path_label(path)}: " + ", ".join(map(str, lines)), "info"))
        if context.may_reduce:
            subset = "parte destas linhas" if excerpts else "parte do arquivo"
            blocks.append(Note(f"O limite de tamanho pode reduzir o envio a {subset}.", "warn"))
        emit(*blocks)

    def ask(self, question: str, *, authorized: bool = False):
        if not client_present(self.provider):  # before any confirmation: nothing could be sent anyway
            raise ValueError(_CLIENT_MISSING)
        source = GitScope(self.repo, self.scope, self.data_dir, self.slice_line, self.include_config) if self.use_sources else None
        confirm = (lambda _: True) if authorized else self.confirm_sources
        with motion.Waiting(f"Consultando {self.provider}") as waiting:
            def confirm_paused(context):
                with waiting.paused():
                    return confirm(context)
            result = self.chat.ask(question, self.chat_settings(), source, confirm=confirm_paused, data_dir=self.data_dir)
        if result.get("provider_execution", {}).get("evaluation_status") == "inconclusive":
            emit(Note("Identidade do modelo inconclusiva nesta resposta de conversa.", "warn"))
        print_answer(result["answer"])

    def show_cache(self):
        if _rich():
            emit(*self._cache_blocks())
            return
        context_bytes = self.chat.context.size_bytes if self.chat.context else 0
        history_bytes = sum(len(text.encode("utf-8")) for pair in self.chat.history for text in pair)
        print(f"Limite local do prompt: {self.budget} bytes UTF-8")
        print(f"Contexto Git em memória: {context_bytes} bytes UTF-8")
        base_context = getattr(self.chat.context, "base_context", None)
        if base_context is not None:
            base_bytes = base_context.size_bytes
            print(f"Recorte-base Git em memória: {base_bytes} bytes UTF-8 (separado do contexto máximo preparado)")
        print(f"Texto do histórico em memória: {history_bytes} bytes UTF-8")
        print(f"Contextos Git preparados: {self.chat.builds} · Reutilizações: {self.chat.hits}")
        print(f"Entradas no cache de AST da sessão: {len(self.ast_cache.entries)}/{self.ast_cache.capacity}")
        if self.last_ast_usage:
            print(f"ASTs na última análise local: preparadas {self.last_ast_usage['ast_parses']} · "
                  f"reutilizadas {self.last_ast_usage['ast_cache_hits']}")
        size = self.chat.last_prompt_bytes
        latest = f"{size} bytes UTF-8" if size is not None else "não informado"
        print(f"Último prompt: {latest}")
        elapsed = self.chat.last_elapsed_ms
        print(f"Duração local em ms na última resposta: {elapsed if elapsed is not None else 'não informado'}")
        usage = {key: value for key, value in (self.chat.last_usage or {}).items() if type(value) is int and value >= 0}
        provider = self.chat.last_provider or self.provider
        claude = provider == "claude-code"
        input_label = "Tokens de entrada sem cache" if claude else "Tokens de entrada"
        for keys, label in ((("input_tokens",), input_label),
                            (("output_tokens",), "Tokens de saída"),
                            (("cached_input_tokens",), "Tokens lidos do cache"),
                            (("cache_creation_input_tokens", "cache_write_input_tokens"), "Tokens gravados no cache")):
            value = next((usage[key] for key in keys if key in usage), "não informado")
            print(f"{label} na última resposta: {value}")
        if claude:
            source = self.chat.last_usage_source
            total = token_counts(usage, provider)[TOTAL_INPUT] if source == "result" else None
            value = total if total is not None else "não informado"
            print(f"Tokens de entrada total na última resposta: {value}")
            if source == "assistant_message":
                print("Uso parcial informado pela mensagem do assistente.")
        elif provider == "codex" and "input_tokens" in usage:
            print("A entrada do Codex já inclui as leituras do cache.")

    def _cache_blocks(self) -> list:
        """Rich /cache: the same numbers as the plain report, as fields under two headings."""
        def value(item, unit=""):
            return Field(*item, tone="muted") if item[1] == "não informado" else Field(item[0], f"{item[1]}{unit}")

        utf8 = " bytes UTF-8"
        blocks = [Title("Cache da sessão"), Field("Limite do prompt", f"{self.budget}{utf8}"),
                  Field("Contexto Git", f"{self.chat.context.size_bytes if self.chat.context else 0}{utf8}")]
        base_context = getattr(self.chat.context, "base_context", None)
        if base_context is not None:
            blocks.append(Field("Recorte-base Git", f"{base_context.size_bytes}{utf8} (fora do contexto máximo)"))
        history_bytes = sum(len(text.encode("utf-8")) for pair in self.chat.history for text in pair)
        blocks += [Field("Histórico", f"{history_bytes}{utf8}"), Field("Contextos preparados", self.chat.builds),
                   Field("Reutilizações", self.chat.hits),
                   Field("Cache de AST", f"{len(self.ast_cache.entries)}/{self.ast_cache.capacity} entradas")]
        if self.last_ast_usage:
            blocks.append(Field("ASTs na última análise", f"preparadas {self.last_ast_usage['ast_parses']} · "
                                                         f"reutilizadas {self.last_ast_usage['ast_cache_hits']}"))
        blocks.append(Title("Última resposta", level=2))
        size, elapsed = self.chat.last_prompt_bytes, self.chat.last_elapsed_ms
        blocks += [value(("Prompt", "não informado" if size is None else size), utf8),
                   value(("Duração local", "não informado" if elapsed is None else elapsed), " ms")]
        usage = {key: value_ for key, value_ in (self.chat.last_usage or {}).items()
                 if type(value_) is int and value_ >= 0}
        provider = self.chat.last_provider or self.provider
        claude = provider == "claude-code"
        blocks.append(Title("Tokens da última resposta", level=2))
        for keys, label in ((("input_tokens",), "Entrada sem cache" if claude else "Entrada"),
                            (("output_tokens",), "Saída"), (("cached_input_tokens",), "Lidos do cache"),
                            (("cache_creation_input_tokens", "cache_write_input_tokens"), "Gravados no cache")):
            blocks.append(value((label, next((usage[key] for key in keys if key in usage), "não informado"))))
        if claude:
            source = self.chat.last_usage_source
            total = token_counts(usage, provider)[TOTAL_INPUT] if source == "result" else None
            blocks.append(value(("Entrada total", "não informado" if total is None else total)))
            if source == "assistant_message":
                blocks.append(Note("Uso parcial informado pela mensagem do assistente.", "info"))
        elif provider == "codex" and "input_tokens" in usage:
            blocks.append(Note("A entrada do Codex já inclui as leituras do cache.", "info"))
        return blocks

    def run_cli(self, args: list[str]) -> dict | None:
        return _run([*args, *(["--include-config"] if self.include_config else []), f"--ledger-dir={self.data_dir}"])

    def review_options(self, *, use_case: bool = True) -> list[str]:
        options = [f"--provider={self.provider}", f"--model={self.model}", f"--budget-tokens={self.budget}"]
        if self.skill:
            options.append(f"--skill={self.skill}")
        options.extend(f"--lente={lente}" for lente in self.lentes)
        if self.blue:
            options.append("--blue")
        if use_case and self.investigation_id:
            options.append(f"--case-id={self.investigation_id}")
        return options

    def clear_navigation(self):
        self.paths = ()
        self.page = None
        self.slice_line = None
        self.ast_cache = AstCache()

    def read_page(self, path: str, previous=None):
        self.page = None
        requested_line = None
        if previous:
            start = previous["next_line"]
        else:
            path, requested_line = _read_reference(path)
            start = requested_line if requested_line is not None else 1
        result = read_source(self.repo, self.scope, path, self.data_dir, start=start, include_config=self.include_config)
        if previous and previous["commit"] != result["commit"]:
            emit(Note("O commit mudou. Use /ler CAMINHO para recomeçar a leitura.", "warn"))
            return
        if requested_line is not None and not result["withheld"] and start > result["total_lines"]:
            raise ValueError("A linha solicitada ultrapassa o fim do arquivo.")
        rich = _rich()
        if rich:
            emit(Title(_path_label(result["path"]), note=f"{result['commit'][:12]} · {result['total_lines']} linhas"))
        else:
            emit(Line(""), Spans((("accent", _path_label(result["path"])),
                                  ("muted", f"  ·  {result['commit'][:12]}  ·  {result['total_lines']} linhas"))))
        if result["withheld"]:
            emit(Note("Arquivo ocultado pela verificação de privacidade.", "warn"))
            _fields(result["flags"])
            return
        if rich:
            theme.emit_fragments(_numbered_fragments(enumerate(result["lines"], start)))
        else:
            emit(*(_numbered(line, content) for line, content in enumerate(result["lines"], start)))
        if result["next_line"] is not None:
            self.page = result
            emit(Line(f"/mais continua na linha {result['next_line']}.", "muted"))

    def view(self, command):
        flags = {"/indexar": "--index", "/cobertura": "--index",
                 "/privacidade": "--privacy", "/politica": "--policy"}
        options = [f"--repo={self.repo}", f"--scope={self.scope}"]
        if command == "/privacidade":
            options.extend(self.review_options())
        result = self.run_cli([*options, flags[command], "--authorized"])
        if result is None:
            if command in {"/indexar", "/cobertura"}:
                self.paths = ()
            return
        if command in {"/indexar", "/cobertura"}:
            self.paths = tuple(entry["path"] for entry in result["files"])
        if command == "/cobertura":
            old = prior_git_blobs(self.data_dir, result["repository"], self.paths)
            same = changed = legacy = 0
            for item in result["files"]:
                path = item["path"]
                if path in old:
                    if old[path] is None:
                        legacy += 1
                    elif old[path] == item["oid"]:
                        same += 1
                    else:
                        changed += 1
            emit(Title(f"Cobertura de envio em {_safe(result['commit'][:12])}"))
            if _rich():
                emit(Field("Elegíveis", len(self.paths)), Field("Mesmo conteúdo", same),
                     Field("Alterados", changed, tone="warn" if changed else ""),
                     Field("Sem envio registrado", len(self.paths) - len(old)),
                     Field("Sem versão do arquivo", legacy))
            else:
                print(f"Elegíveis: {len(self.paths)}   Mesmo conteúdo: {same}   Alterados: {changed}")
                print(f"Sem envio registrado: {len(self.paths) - len(old)}   Sem versão do arquivo: {legacy}")
        else:
            {"/indexar": _show_index, "/politica": _show_policy,
             "/privacidade": _show_privacy}[command](result)

    def audit(self, command, argument, *, authorized: bool = False):
        args = [f"--repo={self.repo}", f"--scope={self.scope}", "--authorized",
                *self.review_options(use_case=command != "/comparar")]
        if command == "/plano":
            result = self.run_cli([*args, "--plan"])
            if result is not None:
                _show_plan(result)
                self._plan_secrets(args)
        elif command == "/comparar":
            result = self.run_cli([*args, f"--compare={argument}"])
            if result is not None:
                _fields(result)
        else:
            if self.provider == "codex":
                codex.require_identity_transport()
            preview = self.run_cli([*args, "--privacy"])
            if preview is None:
                return
            blocks = [Line(""), Field("Destino", DESTINATIONS[self.provider]), Field("Modelo", _safe(self.model)),
                      Field("Repositório", _path_label(self.repo)), Field("Histórico local", _path_label(self.data_dir)),
                      _program(self.blue)]
            if self.skill:
                blocks.append(Field("Foco", self.skill))
            if self.lentes:
                blocks.append(Field("Lentes", ", ".join(self.lentes)))
            emit(*blocks)
            _show_privacy(preview)
            if not preview["allowed_to_send"]:
                raise ValueError("Lote bloqueado. Confira a seleção, /politica e /privacidade.")
            if not authorized and console_ui.ask(_SEND_PROMPT).strip().casefold() not in {"enviar", "sim"}:
                raise Cancelado(_NOTHING_SENT)
            with motion.Waiting(f"Auditando com {self.provider}"):
                result = self.run_cli([*args, f"--expect-selection={preview['selection_id']}"])
            if result is not None:
                self.audit_id = result.get("audit_id")
                _show_report(result, self.data_dir)

    def _plan_secrets(self, args: list[str]) -> None:
        """After /plano: name the planned files a possible secret would block (the local /privacidade check)."""
        try:
            preview = self.run_cli([*args, "--privacy"])
        except (LedgerError, ValueError, OSError, RuntimeError):
            return  # the plan is already on screen; /privacidade reports the reason
        preview = preview or {}
        selected = set(preview.get("selected", ()))  # not the synthetic focus text the preview also checks
        paths = list(dict.fromkeys(_safe(flag["path"]) for flag in preview.get("flags", [])
                                   if flag["path"] in selected))
        if paths:
            emit(Note(f"{_count(len(paths), 'arquivo', 'arquivos')} com possível segredo "
                      f"{'bloqueia' if len(paths) == 1 else 'bloqueiam'} o envio: {', '.join(paths)}.", "warn"))

    def configure_review(self, command, arg):
        previous = self.chat_settings()
        if command == "/provedor":
            if arg:
                provider = arg.casefold()
                if provider not in DEFAULT_MODELS:
                    raise ValueError("Escolha um provedor: " + ", ".join(DEFAULT_MODELS) + ".")
                if provider != self.provider:
                    self.provider, self.model, self.blue = provider, DEFAULT_MODELS[provider], False
                    self.chat.approved = False
            if _rich():
                blocks = [Field("Destino", DESTINATIONS[self.provider]), Field("Modelo", _safe(self.model))]
            else:
                blocks = [Field("Destino", f"{DESTINATIONS[self.provider]} · Modelo: {_safe(self.model)}")]
            capabilities = provider_capabilities(self.provider)
            for key, label in (("conversation", "Conversa"), ("formal_audit", "Revisão pelo modelo")):
                capability = capabilities[key]
                supported = capability["supported"]
                blocks.append(Field(label, f"{'disponível' if supported else 'indisponível'}. {capability['reason']}",
                                    tone="ok" if supported else "warn"))
            emit(*blocks)
        elif command == "/modelo":
            validate_settings(self.provider, arg, self.blue, self.skill)
            self.model = arg
            emit(Note(f"Modelo selecionado: {_safe(self.model)}", "ok"))
        elif command == "/skill":
            if arg:
                skill = None if arg.casefold() == "off" else arg.casefold()
                validate_settings(self.provider, self.model, self.blue, skill)
                self.skill = skill
            elif _rich():  # the same layout as anaconda --skills
                emit(Title("Focos de revisão", note="use /skill FOCO"), Commands(tuple(SKILLS.items()), column=24))
            else:
                emit(*(Spans((("", "  "), ("accent", name), ("muted", " · "), ("", description)), hang=4)
                       for name, description in SKILLS.items()))
            emit(Field("Foco da revisão", self.skill or "geral"))
        elif command == "/daybreak":
            mode = (arg or "status").casefold()
            if mode not in {"on", "off", "status"}:
                raise ValueError("Use /daybreak [on|off|status].")
            if mode != "status":
                validate_settings(self.provider, self.model, mode == "on", self.skill)
                self.blue = mode == "on"
            _show_program(self.blue)
        elif command == "/orcamento":
            if arg:
                if not re.fullmatch(r"[0-9]{1,19}", arg) or int(arg) >= 2**63:
                    raise ValueError("Informe um orçamento inteiro não negativo compatível com o checkpoint.")
                self.budget = int(arg)
            emit(Field("Limite de tamanho do envio", f"{_size(self.budget)} ({self.budget} bytes UTF-8)."))
        if command != "/provedor" and self.chat_settings() != previous:
            self.chat.clear()

    def local_analysis(self, command, arg):
        args = [f"--repo={self.repo}", "--authorized", f"--ledger-dir={self.data_dir}"]
        if self.include_config:
            args.append("--include-config")
        if command == "/fatiar":
            if arg.casefold() == "off":
                self.slice_line = None
                self.chat.clear()
                emit(Note("Fatiamento desativado.", "ok"))
                return
            if not arg.isascii() or not arg.isdecimal() or len(arg) > 12:
                raise ValueError("Use /fatiar LINHA ou /fatiar off em um arquivo Python ou Java.")
            result = _run([*args, f"--scope={self.scope}", f"--slice={arg}"])
            if result is not None:
                self.slice_line, self.use_sources = int(arg), True
                self.chat.clear()
                if _rich():
                    emit(Title(_path_label(result["path"]), note=result["commit"][:12]))
                    theme.emit_fragments(_numbered_fragments((row["line"], row["text"]) for row in result["lines"]))
                else:
                    emit(Spans((("accent", _path_label(result["path"])), ("muted", f" · {result['commit'][:12]}"))),
                         *(_numbered(row["line"], row["text"]) for row in result["lines"]))
            return
        scope = self.scope
        if arg is not None and arg.isascii() and arg.isdecimal():
            if len(arg) > 18:
                raise ValueError("Orçamento de análise inválido.")
            args.append(f"--review-bytes={arg}")
        elif arg is not None:
            scope = _scope(arg.replace("\\", "/"))
            if self.scope != "." and scope != self.scope and not scope.startswith(self.scope + "/"):
                raise ValueError("O caminho está fora do escopo selecionado. Consulte /escopo.")
        if scope == "." and self.scope == ".":
            scope = self.repo.resolve().relative_to(repository_root(self.repo)).as_posix()
        if self.investigation_id:
            args.append(f"--case-id={self.investigation_id}")
        activity(f"Analisando {display_path(scope)} no commit local…")
        result = _run([*args, f"--scope={scope}", "--analyze"], ast_cache=self.ast_cache)
        if result is not None:
            self.audit_id = result["audit_id"]
            self.last_ast_usage = result["resource_usage"]
            paths_by_reason = self._skipped_paths(result, scope)
            if _rich():
                emit(*_analysis_blocks(result, paths_by_reason, self.one_shot))
                return
            findings, scanned = len(result["findings"]), len(result["coverage"]["scanned"])
            summary = (f"{_count(findings, 'achado', 'achados')} das regras locais em "
                       f"{_count(scanned, 'arquivo Python', 'arquivos Python')}.")
            blocks = [Spans((("title", summary),)), Spans((("", "ID da análise: "), ("accent", self.audit_id)))]
            empty = _nothing_analyzed(result)
            blocks += ([empty] if empty is not None else []) + _skipped_notes(result, paths_by_reason, self.one_shot)
            if result.get("omitted_findings"):
                blocks.append(Note(f"Achados omitidos pelo limite do relatório: {result['omitted_findings']}.", "warn"))
            planning = result["planning"]
            blocks.append(Line(f"Tamanho analisado: {_safe(planning['spent_bytes'])} bytes "
                               f"(limite {_size(planning['budget_bytes'])})"))
            metrics = result["cyclomatic_complexity"]
            if metrics["functions"]:
                peak = metrics["functions"][0]
                blocks.append(Line(f"Complexidade ciclomática em {_count(metrics['total'], 'função', 'funções')}. "
                                   f"Máxima de {peak['complexity']} em {_path_label(peak['path'])}:{peak['line']} "
                                   f"({_safe(peak['name'])})."))
            blocks += [Spans((("warn", f"{finding['rule_id']}  "),
                              ("accent", f"{_path_label(finding['path'])}:{finding['line']}  "),
                              ("", _safe(finding["observation"]))), hang=2)
                       for finding in result["findings"]]
            blocks += _closing(result, self.one_shot)
            emit(*blocks)

    def _skipped_paths(self, result: dict, scope: str) -> dict:
        """Name the files /analisar left out for a secret or a syntax error (the report keeps only counts)."""
        if not {"privacy", "syntax_error"} & set(result["coverage"].get("skipped", {})):
            return {}
        try:
            root = repository_root(self.repo)
            authorized = self.repo
            if self.investigation_id:  # the same directory the CLI authorizes for a case
                from .investigations import audit_context
                case = audit_context(self.data_dir, self.repo, self.investigation_id)
                authorized = root / case["authorized_directory"]
            index = inventory(authorized, scope, permits=policy_for(self.data_dir, root).includes,
                              include_config=self.include_config)
            if index.commit != result.get("commit"):
                return {}
            scanned = set(result["coverage"]["scanned"])
            files = read_inventory(index, [path for path in index.entries
                                           if path.casefold().endswith(".py") and path not in scanned]).files
        except (LedgerError, ValueError, OSError):
            return {}  # the counts are still shown
        found: dict[str, list[str]] = {}
        for path, source in files.items():
            if privacy_flags({path: source}):
                found.setdefault("privacy", []).append(path)
            elif self.ast_cache.parse(index.entries[path].oid, source)[0] is None:  # the analysis already parsed it
                found.setdefault("syntax_error", []).append(path)
        return found

    def inspect_saved(self, command, arg):
        root = repository_root(self.repo)
        if command in {"/estado", "/decidir"}:
            if command == "/decidir":
                parts = arg.split(maxsplit=2)
                if len(parts) != 3:
                    raise ValueError("Use /decidir ID_DO_ACHADO ESTADO NOTA.")
                note = _argument(parts[2])
                if not note:
                    raise ValueError("Informe uma justificativa para a decisão.")
                require_finding_directory(self.data_dir, root, parts[0], directory=self.repo)
                decision = transition(self.data_dir, parts[0], parts[1].upper(), note, repository=root)
            else:
                require_finding_directory(self.data_dir, root, arg, directory=self.repo)
                decision = status(self.data_dir, arg, repository=root)
            _fields(decision)
            emit(Field("Próximos estados", ", ".join(next_states(decision["state"]))))
        elif command == "/historico":
            rows = history(self.data_dir, root, directory=self.repo, include_selection=True)
            if not rows:
                emit(Note("Nenhuma auditoria encontrada para este repositório.", "info"),
                     *([Line(_EMPTY["/historico"], "muted")] if _rich() else []))
            blocks = []
            for row in rows:
                selection = {"partial": "parcial", "selected_scope": "escopo selecionado"}.get(
                    row["selection_status"], "não informada")
                blocks.append(Spans((("accent", f"{_safe(row['audit_id'])}  "), ("muted", f"{_when(row['started_at'])}  "),
                                     ("", f"{_path_label(row['scope'])}  {_safe(row['model'])}  "),
                                     ("warn" if row["selection_status"] == "partial" else "muted",
                                      f"seleção: {selection}")), hang=2))
            if rows and _rich():
                blocks.append(Line("o rastro termina aqui — /analisar continua", "muted"))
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
                result = export_report(self.data_dir, root, audit_id, Path(dest).expanduser(), directory=self.repo)
            except FileExistsError:
                raise ValueError("O arquivo já existe. Use /exportar ID_DA_ANÁLISE OUTRO_ARQUIVO.md.") from None
            emit(Note(f"Relatório exportado: {_path_label(result['path'])}", "ok"))
        else:
            report = inspect_report(self.data_dir, root, arg, command[1:], directory=self.repo)
            empty = command == "/findings" and not report.get("findings")
            _fields({key: value for key, value in report.items() if key != "kind" and not (empty and key == "findings")})
            if empty:
                emit(Note("Nenhum achado nesta análise.", "info"), *([Line("  " + _HUNT, "muted")] if _rich() else []))
            self.audit_id = arg

    def execute(self, line: str):
        """Run one line. Ctrl+C cancels the running command, never the session."""
        parsed = parse_command(line)
        if line.strip() and (parsed is None or parsed[0] != "/sair"):
            self.commands_run += 1
        try:
            if parsed is None:
                if line.strip():
                    self.ask(line.strip())
                return None
            result = self.execute_command(*parsed)
            following = (_NEXT_CODEX if self.provider == "codex" else {}).get(parsed[0], _NEXT.get(parsed[0]))
            if result is not False and _rich() and following:
                emit(Line(following, "muted"))
            return result
        except KeyboardInterrupt:
            emit(Note(_CANCELLED.get(parsed[0] if parsed else "/perguntar", "Comando cancelado."), "warn"))
            return None

    def execute_command(self, command: str, value: str, *, authorized: bool = False):
        param, _ = COMMANDS[command]
        if value and not param:
            raise ValueError(f"{command} não recebe argumentos. Veja /ajuda ou use /perguntar TEXTO.")
        if command == "/perguntar" and value:
            self.ask(value, authorized=authorized)
            return
        arg = _argument(value, with_line=command == "/ler")
        if not arg and param and (value or not param.startswith("[")):
            if command == "/estado":
                raise ValueError("Use /estado ID_DO_ACHADO (veja /achados).")
            raise ValueError(f"Use {command} {shown_param(command)}.")
        if param.startswith("[AUDIT_ID") and not arg:
            arg = self.audit_id
            if not arg:
                name = PORTUGUESE_NAMES.get(command, command)
                if self.scope != "." and not self.investigation_id:  # /escopo forgets another scope's analysis
                    raise ValueError(f"Ainda não há análise para o escopo {_path_label(self.scope)}. Rode /analisar "
                                     f"ou use {name} ID (veja /historico).")
                raise ValueError(f"Use {name} ID_DA_ANÁLISE. Consulte os IDs em /historico.")
        if command == "/sair":
            if _rich():
                minutes = int((time.monotonic() - self.started) // 60)
                theme.emit_fragments(motion.farewell(theme.mode(), self.commands_run, minutes))
            else:
                emit(Line("Até logo.", "muted"))
            return False
        if command == "/ajuda":
            _help(arg)
        elif command == "/update":
            from .updater import update_package
            update_package()
            return False
        elif command == "/login":
            login_args = arg.casefold().split() if arg else []
            if login_args in (["entrar"], ["codex", "entrar"]):
                emit(Note("Iniciando autenticação do Codex pelo cliente oficial.", "info"))
                codex.login_chatgpt()
                emit(Note("Login local do Codex confirmado pelo ChatGPT.", "ok"))
            elif login_args not in ([], ["codex"], ["claude-code"]):
                raise ValueError("Use /login [codex|claude-code], /login entrar ou /login codex entrar.")
            elif (login_args[0] if login_args else self.provider) == "claude-code":
                emit(Title("Claude Code", note="claude auth status", lead=False) if _rich()
                     else Line("Claude Code · claude auth status"))
                _fields(claude_code.authentication_status())
                emit(Line("Para entrar no Claude Code, use claude auth login no terminal.", "muted"))
            elif codex.logged_in():
                emit(Note("Login local do Codex confirmado pelo ChatGPT.", "ok"),
                     Line("Para iniciar o login, use /login entrar ou anaconda codex login.", "muted"))
            else:
                raise ValueError("O Codex CLI não confirmou um login local pelo ChatGPT. "
                                 "Use /login entrar ou anaconda codex login para entrar.")
        elif command == "/tentativas":
            result = self.run_cli([f"--attempts={arg}"] if arg else ["--attempts"])
            if result is not None:
                if result["attempts"]:
                    _fields(result["attempts"])
                else:
                    emit(Note("Nenhuma tentativa encontrada no histórico local.", "info"),
                         *([Line(_EMPTY["/tentativas"], "muted")] if _rich() else []))
        elif command in {"/casos", "/caso", "/caso-criar", "/caso-evento", "/caso-retomar", "/caso-vincular", "/caso-exportar"}:
            from .investigation_ui import handle_case
            mutating = command in {"/caso-evento", "/caso-retomar", "/caso-vincular"}
            with audit_lock(self.data_dir) if mutating else nullcontext():
                handle_case(self, command, arg, authorized=authorized, show=_fields, path_label=_path_label)
        elif command in {"/lentes", "/investigar", "/classificar"}:
            from .lens_ui import handle_classify, handle_investigate, handle_lenses
            if command == "/lentes":
                handle_lenses(self, arg)
            elif command == "/investigar":
                handle_investigate(self, arg, authorized=authorized)
            else:
                handle_classify(self, arg)
        elif command in {"/implementar", "/aplicar", "/descartar", "/patches"}:
            from .patch_ui import handle_patch
            handle_patch(self, command, arg, authorized=authorized)
        elif command == "/cache":
            self.show_cache()
        elif command == "/limpar":
            self.chat = Conversation()
            self.ast_cache = AstCache()
            self.last_ast_usage = None
            if self.clear_input_history:
                self.clear_input_history()
            emit(Note("Histórico do modelo e cache de contexto descartados.", "ok"))
        elif command == "/config":
            if arg and arg.casefold() not in {"on", "off"}:
                raise ValueError("Use /config [on|off].")
            if arg and self.include_config != (arg.casefold() == "on"):
                self.include_config = arg.casefold() == "on"
                self.chat.clear()
                self.clear_navigation()
            emit(Field("Configurações explícitas", f"{'ativas' if self.include_config else 'desativadas'}.",
                       tone="ok" if self.include_config else "muted"))
        elif command == "/contexto":
            if arg:
                if arg.casefold() not in {"on", "off"}:
                    raise ValueError("Use /contexto [on|off].")
                enabled = arg.casefold() == "on"
                if enabled != self.use_sources:
                    self.chat.clear()
                    self.use_sources = enabled
            emit(Field("Fontes Git na conversa", f"{'ativas' if self.use_sources else 'desativadas'}.",
                       tone="ok" if self.use_sources else "muted"))
        elif command == "/repo":
            self.select_repository(Path(arg))
            emit(Note(f"Repositório selecionado: {_path_label(self.repo)}", "ok"))
            if (hint := repository_hint(self.repo, console=True)) is not None:  # no commit yet: say how
                emit(Note(hint, "warn"))
            else:
                emit(Line("  Próximo passo: /analisar, /escopo PASTA ou digite uma pergunta.", "muted"))
        elif command == "/escopo":
            scope = _scope(arg.replace("\\", "/"))
            try:
                root = repository_root(self.repo)
            except ValueError:
                raise ValueError(repository_hint(self.repo, console=True)
                                 or "Não foi possível abrir o repositório Git indicado.") from None
            else:
                if not (root / scope).is_relative_to(self.repo.resolve()):
                    raise ValueError("O escopo ultrapassa o diretório indicado em --repo.")
                if head_kind(root, scope) is None:  # absent paths have no type to name
                    raise ValueError(f"O caminho {_path_label(scope)} não existe no último commit. "
                                     "Use /indexar para ver os arquivos.")
            if self.scope != scope or not self.use_sources:
                self.chat.clear()
            if self.scope != scope:
                self.investigation_id = None
            self.scope = scope
            if not self.investigation_id:
                self.audit_id = None
                self.clear_navigation()
            self.use_sources = True
            emit(Note(f"Escopo selecionado: {_path_label(self.scope)}", "ok"))
        elif command in {"/provedor", "/modelo", "/daybreak", "/skill", "/orcamento"}:
            self.configure_review(command, arg)
        elif command == "/ler":
            self.read_page(arg)
        elif command == "/mais":
            if self.page:
                self.read_page(self.page["path"], self.page)
            else:
                emit(Note("Nenhuma página seguinte. Use /ler CAMINHO.", "info"))
        elif command in {"/indexar", "/privacidade", "/politica", "/cobertura"}:
            self.view(command)
        elif command == "/buscar":
            found = self.run_cli([f"--repo={self.repo}", f"--scope={self.scope}", "--authorized", f"--search={arg}"])
            if _rich():
                theme.emit_fragments(_search_fragments(found))
                return
            coverage = found["coverage"]
            blocks = [Line(f"Commit {found['commit'][:12]} · {coverage['searchable_files']}/{coverage['eligible_files']} "
                           f"arquivos pesquisados · {coverage['returned_results']}/{coverage['candidate_results']} "
                           "resultados", "muted")]
            shown = 0
            for hit in found["results"]:
                blocks.append(Spans((("accent", f"{_path_label(hit['path'])}:{hit['start_line']}"),
                                     ("", f"  {_safe(hit['snippet'])}")), hang=2))
                for relation in hit["relations"][:2]:
                    blocks.append(Line(f"  chamada {_path_label(relation['source_path'])}:{relation['source_line']} -> "
                                       f"{_path_label(relation['target_path'])}:{relation['target_line']}", "muted"))
                    shown += 1
            blocks.append(Line(f"Relações confirmadas: {coverage['relations']} · Exibidas: {shown} · "
                               f"Omitidas: {coverage['relations'] - shown} · "
                               f"Chamadas sem resolução: {coverage['unresolved_calls']}", "muted"))
            emit(*blocks)
        elif command in {"/plano", "/auditar", "/comparar"}:
            self.audit(command, arg, authorized=authorized)
        elif command in {"/analisar", "/fatiar"}:
            self.local_analysis(command, arg)
        elif command in {"/regras", "/ochiai", "/minimizar"}:
            args = {"/regras": ["--rules"], "/ochiai": [f"--ochiai={arg}"], "/minimizar": [f"--minimize={arg}"]}
            result = self.run_cli(args[command])
            if result is not None and command == "/regras":
                emit(*cli_views.rules_blocks(result["rules"]))
            elif result is not None:
                _fields(result)
        elif command in {"/vinculos", "/vincular", "/integridade"}:
            audit_id = self.audit_id if command == "/vincular" else arg
            if not audit_id:
                raise ValueError("Selecione primeiro a análise com /vinculos ID_DA_ANÁLISE.")
            root = repository_root(self.repo)
            repository_report(self.data_dir, root, audit_id, directory=self.repo)
            graph = claim_graph(self.data_dir, audit_id, Path(arg) if command == "/vincular" else None,
                                repository=root)
            self.audit_id = audit_id
            _fields(graph["report_integrity"] if command == "/integridade" else graph)
        elif command == "/arquitetura":
            graph = module_graph(self.repo, self.scope, self.data_dir)
            if _rich():
                _show_architecture(graph)
            else:
                print(f"\nArquitetura · {_path_label(graph['scope'])} · {_safe(graph['commit'][:12])}")
                for directory in graph["directories"]:
                    print(f"  {_path_label(directory['path'])}  ({directory['direct_files']} arquivos diretos)")
                print("Dependências Python")
                for edge in graph["edges"]:
                    print(f"  {_safe(edge['source'])} → {_safe(edge['target'])}")
                print("Componentes em ordem de dependência")
                _fields(graph["topology"]["dependency_order"])
                print("Dependências circulares")
                _fields(graph["topology"]["cycles"])
            coverage = dict(graph["coverage"])
            coverage["skipped"] = ({_skip_label(reason): number for reason, number in coverage["skipped"].items()}
                                   or "nenhum") if "skipped" in coverage else "nenhum"
            limitations = [_safe(text).replace("constam em skipped", "constam em Omitidos") for text in graph["limitations"]]
            _fields({"coverage": coverage, "limitations": limitations})
        elif command == "/checkpoint":
            stored = checkpoint(self.data_dir, self.repo, self.scope, self.model, self.budget,
                                audit_id=self.audit_id, blue=self.blue, provider=self.provider, skill=self.skill,
                                slice_line=self.slice_line, use_sources=self.use_sources, include_config=self.include_config,
                                investigation_id=self.investigation_id, page=self.page)
            emit(Note(f"Checkpoint salvo · {_path_label(stored['scope'])} · {_safe(stored['commit'][:12])}", "ok"))
        elif command == "/retomar":
            saved = resume(self.data_dir, self.repo)
            self.investigation_id = saved.get("investigation_id")
            self.scope, self.model, self.budget = saved["scope"], saved["model"], saved["budget_tokens"]
            self.audit_id = saved["audit_id"]
            self.provider, self.blue, self.skill = saved["provider"], saved["blue"], saved["skill"]
            if self.provider == "claude":
                emit(Note("O checkpoint guarda a antiga API. Escolha /provedor claude-code ou /provedor codex antes de "
                          "enviar.", "warn"))
            self.clear_navigation()
            self.page = saved.get("page")
            self.slice_line = saved.get("slice_line")
            self.use_sources = saved["use_sources"]
            self.include_config = saved.get("include_config", False)
            self.chat.clear()
            emit(Note(f"Sessão retomada · {_path_label(self.scope)} · {_safe(self.model)} · limite de tamanho {self.budget} "
                      "bytes UTF-8", "ok"))
            if self.page:
                emit(Line(f"Use /mais para continuar na linha {self.page['next_line']}.", "muted"))
            if self.investigation_id:
                print(f"Caso: {_safe(self.investigation_id)} · status: {_safe(saved['investigation_status'])} · "
                      f"desatualizado: {'sim' if saved['investigation_stale'] else 'não'}")
                if saved["investigation_stale"]:
                    reasons = saved["investigation_stale_reasons"]
                    changed = [label for key, label in (("commit", "commit"), ("policy", "política")) if key in reasons]
                    emit(Note(f"Divergência de {' e '.join(changed)}. Confira /caso antes de usar a ação anterior.",
                              "warn"))
                elif saved["investigation_status"] == "completed":
                    print(f"Motivo da conclusão: {_safe(saved['investigation_completion_reason'] or 'Não registrado.')}")
                elif saved["investigation_status"] in {"active", "paused"}:
                    print(f"Hipótese: {_safe(saved['investigation_hypothesis'] or 'Não registrada.')}")
                    print(f"Próxima ação: {_safe(saved['investigation_next_action'] or 'Não registrada.')}")
            if self.slice_line is not None:
                print(f"Fatia de contexto na linha {self.slice_line}.")
            print(f"Destino: {DESTINATIONS[self.provider]} · Foco: {self.skill or 'geral'}")
            _show_program(self.blue)
            if saved["stale"]:
                emit(Note("O HEAD mudou desde o checkpoint. A próxima leitura usará o commit atual.", "warn"))
        elif command == "/doctor":
            _fields(_doctor_screen(doctor()))
        elif command == "/benchmark":
            _fields(benchmark(Path(arg)) if arg else benchmark_cases())
        elif command == "/relatorio":
            report = repository_report(self.data_dir, repository_root(self.repo), arg, directory=self.repo)
            _show_report(report, self.data_dir)
            self.audit_id = arg
        else:
            self.inspect_saved(command, arg)

    def select_repository(self, path: Path, scope: str | None = None) -> None:
        candidate = path.expanduser().resolve()
        if not candidate.is_dir():
            raise ValueError("O diretório do repositório não existe.")
        try:
            root = repository_root(candidate)
        except ValueError as exc:
            raise ValueError(repository_hint(candidate, console=True)
                             or "Não foi possível abrir o repositório Git indicado.") from exc
        subdir = candidate.relative_to(root).as_posix()
        target = scope if scope is not None else (self.scope if candidate == self.repo else subdir)
        if scope is None and target == ".":
            target = subdir
        if not (root / target).is_relative_to(candidate):
            raise ValueError("O escopo ultrapassa o diretório indicado em --repo.")
        if (self.repo, self.scope) != (candidate, target):
            self.repo, self.scope, self.audit_id = candidate, target, None
            self.investigation_id = None
            self.clear_navigation()
            self.chat.clear()
        elif not self.use_sources:
            self.chat.clear()
        self.use_sources = True


_INSTRUCTION = re.compile(r"(?<=[.?!])\s+(?=(?:Use|Digite|Consulte|Confira|Informe|Escolha|Selecione) )")
_UNKNOWN = re.compile(r"Comando desconhecido\.(?: Você quis dizer (\S+)\?)? Digite /ajuda\.")


def _error_blocks(exc, repo: Path | None = None) -> list:
    """Plain: ``ANACONDA: mensagem``. Rich: ``✗ mensagem`` and the instruction muted on the line below."""
    text = human_error(_safe(exc), console=True, repo=repo)
    if isinstance(exc, Cancelado):  # the person said no: information, not a failure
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


def session(*, data_dir: Path | None = None, provider: str = "codex", model: str = cli.DEFAULT_MODEL,
            blue: bool = False, skill: str | None = None, budget: int = 32_000, scope: str | None = None,
            repo: Path | None = None, command: tuple[str, str] | None = None, keep_open: bool = False,
            authorized: bool = False, include_config: bool = False, case_id: str | None = None,
            revisado: str | None = None) -> int:
    """Run the same command dispatcher for the interactive bar and script input."""
    state = Session(data_dir=(data_dir or Path(".anaconda")).absolute(), provider=provider, model=model,
                    blue=blue, skill=skill, budget=budget, include_config=include_config, revisado=revisado)
    if scope is not None:
        scope = _scope(scope.replace("\\", "/"))
    if repo is not None:
        state.select_repository(repo, scope)
    elif scope is not None:
        state.scope, state.use_sources = scope, True
    if (repo is not None and scope is None and case_id is None and command
            and command[0] == "/caso-retomar" and command[1]):
        case_id = _argument(command[1])
    if case_id is not None:
        from .investigation_ui import select_case
        if command and command[0] == "/caso-retomar" and command[1] and _argument(command[1]) != case_id:
            raise ValueError("O ID de /caso-retomar difere de --case-id.")
        select_case(state, case_id, adopt_scope=scope is None)
    # Windows text pipelines can have a legacy encoding without box-drawing characters.
    if isinstance(sys.stdout, io.TextIOWrapper) and not sys.stdout.isatty():
        sys.stdout.reconfigure(errors="backslashreplace")
    if command is not None:
        state.one_shot = not keep_open
        try:
            finished = state.execute_command(*command, authorized=authorized) is False
        except EOFError:
            raise ValueError("Entrada encerrada antes da confirmação. Envio cancelado.") from None
        if authorized:
            state.chat.approved = False
        if not keep_open and command[0] == "/retomar" and state.page:
            print("Acrescente --console ao comando retomar para manter a sessão aberta.")
        if finished or not keep_open:
            return 0
    console = interactive_console(completion_commands())
    if console:
        state.clear_input_history = console.clear_history
        console.welcome(state.repo, state.scope, state.model, provider=state.provider)
    else:
        print("ANACONDA · Revisão defensiva")
        for name, purpose in first_steps(state.provider):
            print(f"  {name:<18} {purpose}")
        print(f"Repositório: {_path_label(state.repo)}\nEscopo: {_path_label(state.scope)}\nModelo: {_safe(state.model)}")
    welcome_state = repository_state(state.repo)
    if welcome_state == "none":
        emit(Note("Sem repositório Git nesta pasta — use /repo CAMINHO", "warn"))
    elif welcome_state == "empty":
        emit(Note("O repositório ainda não tem commits — rode git add . e git commit -m inicial", "warn"))
    with console_ui.active(console):  # confirmations read through the console (Ctrl+C cancels them)
        try:
            while True:
                line = (console.read(state.repo, state.scope, state.model, paths=state.paths,
                                     provider=state.provider, sources=state.use_sources, blue=state.blue)
                        if console else input("\nanaconda> "))
                try:
                    if state.execute(line) is False:
                        return 0
                    if console:
                        console.mark_error(False)
                except (LedgerError, ValueError, OSError, RuntimeError) as exc:
                    emit(*_error_blocks(exc, state.repo))
                    if console:
                        console.mark_error(not isinstance(exc, Cancelado))
        except EOFError:
            emit(Line("\nSessão encerrada.", "muted"))
            return 0
        except KeyboardInterrupt:
            emit(Line("\nSessão interrompida.", "muted"))
            return 130
