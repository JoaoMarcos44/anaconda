"""Handle commands after parsing and argument normalization."""
from __future__ import annotations

import re
import time
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from review_ledger.models import LedgerError

from . import claude_code, cli_views, codex, git_cache, motion, prompt_privacy, retry_line, shell_hints, terminal_history, theme
from .project_graph import module_graph
from .claims import claim_graph
from .commands import COMMANDS, ENGLISH_HELP, SOURCE_PATH_COMMANDS, command_name, shown_english_help, shown_param
from .conversation import Conversation, MAX_PAIRS
from .display import Cancelled, repository_hint, safe_text as _safe
from .i18n import ENVIRONMENT, choose, language, say, tr, usage, word
from .inspection import repository_report
from .integrity import LOCAL_METHODS
from .languages import filter_argument
from .ledger import recent_attempts
from .ledger_patches import patches
from .local_tools import _read_json, benchmark, benchmark_cases
from .locking import audit_lock
from .path_spelling import from_root
from .review import DESTINATIONS, validate_settings
from .session_state import checkpoint, resume
from .snapshot import repository_context, repository_revision, repository_root
from .theme import Field, Line, Note, Spans, Title, emit
from .reader import LookupCache
from .static_rules import catalog
from .triage import AstCache
from .validation import minimize, ochiai

from .terminal_reports import (
    _batch_lines, _by_path, _more_results, _search_fragments, _search_function_hint, _search_hint, _search_location, _search_scope_hint, _snippet,
    _short_audit, _show_benchmark, _show_minimum, _show_program, _show_report, _skip_label,
    _unresolved_label,
)
from .terminal_views import (
    _cancelled, _CONFIG_NOTE, _EMPTY, _argument, _count, _error_blocks, _fields, _help, _path_label, _rich, _scope_field,
    _working, restart_chat,
)

if TYPE_CHECKING:
    from .terminal import Session


def initial_command(state: Session, command: tuple[str, str], console, *, authorized: bool) -> bool | None:
    """Return whether to exit, or None when the interactive console handled a failed first command."""
    reader = nullcontext()
    interactive = False
    if not state.one_shot:
        from . import console_ui
        # TERM=dumb disables the visual editor, but the operator still has a prompt.
        interactive = console is not None or console_ui.interactive_terminal()
        reader = console_ui.active(console)
    try:
        with reader:
            with shell_hints.active(state.one_shot and command[0] not in {"/ajuda", "/skill"}):  # these two teach the console
                if command[0] in {"_development", "_action"}:
                    return state.execute(command[1], interactive=interactive) is False
                with git_cache.during(state.git_cache):
                    return state.execute_command(*command, authorized=authorized) is False
    except EOFError:
        if command[0] == "/cofre":
            raise ValueError("Vault input closed.") from None
        raise ValueError("Input closed before confirmation. Nothing was sent.") from None
    except (LedgerError, ValueError, OSError, RuntimeError, KeyboardInterrupt) as exc:
        if not interactive:
            raise
        _initial_failure(state, command, console, exc)
    finally:
        state.reviewed = None  # --yes-i-reviewed applies only to the initial /testar or /aplicar.
        if authorized:
            state.chat.approved = False
    return None


def _initial_failure(session: Session, command: tuple[str, str], console, exc: BaseException) -> None:
    """Let the live console retry a cancelled first request through the same consent gates."""
    name, value = command
    if isinstance(exc, KeyboardInterrupt):
        emit(Note(_cancelled(name, exc) or "Command cancelled.", "warn"))
    else:
        emit(*_error_blocks(exc, session.repo))
        if console is not None:
            console.mark_error(not isinstance(exc, Cancelled))
    if isinstance(exc, prompt_privacy.SensitivePrompt):
        return
    # The shell dispatches these directly, bypassing Session.execute's retry buffer.
    # Keep the explicit verb, never --authorized or --yes-i-reviewed.
    if name in {"/perguntar", "/auditar", "/implementar", "/testar", "/aplicar"} or command == ("/privado", ""):
        line = f"{usage(name)} {value}".rstrip()
        if not prompt_privacy.sensitive_entry(line):
            session.failed_line = line
    if console is not None and session.failed_line:
        console.bring_back(session.failed_line)


def _codex_login_ready(session: Session, *, kept_effort: bool = False) -> None:
    recovered_effort = session.recover_codex_login_effort()
    if session.one_shot:
        choose, listing = "anaconda effort", "anaconda --console models"
    else:
        choose, listing = usage("/effort"), usage("/models")
    emit(Note("Codex confirmed the local ChatGPT login.", "ok"))
    if not session.one_shot and session.provider != "codex":
        emit(Line("Switch to Codex with /provider codex.", "muted"))
    emit(Line(f"Use {choose} to choose a model and reasoning level, or {listing} to browse models.", "muted"))
    if (kept_effort or recovered_effort) and session.effort == "persistent":
        from .model_ui import effort_blocks
        emit(*effort_blocks(session.effort))
    if retry_line.is_login(session.failed_line):
        session.failed_line = ""  # A confirmed login resolves every spelling of the same command.
    elif session.failed_line and not prompt_privacy.sensitive_entry(session.failed_line):
        emit(Line(tr("Type try again to repeat: ") + retry_line.shown(session.failed_line), "muted", data=True))


def _login(session: Session, arg):
    login_args = arg.casefold().split() if arg else []
    if not login_args:
        validate_settings(session.provider, session.model, session.blue, session.skill)
    if login_args in (["entrar"], ["codex", "entrar"], ["dispositivo"], ["codex", "dispositivo"]):
        provider, model, effort = session.provider, session.model, session.effort
        session.clear_model_catalog()
        session.effort = None
        confirmed = False
        try:
            if login_args[-1] == "dispositivo":
                codex.login_chatgpt(device=True)
            else:
                emit(Note("Starting sign-in through the official Codex client.", "info"))
                codex.login_chatgpt()
            confirmed = True
        finally:
            if not confirmed:
                session.failed_codex_login(provider, model, effort)
        restored = provider == "codex" and (session.provider, session.model) == (provider, model) and session.effort is None
        if restored:
            session.effort = effort
        _codex_login_ready(session, kept_effort=restored)
    elif login_args not in ([], ["codex"], ["claude-code"]):
        raise ValueError(f"Use {'anaconda login' if session.one_shot else '/login'} {ENGLISH_HELP['/login'][0]}.")
    elif (login_args[0] if login_args else session.provider) == "claude-code":
        emit(Title("Claude Code", note="claude auth status", lead=False) if _rich()
             else Line("Claude Code · claude auth status"))
        _fields(claude_code.authentication_status())
        emit(Line("To sign in to Claude Code, run claude auth login in your shell.", "muted"))
    else:
        provider, model, effort = session.provider, session.model, session.effort
        confirmed = False
        try:
            confirmed = codex.logged_in()
        finally:
            if not confirmed:
                session.failed_codex_login(provider, model, effort)
        if confirmed:
            _codex_login_ready(session)
            emit(Line("To start sign-in, use /login sign-in or anaconda codex login.", "muted"))
            return
        browser = "anaconda codex login" if session.one_shot else "/login sign-in"
        device = "anaconda login device" if session.one_shot else "/login device"
        raise ValueError("Codex could not confirm a local ChatGPT login. "
                         f"Use {browser} to sign in through a browser. In a remote terminal, use {device}.")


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


def _configure_language(arg, *, one_shot: bool = False):
    if arg:
        choose(arg.casefold())
    blocks = [Field("Interface language", "português" if language() == "pt" else "English"),
              Line("The model answers in the language of your question.", "muted")]
    if arg and arg.casefold() != "auto":
        setting = f"{ENVIRONMENT}={arg.casefold()}"
        blocks.append(Line(f"This applies only to this command. To keep it, set {setting} in your system." if one_shot else
                           f"This applies to this session. To keep it, set {setting} in your system.", "muted"))
    emit(*blocks)


def _show_place(session: Session, command: str) -> None:
    """Where the session is, for /repo and /escopo without a path."""
    root, state = repository_context(session.repo)
    hint = "Use /repo PATH." if command == "/repo" else "Use /scope PATH."
    if state != "repo":
        emit(Note(repository_hint(session.repo, console=True) or "This folder is not a Git repository.", "warn"),
             Line("Use /repo PATH, or type “List local repositories”." if _rich() else hint, "muted"))
        return
    if _rich():
        hint = ("Use /repo PATH to change it, or type “List local repositories”." if command == "/repo" else
                "Use /scope PATH to choose a folder or a file, or /scope . for the whole repository.")
    emit(Field("Repository", _path_label(root), data=True, hard=True), Field("Commit", repository_revision(root)[1][:12]),
         _scope_field(session.scope),
         Field("Git sources in chat", "on" if session.use_sources else "off", tone="ok" if session.use_sources else "muted"),
         Line(hint, "muted"))


def _configure_sources(session: Session, arg):
    if arg:
        if arg.casefold() not in {"on", "off"}:
            raise ValueError("Use /context [on|off].")
        enabled = arg.casefold() == "on"
        session.sources_declined = not enabled
        if enabled != session.use_sources:
            restart_chat(session.chat, english=True)
            session.use_sources = enabled
    emit(Field("Git sources in chat", "on" if session.use_sources else "off",
               tone="ok" if session.use_sources else "muted"))


def _search(session: Session, arg, page=1, commit=None):
    search = arg
    filters, arg = filter_argument(arg)
    if not arg:
        raise ValueError("Enter a search query after the language filter.")
    location = session.lookup_repository()
    with _working("Searching the local commit"):
        found = session.repository_action("search", repo=location, scope=session.lookup_scope(location), query=arg,
                                          page=page, **filters)
    session.page = session.search_page = None
    if commit not in {None, found["commit"]}:
        emit(Note("The commit changed. Repeat /search to see its results.", "warn"))
        return
    if found["coverage"].get("omitted_results", 0) > found["coverage"].get("results_before", 0):
        session.search_page = search, page + 1, found["commit"]
    if found.get("uses"):
        from .name_uses import blocks
        emit(*blocks(found["uses"], found["commit"]))
        return
    names_hint = _english_search(session, found, location, arg, filters)
    if _rich():
        theme.emit_fragments(_search_fragments(found, arg, session.one_shot))
        emit(*names_hint)
        return
    coverage = found["coverage"]
    files = _count(coverage["eligible_files"], "file searched", "files searched")
    results = _count(coverage["candidate_results"], "result", "results")
    blocks = [Line(f"Commit {found['commit'][:12]} · {coverage['searchable_files']}/{files} · "
                   f"{coverage['returned_results']}/{results}", "muted")]
    blocks += _batch_lines(coverage)
    shown = 0
    for hit in _by_path(found["results"]):
        blocks.append(Spans((("accent", _search_location(hit)),
                             ("", f"  {_safe(_snippet(hit))}")), hang=2))
        for relation in hit["relations"][:2]:
            blocks.append(Line(f"  call {_path_label(relation['source_path'])}:{relation['source_line']} -> "
                               f"{_path_label(relation['target_path'])}:{relation['target_line']}", "muted"))
            shown += 1
    if any(hit.get("snippet_truncated") for hit in found["results"]):
        blocks.append(_search_hint(session.one_shot))
    blocks += _more_results(found, session.one_shot)
    if hint := _search_scope_hint(coverage, session.one_shot):
        blocks.append(hint)
    if function_hint := _search_function_hint(found, arg, session.one_shot):
        blocks.append(function_hint)
    if found.get("direction") == "imports":
        emit(*blocks, Field("Imports", coverage["matched_imports"]))
        return
    if found.get("direction") == "defs":
        emit(*blocks, Field("Definitions", coverage.get("matched_declarations", coverage["matched_functions"])))
        return
    if "matched_functions" in coverage:
        blocks.append(Line(f"Matching functions: {coverage['matched_functions']}", "muted"))
    blocks += names_hint
    blocks.append(Line(f"Confirmed relations: {coverage['relations']} · Shown: {shown} · "
                       f"Omitted: {coverage['relations'] - shown} · "
                       f"{_unresolved_label(found)}: {coverage['unresolved_calls']}", "muted"))
    emit(*blocks)


def _english_search(session: Session, found: dict, location, query: str, filters: dict) -> list:
    """When nothing has the words in Portuguese or Spanish, the same search with the usual names in English."""
    from .word_ranking import in_english
    if found["results"] or found.get("direction") or not (names := in_english(query)):
        return []
    try:
        other = session.repository_action("search", repo=location, scope=session.lookup_scope(location), query=names, **filters)
    except ValueError:
        return []
    if not other["results"]:
        return []
    number = _count(other["coverage"]["candidate_results"], "result", "results")
    return [Line(f"With the names in English there are {number}: anaconda search {names}" if session.one_shot
                 else f"With the names in English there are {number}: /search {names}", "muted")]


def _only_the_scope(session: Session):
    """Without this, a file that others import looks unused when the scope is only that file."""
    if session.scope != "." and (session.repo.resolve() != (repository_root(session.repo) / session.scope).resolve()):
        emit(Note(f"O mapa cobre só o escopo {_path_label(session.scope)}. As ligações com o resto do projeto não aparecem. "
                  "Use /escopo . para incluí-las.", "warn"))


def _architecture(session: Session, path: str = ""):
    if path:
        from .architecture_view import file_blocks, folder_blocks
        from .dependency_context import both
        from .project_graph import folder_links
        with _working("Mapping the dependencies"):
            folder = folder_links(session.repo, session.scope, session.data_dir, path)
            # An import of Go names a folder, so the line of each one is known.
            links = both(session.repo, session.scope, session.data_dir, folder["path"]) if folder and folder["package"] else (
                None if folder else both(session.repo, session.scope, session.data_dir, path))
        lines = {source: found[0] for source, found in links["importers"] if found} if folder and links else {}
        emit(*(folder_blocks(folder, lines, full=not _rich()) if folder else file_blocks(links)))
        _only_the_scope(session)
        return
    with _working("Mapping the dependencies"):
        graph = module_graph(session.repo, session.scope, session.data_dir)
    from .architecture_view import blocks
    emit(*blocks(graph, full=not _rich()))
    _only_the_scope(session)
    coverage = dict(graph["coverage"])
    coverage["skipped"] = ({_skip_label(reason): number for reason, number in coverage["skipped"].items()}
                           or word("nenhum")) if "skipped" in coverage else word("nenhum")
    if not coverage["eligible_python"]:
        coverage = {key: coverage[key] for key in ("eligible_files", "skipped")}
    limitations = [_safe(text).replace("constam em skipped", "constam em Omitidos") for text in graph["limitations"]]
    _fields({"coverage": coverage, "limitations": limitations})


def _checkpoint(session: Session, command, arg):
    objective = None
    if arg:
        if arg.casefold() in {"sem-objetivo", "clear-objective"}:
            objective = ""
        else:
            action, *rest = arg.split(maxsplit=1)
            if action.casefold() not in {"objetivo", "objective"} or not rest:
                raise ValueError(f"Use /checkpoint {shown_param(command)}.")
            objective = rest[0]
    stored = checkpoint(session.data_dir, session.repo, session.scope, session.model, session.budget,
                        audit_id=session.audit_id, blue=session.blue, provider=session.provider, skill=session.skill,
                        slice_line=session.slice_line, use_sources=session.use_sources, include_config=session.include_config,
                        investigation_id=session.investigation_id, page=session.page, objective=objective,
                        sources_declined=session.sources_declined)
    label = tr("Checkpoint salvo · {0} · {1}")
    emit(Note(label.format(_path_label(stored["scope"]), _safe(stored["commit"][:12])), "ok", data=True))
    if objective is not None:
        emit(Note("Objetivo salvo apenas neste perfil local." if objective else "Objetivo local removido.", "ok"))


def _resume(session: Session):
    saved = resume(session.data_dir, session.repo)
    # A checkpoint stores the model, not its reasoning level. Keep the current one only for an exact match.
    if (session.provider, session.model) == (saved["provider"], saved["model"]):
        session.clear_model_catalog()
    else:
        session.reset_models()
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
    session.sources_declined = saved.get("sources_declined", False)
    session.include_config = saved.get("include_config", False)
    restart_chat(session.chat)
    session.identity_warned = False
    resumed = tr("Sessão retomada · {0} · {1} · limite de tamanho {2} bytes UTF-8")
    emit(Note(resumed.format(_path_label(session.scope), _safe(session.model), session.budget), "ok", data=True))
    if saved.get("objective"):
        emit(Field("Objetivo local", _safe(saved["objective"]), data=True))
    if session.page:
        emit(Line(f"Use /mais para continuar na linha {session.page['next_line']}.", "muted"))
    if session.investigation_id:
        from .investigation_ui import status_label
        say(f"Caso: {_safe(session.investigation_id)} · situação: {status_label(saved['investigation_status'])} · "
              f"desatualizado: {word('sim' if saved['investigation_stale'] else 'não')}")
        if saved["investigation_stale"]:
            reasons = saved["investigation_stale_reasons"]
            changed = [label for key, label in (("commit", "commit"), ("policy", "política")) if key in reasons]
            emit(Note(f"Divergência de {' e '.join(changed)}. Confira /caso antes de usar a ação anterior.",
                      "warn"))
        elif saved["investigation_status"] == "completed":
            reason = saved["investigation_completion_reason"] or tr("Não registrado.")
            print(tr("Motivo da conclusão: {0}").format(_safe(reason)))
        elif saved["investigation_status"] in {"active", "paused"}:
            hypothesis = saved["investigation_hypothesis"] or tr("não registrada")
            action = saved["investigation_next_action"] or tr("não registrada")
            print(tr("Hipótese: {0}").format(_safe(hypothesis)))
            print(tr("Próxima ação: {0}").format(_safe(action)))
    if session.slice_line is not None:
        say(f"Fatia de contexto na linha {session.slice_line}.")
    say(f"Destino: {DESTINATIONS[session.provider]} · Foco: {session.skill or word('geral')}")
    _show_program(session.blue)
    if saved["stale"]:
        emit(Note("O HEAD mudou desde o checkpoint. A próxima leitura usará o commit atual.", "warn"))


def show_report(session: Session, report: dict) -> None:
    """A report may be reopened under a new scope or arrive after a switch of commits."""
    can_continue = True
    if _rich() and (part := report.get("source_excerpt")) and part["last_line"] < part["total_lines"]:
        try:
            can_continue = session.scope == report["scope"] and repository_revision(session.repo)[1] == report["commit"]
        except (OSError, ValueError):
            can_continue = False  # The saved evidence is still readable without a current commit.
    _show_report(report, session.data_dir, session.one_shot, can_continue=can_continue)


def _english_name(command: str) -> str:
    return next(key for key in ENGLISH_HELP if command_name(key) == command)


def _usage_error(command: str, *, one_shot: bool, extra: bool) -> ValueError:
    """Quote the same English syntax as /help, in the form accepted by this interface."""
    alias = _english_name(command)
    prefix = "anaconda " if one_shot else "/"
    name = prefix + alias[1:]
    if extra and alias in {"/plan", "/privacy", "/audit"}:
        syntax = usage(f"{name} {shown_english_help(alias)[0]}")
        hint = tr("To review one commit, ask “review the last commit”.") if alias == "/audit" else ""
        return ValueError(f"Use {syntax}. {hint}".rstrip())
    if extra:
        return ValueError(f"{name} takes no arguments. See {prefix}help {alias[1:]}.")
    extra_hint = f" See {prefix}findings." if alias == "/status" else ""
    return ValueError(f"Use {name} {ENGLISH_HELP[alias][0]}.{extra_hint}")


# Their paths are places of the computer, and not files of the commit.
_OWN_PATHS = frozenset({"/repo", "/copiar", "/exportar", "/caso-exportar", "/caso-criar", "/benchmark", "/criar", "/update"})


def execute_command(session: Session, command: str, value: str, *, authorized: bool = False):
    if command == "/cofre":
        if value:
            raise prompt_privacy.SensitivePrompt()
        from . import local_vault
        return local_vault.run(session)
    if command not in _OWN_PATHS and command not in SOURCE_PATH_COMMANDS:
        value = from_root(value, session.repo)
    param, _ = COMMANDS[command]
    if command == "/compact":
        from .terminal_chat import compact_chat
        return compact_chat(session, value)
    if command == "/copiar":
        from .terminal_chat import copy_answer
        return copy_answer(session, value)
    if command == "/orcamento" and value:
        action, *rest = value.split(maxsplit=1)
        action = action.casefold()
        if action in {"prever", "tokens"}:
            if not rest:
                raise ValueError(f"Use /budget {'preview' if action == 'prever' else 'tokens'} TEXT.")
            session.preview_prompt(rest[0], include_tokens=action == "tokens")
            return
    if command == "/limpar" and value:
        if session.one_shot:
            raise ValueError("Use /clear keep N in the interactive console.")
        if value.strip().casefold() in {"tela", "a tela", "screen", "the screen"}:
            raise ValueError("Ctrl+L limpa a tela. Para recomeçar a conversa, use /limpar.")
        match = re.fullmatch(r"manter\s+(0|[1-9][0-9]*)", value.strip(), re.I)
        if not match or len(match[1]) > len(str(MAX_PAIRS)) or int(match[1]) > MAX_PAIRS:
            raise ValueError(f"Use /clear keep N with N from 0 to {MAX_PAIRS}.")
        history = session.chat.history
        before = len(history)
        keep = int(match[1])
        del history[:max(0, before - keep)]
        session.chat.forget_old_questions()
        session.failed_line = ""
        del session.transcript[:max(0, len(session.transcript) - keep)]
        if keep == 0:
            session.clear_answer()
        session.chat.excerpts = ()
        emit(Note(f"Kept {len(history)} of {before} full turn{'s' if before != 1 else ''}. Git context preserved.", "ok"))
        return
    if command in {"/checkpoint", "/indexar", "/arquitetura"}:
        param = shown_param(command)
    if command in {"/plano", "/privacidade", "/auditar"} and value.startswith(("--from-line", "--da-linha")):
        match = re.fullmatch(r"--(?:from-line|da-linha)(?:=|\s+)([0-9]{1,9})", value)
        if not match or not int(match[1]):
            raise ValueError("A primeira linha deve ser um número positivo.")
        param, value = shown_param(command), match[1]
    if value and not param and command != "/update":
        if command == "/context-window":
            raise ValueError("/context-window takes no arguments. Use /budget tokens TEXT to preview a question.")
        raise _usage_error(command, one_shot=session.one_shot, extra=True)
    if command == "/privado":
        from . import private_prompt
        return private_prompt.ask(session, authorized=authorized)
    if command == "/perguntar" and value:
        session.ask(value, authorized=authorized)
        return
    # A patch request is free text. Its opening quote may be part of a code example.
    arg = value if command in {"/implementar", "/criar"} else _argument(
        value, with_line=command in {"/ler", "/fatiar"}, preserve_spaces=command in SOURCE_PATH_COMMANDS)
    # Parse quotes before removing an absolute root. The Git name can itself start with a space or apostrophe.
    if arg and command in {"/ler", "/escopo", "/fatiar", "/arquitetura"}:
        location = session.local_checkout if command in {"/ler", "/escopo"} else None
        arg = from_root(arg, location or session.repo, path_only=True)
    if command in {"/repo", "/escopo"} and not value and not session.one_shot:
        _show_place(session, command)
        return
    # Without any patch, the usual line that shows how to write the command.
    pending_patch = (command in {"/testar", "/aplicar", "/descartar"} and not value and not session.one_shot
                     and bool(patches(session.data_dir, 1)))
    if not arg and param and (value or not param.startswith("[")) and not pending_patch:
        raise _usage_error(command, one_shot=session.one_shot, extra=False)
    if arg and param.lstrip("[").startswith("AUDIT_ID"):
        arg = terminal_history.resolve_audit_argument(session, arg)
    if param.startswith("[AUDIT_ID") and not arg:
        arg = session.audit_id
        # A new console session reuses the last analysis; a one-shot command keeps its error (and exit code).
        use_latest = not session.investigation_id and not session.one_shot
        if not arg and use_latest:
            arg = terminal_history.latest_audit(session)
            if arg:
                emit(Line(f"Using the latest analysis ({_short_audit(arg)})", "muted"))
        if not arg:
            prefix = "anaconda " if session.one_shot else "/"
            name = prefix + _english_name(command)[1:]
            action = (f"No analysis found for scope {_path_label(session.scope)}. Run /analyze or use"
                      if use_latest and session.scope != "." else "Use")
            raise ValueError(f"{action} {name} AUDIT_ID. See {prefix}history for saved analysis IDs.")
    if command == "/sair":
        if _rich():
            minutes = int((time.monotonic() - session.started) // 60)
            theme.emit_fragments(motion.farewell(theme.mode(), session.commands_run, minutes))
        else:
            emit(Line("Goodbye.", "muted"))
        return False
    if command == "/ajuda":
        _help(arg, active_skill=session.skill, short=not session.one_shot, one_shot=session.one_shot)
    elif command == "/update":
        from .updater import update_package
        channel = arg.casefold() if arg else ""
        if channel not in {"", "main"}:
            raise ValueError("Use anaconda update ou anaconda update main.")
        update_package(*filter(None, [channel]))
        return False
    elif command == "/login":
        _login(session, arg)
    elif command == "/tentativas":
        prefix = terminal_history.attempt_prefix(arg or "")
        attempts = recent_attempts(session.data_dir, "" if prefix else arg or "")
        if attempts and (prefix or _rich() and not arg):
            terminal_history.show_attempts(attempts, prefix)
        elif attempts:
            _fields(attempts)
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
    elif command in {"/criar", "/implementar", "/testar", "/aplicar", "/descartar", "/patches"}:
        from .patch_ui import handle_patch
        handle_patch(session, command, arg, authorized=authorized)
    elif command == "/cache":
        session.show_cache()
    elif command == "/context-window":
        from .context_window import show_window
        show_window(session)
    elif command == "/limpar":
        session.chat = Conversation()
        session.failed_line = ""
        session.clear_answer()
        session.transcript.clear()
        session.sources_declined = False
        if session.local_checkout is not None:
            session.clear_index()
            session.local_checkout = None
            session.local_scope = None
        if session.page and "location" in session.page:
            session.page = None
        session.identity_warned = False  # a new conversation: the full warning again
        session.ast_cache = AstCache()
        session.lookup_cache = LookupCache()
        session.last_ast_usage = None
        if session.clear_input_history:
            session.clear_input_history()
        emit(Note("Cleared the chat and cached context.", "ok"))
    elif command == "/config":
        _configure_files(session, arg)
    elif command == "/idioma":
        _configure_language(arg, one_shot=session.one_shot)
    elif command == "/contexto":
        _configure_sources(session, arg)
    elif command == "/repo":
        session.select_repository(Path(arg))
        emit(Note(f"Repository selected: {_path_label(session.repo)}", "ok"))
        if (hint := repository_hint(session.repo, console=True)) is not None:  # no commit yet: say how
            emit(Note(hint, "warn"))
        elif not _rich():  # Rich mode supplies its own hint after the command.
            emit(Line("  Use /analyze to inspect the code, /scope PATH to narrow the selection or ask a question.", "muted"))
    elif command == "/escopo" and arg is not None:
        if session.local_checkout is not None:
            from .development_flow import select_local_scope
            select_local_scope(session, arg)
        else:
            session.apply_scope(session.checked_scope(arg))
    elif command == "/modelos":
        from .model_ui import show_models
        show_models(session)
    elif command in {"/provedor", "/modelo", "/esforco", "/daybreak", "/skill", "/orcamento"}:
        session.configure_review(command, arg)
    elif command == "/ler":
        session.read_page(arg)
    elif command == "/mais":
        if session.search_page:
            _search(session, *session.search_page)
        elif session.page:
            session.read_page(session.page["path"], session.page)
        else:
            emit(Note("Nenhuma página seguinte. Use /ler CAMINHO.", "info"))
    elif command == "/indexar":
        filters, extra = filter_argument(arg)
        if extra:
            raise ValueError("Use /index without a path. Filter with --language=NAME or --batch=N.")
        session.view(command, filters)
    elif command in {"/privacidade", "/politica", "/cobertura"}:
        if command == "/privacidade" and arg:
            session.view(command, {"from_line": int(arg)})
        else:
            session.view(command)
    elif command == "/buscar":
        _search(session, arg)
    elif command in {"/plano", "/auditar", "/comparar"}:
        return session.audit(command, arg, authorized=authorized)
    elif command in {"/analisar", "/fatiar"}:
        if analysis := session.local_analysis(command, arg):
            from .rule_scope import show
            show(session, *analysis)
    elif command in {"/regras", "/ochiai", "/minimizar"}:
        if command == "/regras":
            emit(*cli_views.rules_blocks(catalog()))
        elif command == "/minimizar":
            _show_minimum(minimize(Path(arg)))
        else:
            _fields(ochiai(_read_json(Path(arg))))
    elif command in {"/vinculos", "/vincular", "/integridade"}:
        audit_id = session.audit_id if command == "/vincular" else arg
        if not audit_id:
            raise ValueError("Selecione primeiro a análise com /vinculos ID_DA_ANÁLISE.")
        root = repository_root(session.repo)
        report = repository_report(session.data_dir, root, audit_id, directory=session.repo)
        graph = claim_graph(session.data_dir, audit_id, Path(arg) if command == "/vincular" else None,
                            repository=root, _expected_report=report)
        session.audit_id = audit_id
        if command != "/integridade" and report.get("method") in LOCAL_METHODS:
            # Only local rule hypotheses are ours. Quotes and notes can have exactly the same words.
            rules = {item["finding_id"] for item in report["findings"] if item.get("rule_id")}
            graph = {**graph, "nodes": [{**node, "text": tr(node["text"])} if node["id"] in rules else node
                                         for node in graph["nodes"]]}
        if command != "/integridade" and _rich():
            from .evidence_views import links
            emit(*links(graph))
        else:
            _fields(graph["report_integrity"] if command == "/integridade" else graph)
    elif command == "/arquitetura":
        _architecture(session, arg)
    elif command == "/checkpoint":
        _checkpoint(session, command, arg)
    elif command == "/retomar":
        _resume(session)
    elif command == "/doctor":
        session.show_diagnostics()
    elif command == "/benchmark":
        _show_benchmark(benchmark(Path(arg)) if arg else benchmark_cases())
    elif command == "/relatorio":
        report = repository_report(session.data_dir, repository_root(session.repo), arg, directory=session.repo)
        show_report(session, report)
        session.audit_id = arg
    else:
        session.inspect_saved(command, arg)
