"""Handle commands after parsing and argument normalization."""
from __future__ import annotations

import re
import time
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from . import claude_code, cli_views, codex, motion, terminal_history, theme
from .architecture import module_graph
from .claims import claim_graph
from .commands import COMMANDS, PORTUGUESE_NAMES, SOURCE_PATH_COMMANDS, shown_param
from .conversation import Conversation, MAX_PAIRS
from .display import repository_hint, safe_text as _safe
from .inspection import repository_report
from .local_tools import benchmark, benchmark_cases
from .locking import audit_lock
from .review import DESTINATIONS, validate_settings
from .session_state import checkpoint, resume
from .snapshot import repository_root
from .theme import Field, Line, Note, Spans, Title, emit
from .reader import LookupCache
from .triage import AstCache

from .terminal_reports import (
    _by_path, _search_fragments, _search_hint, _search_location, _search_scope_hint, _short_audit, _show_architecture,
    _show_program, _show_report, _skip_label, _unresolved_label,
)
from .terminal_views import (
    _CONFIG_NOTE, _EMPTY, _argument, _count, _fields, _help, _path_label, _rich,
    _working, restart_chat,
)

if TYPE_CHECKING:
    from .terminal import Session


def _login(session: Session, arg):
    login_args = arg.casefold().split() if arg else []
    if not login_args:
        validate_settings(session.provider, session.model, session.blue, session.skill)
    if login_args in (["entrar"], ["codex", "entrar"], ["dispositivo"], ["codex", "dispositivo"]):
        if login_args[-1] == "dispositivo":
            codex.login_chatgpt(device=True)
        else:
            emit(Note("Iniciando autenticação do Codex pelo cliente oficial.", "info"))
            codex.login_chatgpt()
        emit(Note("Login local do Codex confirmado pelo ChatGPT.", "ok"))
    elif login_args not in ([], ["codex"], ["claude-code"]):
        raise ValueError(f"Use {'anaconda login' if session.one_shot else '/login'} {shown_param('/login')}.")
    elif (login_args[0] if login_args else session.provider) == "claude-code":
        emit(Title("Claude Code", note="claude auth status", lead=False) if _rich()
             else Line("Claude Code · claude auth status"))
        _fields(claude_code.authentication_status())
        emit(Line("Para entrar no Claude Code, use claude auth login no terminal.", "muted"))
    elif codex.logged_in():
        emit(Note("Login local do Codex confirmado pelo ChatGPT.", "ok"),
             Line("Para iniciar o login, use /login entrar ou anaconda codex login.", "muted"))
    else:
        browser = "anaconda codex login" if session.one_shot else "/login entrar"
        device = "anaconda login dispositivo" if session.one_shot else "/login dispositivo"
        raise ValueError("O Codex CLI não confirmou um login local pelo ChatGPT. "
                         f"Use {browser} para entrar pelo navegador. Em um terminal remoto, use {device}.")


def _configure_files(session: Session, arg):
    if arg and arg.casefold() not in {"on", "off"}:
        raise ValueError("Use /config [on|off].")
    if arg and session.include_config != (arg.casefold() == "on"):
        session.include_config = arg.casefold() == "on"
        restart_chat(session.chat)
        session.clear_navigation()
    state = f"{'ativas' if session.include_config else 'desativadas'}."
    if _rich():  # a Note: the long label would push the value to a line of its own
        emit(Note(f"Configurações explícitas: {state}", "ok" if session.include_config else "info"),
             Line(_CONFIG_NOTE, "muted"))
    else:
        emit(Field("Configurações explícitas", state))


def _configure_sources(session: Session, arg):
    if arg:
        if arg.casefold() not in {"on", "off"}:
            raise ValueError("Use /contexto [on|off].")
        enabled = arg.casefold() == "on"
        if enabled != session.use_sources:
            restart_chat(session.chat)
            session.use_sources = enabled
    emit(Field("Fontes Git na conversa", f"{'ativas' if session.use_sources else 'desativadas'}.",
               tone="ok" if session.use_sources else "muted"))


def _search(session: Session, arg):
    with _working("Buscando no commit local"):
        found = session.run_cli([f"--repo={session.repo}", f"--scope={session.scope}", "--authorized", f"--search={arg}"])
    if _rich():
        theme.emit_fragments(_search_fragments(found, arg, session.one_shot))
        return
    coverage = found["coverage"]
    files = _count(coverage["eligible_files"], "arquivo pesquisado", "arquivos pesquisados")
    results = _count(coverage["candidate_results"], "resultado", "resultados")
    blocks = [Line(f"Commit {found['commit'][:12]} · {coverage['searchable_files']}/{files} · "
                   f"{coverage['returned_results']}/{results}", "muted")]
    shown = 0
    for hit in _by_path(found["results"]):
        blocks.append(Spans((("accent", _search_location(hit)),
                             ("", f"  {_safe(hit['snippet'])}")), hang=2))
        for relation in hit["relations"][:2]:
            blocks.append(Line(f"  chamada {_path_label(relation['source_path'])}:{relation['source_line']} -> "
                               f"{_path_label(relation['target_path'])}:{relation['target_line']}", "muted"))
            shown += 1
    if any(hit.get("snippet_truncated") for hit in found["results"]):
        blocks.append(_search_hint(session.one_shot))
    if hint := _search_scope_hint(coverage, session.one_shot):
        blocks.append(hint)
    if "matched_functions" in coverage:
        blocks.append(Line(f"Matching functions: {coverage['matched_functions']}", "muted"))
    blocks.append(Line(f"Relações confirmadas: {coverage['relations']} · Exibidas: {shown} · "
                       f"Omitidas: {coverage['relations'] - shown} · "
                       f"{_unresolved_label(found)}: {coverage['unresolved_calls']}", "muted"))
    emit(*blocks)


def _architecture(session: Session):
    graph = module_graph(session.repo, session.scope, session.data_dir)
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


def _checkpoint(session: Session, command, arg):
    objective = None
    if arg:
        if arg.casefold() == "sem-objetivo":
            objective = ""
        else:
            action, *rest = arg.split(maxsplit=1)
            if action.casefold() != "objetivo" or not rest:
                raise ValueError(f"Use /checkpoint {shown_param(command)}.")
            objective = rest[0]
    stored = checkpoint(session.data_dir, session.repo, session.scope, session.model, session.budget,
                        audit_id=session.audit_id, blue=session.blue, provider=session.provider, skill=session.skill,
                        slice_line=session.slice_line, use_sources=session.use_sources, include_config=session.include_config,
                        investigation_id=session.investigation_id, page=session.page, objective=objective)
    emit(Note(f"Checkpoint salvo · {_path_label(stored['scope'])} · {_safe(stored['commit'][:12])}", "ok"))
    if objective is not None:
        emit(Note("Objetivo salvo apenas neste perfil local." if objective else "Objetivo local removido.", "ok"))


def _resume(session: Session):
    saved = resume(session.data_dir, session.repo)
    session.investigation_id = saved.get("investigation_id")
    session.scope, session.model, session.budget = saved["scope"], saved["model"], saved["budget_tokens"]
    session.audit_id = saved["audit_id"]
    session.provider, session.blue, session.skill = saved["provider"], saved["blue"], saved["skill"]
    if session.provider == "claude":
        emit(Note("O checkpoint guarda a antiga API. Escolha /provedor claude-code ou /provedor codex antes de "
                  "enviar.", "warn"))
    session.clear_navigation()
    session.page = saved.get("page")
    session.slice_line = saved.get("slice_line")
    session.use_sources = saved["use_sources"]
    session.include_config = saved.get("include_config", False)
    restart_chat(session.chat)
    session.identity_warned = False
    emit(Note(f"Sessão retomada · {_path_label(session.scope)} · {_safe(session.model)} · limite de tamanho {session.budget} "
              "bytes UTF-8", "ok"))
    if saved.get("objective"):
        emit(Field("Objetivo local", _safe(saved["objective"])))
    if session.page:
        emit(Line(f"Use /mais para continuar na linha {session.page['next_line']}.", "muted"))
    if session.investigation_id:
        from .investigation_ui import status_label
        print(f"Caso: {_safe(session.investigation_id)} · situação: {status_label(saved['investigation_status'])} · "
              f"desatualizado: {'sim' if saved['investigation_stale'] else 'não'}")
        if saved["investigation_stale"]:
            reasons = saved["investigation_stale_reasons"]
            changed = [label for key, label in (("commit", "commit"), ("policy", "política")) if key in reasons]
            emit(Note(f"Divergência de {' e '.join(changed)}. Confira /caso antes de usar a ação anterior.",
                      "warn"))
        elif saved["investigation_status"] == "completed":
            print(f"Motivo da conclusão: {_safe(saved['investigation_completion_reason'] or 'Não registrado.')}")
        elif saved["investigation_status"] in {"active", "paused"}:
            print(f"Hipótese: {_safe(saved['investigation_hypothesis'] or 'não registrada')}")
            print(f"Próxima ação: {_safe(saved['investigation_next_action'] or 'não registrada')}")
    if session.slice_line is not None:
        print(f"Fatia de contexto na linha {session.slice_line}.")
    print(f"Destino: {DESTINATIONS[session.provider]} · Foco: {session.skill or 'geral'}")
    _show_program(session.blue)
    if saved["stale"]:
        emit(Note("O HEAD mudou desde o checkpoint. A próxima leitura usará o commit atual.", "warn"))


def execute_command(session: Session, command: str, value: str, *, authorized: bool = False):
    param, _ = COMMANDS[command]
    if command == "/orcamento" and value:
        action, *rest = value.split(maxsplit=1)
        action = action.casefold()
        if action in {"prever", "tokens"}:
            if not rest:
                raise ValueError(f"Use /orcamento {action} TEXTO.")
            session.preview_prompt(rest[0], include_tokens=action == "tokens")
            return
    if command == "/limpar" and value:
        if session.one_shot:
            raise ValueError("Use /limpar manter N dentro da sessão interativa.")
        match = re.fullmatch(r"manter\s+(0|[1-9][0-9]*)", value.strip(), re.I)
        if not match or len(match[1]) > len(str(MAX_PAIRS)) or int(match[1]) > MAX_PAIRS:
            raise ValueError(f"Use /limpar manter N com N de 0 a {MAX_PAIRS}.")
        history = session.chat.history
        before = len(history)
        del history[:max(0, before - int(match[1]))]
        emit(Note(f"Turnos mantidos: {len(history)} de {before}. Contexto preservado.", "ok"))
        return
    if command == "/checkpoint":
        param = shown_param(command)
    if value and not param:
        raise ValueError(f"{command} não recebe argumentos. Veja /ajuda ou use /perguntar TEXTO.")
    if command == "/perguntar" and value:
        session.ask(value, authorized=authorized)
        return
    # A patch request is free text. Its opening quote may be part of a code example.
    arg = value if command == "/implementar" else _argument(
        value, with_line=command in {"/ler", "/fatiar"}, preserve_spaces=command in SOURCE_PATH_COMMANDS)
    if not arg and param and (value or not param.startswith("[")):
        if command == "/estado":
            raise ValueError("Use /estado ID_DO_ACHADO (veja /achados).")
        raise ValueError(f"Use {command} {shown_param(command)}.")
    if arg and param.lstrip("[").startswith("AUDIT_ID"):
        arg = terminal_history.resolve_audit_argument(session, arg)
    if param.startswith("[AUDIT_ID") and not arg:
        arg = session.audit_id
        # A new console session reuses the last analysis; a one-shot command keeps its error (and exit code).
        if not arg and command in {"/findings", "/relatorio"} and not session.investigation_id and not session.one_shot:
            arg = terminal_history.latest_audit(session)
            if arg:
                emit(Line(f"usando a última análise ({_short_audit(arg)})", "muted"))
        if not arg:
            name = PORTUGUESE_NAMES.get(command, command)
            if session.scope != "." and not session.investigation_id:  # /escopo forgets another scope's analysis
                raise ValueError(f"Ainda não há análise para o escopo {_path_label(session.scope)}. Rode /analisar "
                                 f"ou use {name} ID (veja /historico).")
            if session.one_shot:
                raise ValueError(f"Use anaconda {name[1:]} ID_DA_ANÁLISE — veja anaconda historico.")
            raise ValueError(f"Use {name} ID_DA_ANÁLISE. Consulte os IDs em /historico.")
    if command == "/sair":
        if _rich():
            minutes = int((time.monotonic() - session.started) // 60)
            theme.emit_fragments(motion.farewell(theme.mode(), session.commands_run, minutes))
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
        _login(session, arg)
    elif command == "/tentativas":
        result = session.run_cli([f"--attempts={arg}"] if arg else ["--attempts"])
        if result is not None:
            if result["attempts"]:
                _fields(result["attempts"])
            else:
                emit(Note("Nenhuma tentativa encontrada no histórico local.", "info"),
                     *([Line(_EMPTY["/tentativas"], "muted")] if _rich() else []))
    elif command in {"/casos", "/caso", "/caso-criar", "/caso-evento", "/caso-retomar", "/caso-vincular", "/caso-exportar"}:
        from .investigation_ui import handle_case
        mutating = command in {"/caso-evento", "/caso-retomar", "/caso-vincular"}
        with audit_lock(session.data_dir) if mutating else nullcontext():
            handle_case(session, command, arg, authorized=authorized, show=_fields, path_label=_path_label)
    elif command in {"/lentes", "/investigar", "/classificar"}:
        from .lens_ui import handle_classify, handle_investigate, handle_lenses
        if command == "/lentes":
            handle_lenses(session, arg)
        elif command == "/investigar":
            handle_investigate(session, arg, authorized=authorized)
        else:
            handle_classify(session, arg)
    elif command in {"/implementar", "/aplicar", "/descartar", "/patches"}:
        from .patch_ui import handle_patch
        handle_patch(session, command, arg, authorized=authorized)
    elif command == "/cache":
        session.show_cache()
    elif command == "/limpar":
        session.chat = Conversation()
        session.identity_warned = False  # a new conversation: the full warning again
        session.ast_cache = AstCache()
        session.lookup_cache = LookupCache()
        session.last_ast_usage = None
        if session.clear_input_history:
            session.clear_input_history()
        emit(Note("Histórico do modelo e cache de contexto descartados.", "ok"))
    elif command == "/config":
        _configure_files(session, arg)
    elif command == "/contexto":
        _configure_sources(session, arg)
    elif command == "/repo":
        session.select_repository(Path(arg))
        emit(Note(f"Repositório selecionado: {_path_label(session.repo)}", "ok"))
        if (hint := repository_hint(session.repo, console=True)) is not None:  # no commit yet: say how
            emit(Note(hint, "warn"))
        elif not _rich():  # rich mode shows its own "Próximo:" after the command
            emit(Line("  Próximo passo: /analisar, /escopo PASTA ou digite uma pergunta.", "muted"))
    elif command == "/escopo":
        session.apply_scope(session.checked_scope(arg))
    elif command in {"/provedor", "/modelo", "/daybreak", "/skill", "/orcamento"}:
        session.configure_review(command, arg)
    elif command == "/ler":
        session.read_page(arg)
    elif command == "/mais":
        if session.page:
            session.read_page(session.page["path"], session.page)
        else:
            emit(Note("Nenhuma página seguinte. Use /ler CAMINHO.", "info"))
    elif command in {"/indexar", "/privacidade", "/politica", "/cobertura"}:
        session.view(command)
    elif command == "/buscar":
        _search(session, arg)
    elif command in {"/plano", "/auditar", "/comparar"}:
        session.audit(command, arg, authorized=authorized)
    elif command in {"/analisar", "/fatiar"}:
        session.local_analysis(command, arg)
    elif command in {"/regras", "/ochiai", "/minimizar"}:
        args = {"/regras": ["--rules"], "/ochiai": [f"--ochiai={arg}"], "/minimizar": [f"--minimize={arg}"]}
        result = session.run_cli(args[command])
        if result is not None and command == "/regras":
            emit(*cli_views.rules_blocks(result["rules"]))
        elif result is not None:
            _fields(result)
    elif command in {"/vinculos", "/vincular", "/integridade"}:
        audit_id = session.audit_id if command == "/vincular" else arg
        if not audit_id:
            raise ValueError("Selecione primeiro a análise com /vinculos ID_DA_ANÁLISE.")
        root = repository_root(session.repo)
        repository_report(session.data_dir, root, audit_id, directory=session.repo)
        graph = claim_graph(session.data_dir, audit_id, Path(arg) if command == "/vincular" else None,
                            repository=root)
        session.audit_id = audit_id
        _fields(graph["report_integrity"] if command == "/integridade" else graph)
    elif command == "/arquitetura":
        _architecture(session)
    elif command == "/checkpoint":
        _checkpoint(session, command, arg)
    elif command == "/retomar":
        _resume(session)
    elif command == "/doctor":
        session.show_diagnostics()
    elif command == "/benchmark":
        _fields(benchmark(Path(arg)) if arg else benchmark_cases())
    elif command == "/relatorio":
        report = repository_report(session.data_dir, repository_root(session.repo), arg, directory=session.repo)
        _show_report(report, session.data_dir, session.one_shot)
        session.audit_id = arg
    else:
        session.inspect_saved(command, arg)
