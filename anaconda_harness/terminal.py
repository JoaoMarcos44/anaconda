"""Interactive, local-first terminal for the existing ANACONDA commands."""
from __future__ import annotations

import io
import re
import sys
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from review_ledger.models import LedgerError

from . import (
    git_cache, motion, nearby, path_completion, providers, repository_actions, source_offer, stray_input, terminal_chat, terminal_dispatch,
    terminal_history, theme,
)
from .commands import first_steps, parse_command
from .conversation import ChatSettings, Conversation, GitScope, SourceContext
from .development_intent import keep_local, request_intent
from .display import Cancelled, activity, print_answer, repository_hint, safe_text as _safe
from .i18n import say, tr, usage as tr_usage
from .inspection import repository_report
from .languages import filter_argument, language_for
from .local_tools import doctor
from .path_spelling import typed_scope
from .policy import policy_for
from .privacy import display_path, privacy_flags
from .reader import LookupCache, RevisionChanged, read_source
from .review import (
    DEFAULT_MODELS, DESTINATIONS, ProviderError, SKILLS, validate_settings,
)
from .slicing import committed_slice
from .snapshot import head_kind, inventory, read_inventory, repository_context, repository_root, repository_state
from .theme import Field, Line, Meter as Meter, Note, Spans, Title, emit
from .triage import AstCache, _capture_order
from .workflow import prior_git_blobs

from .terminal_chat import _answer_blocks
from .terminal_reports import (
    _CONTEXT_BEFORE, _TAB, _analysis_blocks, _batch_lines, _closing, _forensic_blocks, _nothing_analyzed, _numbered_fragments,
    _privacy_reason as _privacy_reason, _program, _screen_markdown as _screen_markdown,
    _screen_report as _screen_report, _search_fragments as _search_fragments, _show_index, _show_plan,
    _batch_hint, _show_policy, _show_privacy, _show_program, _show_report, _skipped_notes, code_fragments as code_fragments,
)
from .terminal_views import (
    _CANCELLED, _CLIENT_MISSING, _DAYBREAK_NOTE, _IDENTITY, _IDENTITY_AGAIN, _NEXT, _NEXT_CODEX, _NOTHING_SENT,
    _NOT_KEPT, _SEND_PROMPT, _argument, _count, _doctor_screen, _doctor_verdict, _error_blocks, _fields,
    _help as _help, _numbered, _path_label, _read_reference,
    _rich, _size, _usage as _usage, _when as _when, _working, completion_commands, restart_chat,
)


def interactive_console(commands):
    """The prompt_toolkit console, imported only when a session opens (help and one-shot commands stay light)."""
    from .console_ui import interactive_console as start
    return start(commands)


def _confirm_send() -> bool:
    from . import console_ui
    return console_ui.agreed(_SEND_PROMPT, "enviar")


def _client_present(provider: str) -> bool:
    """Presence only (PATH lookup): integrity is still checked by the provider before any call."""
    return provider not in providers.PROVIDERS or providers.get(provider).installed_path() is not None


client_present = _client_present  # the suite replaces this hook: CI machines have no Codex


@dataclass
class Session:
    repo: Path = field(default_factory=Path.cwd)
    scope: str = "."
    model: str = DEFAULT_MODELS["codex"]
    model_ids: tuple[str, ...] = field(default=(), init=False, repr=False, compare=False)
    choosing_model: bool = field(default=False, init=False, repr=False, compare=False)
    repository_choices: tuple[Path, ...] = field(default=(), init=False, repr=False, compare=False)
    local_checkout: Path | None = field(default=None, init=False, repr=False, compare=False)
    git_cache: git_cache.GitCache = field(default_factory=git_cache.GitCache, init=False, repr=False, compare=False)
    search_page: tuple | None = field(default=None, init=False, repr=False, compare=False)  # (search, next page, commit)
    local_scope: str | None = field(default=None, init=False, repr=False, compare=False)
    model_efforts: dict[str, tuple[str, ...]] = field(default_factory=dict, init=False, repr=False, compare=False)
    model_windows: dict[str, tuple[int | None, int | None]] = field(default_factory=dict, init=False, repr=False, compare=False)
    budget: int = 32_000
    data_dir: Path = field(default_factory=lambda: Path.cwd() / ".anaconda")
    paths: tuple[str, ...] = ()
    tab_paths: tuple[str, ...] = field(default=(), init=False, repr=False, compare=False)
    tab_state: tuple | None = field(default=None, init=False, repr=False, compare=False)
    indexed_directory: str = field(default=".", init=False)
    page: dict | None = None
    audit_id: str | None = None
    investigation_id: str | None = None
    blue: bool = False
    provider: str = "codex"
    skill: str | None = None
    lenses: tuple[str, ...] = ()
    use_sources: bool = False
    # Set by /context off and by a refused offer: later questions go without the code.
    sources_declined: bool = field(default=False, init=False, repr=False, compare=False)
    include_config: bool = False
    slice_line: int | None = None
    ast_cache: AstCache = field(default_factory=AstCache)
    lookup_cache: LookupCache = field(default_factory=LookupCache, init=False, repr=False, compare=False)
    chat: Conversation = field(default_factory=Conversation)
    clear_input_history: Callable[[], None] | None = None
    reviewed: str | None = None
    last_ast_usage: dict | None = None
    one_shot: bool = False  # one command from the shell: hints name ``anaconda ...``, not session commands
    commands_run: int = 0
    started: float = field(default_factory=time.monotonic)
    identity_warned: bool = False  # the inconclusive-identity warning was shown in full once
    effort: str | None = None

    def chat_settings(self) -> ChatSettings:
        return ChatSettings(self.provider, self.model, self.blue, self.skill, self.budget, self.effort)

    def clear_model_catalog(self) -> None:
        self.choosing_model = False
        self.model_ids = ()
        self.model_efforts.clear()
        self.model_windows.clear()

    def reset_models(self) -> None:
        self.clear_model_catalog()
        self.effort = None

    def chat_source(self) -> GitScope | None:
        if self.use_sources:
            return GitScope(self.repo, self.scope, self.data_dir, self.slice_line, self.include_config)
        return None

    def preview_prompt(self, question: str, *, include_tokens: bool = False) -> None:
        return terminal_chat.preview_prompt(self, question, include_tokens=include_tokens)

    def confirm_sources(self, context: SourceContext | None) -> bool:
        fields = Field("Chat destination", DESTINATIONS[self.provider]), Field("Model", _safe(self.model))
        if context is not None:
            terminal_chat.show_sources(self, context, fields)
        else:
            emit(*fields)
        question = ("Use these sources for this chat?" if context is not None
                    else "Send this question and the chat history?")
        emit(Spans((("title", question),)))
        return _confirm_send()

    def ask(self, question: str, *, authorized: bool = False):
        if not client_present(self.provider):  # before any confirmation: nothing could be sent anyway
            raise ValueError(_CLIENT_MISSING.format(client=providers.get(self.provider).label))
        chat, source = self.chat, self.chat_source()
        if source is None and not authorized and (source := source_offer.offered(self, question)):
            chat = Conversation()
            emit(source_offer.reason(self, source))
            if self.chat.history:
                emit(Note("A new chat starts with the sources. Previous messages will not be sent.", "info"))
        confirm = (lambda _: True) if authorized else self.confirm_sources
        confirmed = []
        # Prompt.submit announces the provider when the local checks and consent are complete.
        if source is not None:
            label = "Preparing Git sources"
        elif providers.get(self.provider).needs_consent and not authorized:
            label = "Preparing question"
        else:
            label = f"Contacting {DESTINATIONS.get(self.provider, self.provider)}"
        with _working(label, prompt=True) as waiting:
            def confirm_paused(context):
                confirmed.append(context)
                with waiting.paused():
                    return confirm(context)
            try:
                result = chat.ask(question, self.chat_settings(), source, confirm=confirm_paused, data_dir=self.data_dir)
            except Cancelled:
                if chat is self.chat:
                    raise
                self.sources_declined = True
                raise Cancelled("Cancelled. Nothing was sent. Ask again to send only the question, without the code.") from None
            except ProviderError as exc:
                exc.during_conversation = True  # shown as a conversation failure; the exception stays as raised
                raise
        if chat is not self.chat:
            source_offer.accepted(self, chat, source)
        inconclusive = (result.get("provider_execution") or {}).get("evaluation_status") == "inconclusive"
        if not _rich():
            if inconclusive:
                emit(Note(_IDENTITY, "warn"))
            print_answer(result["answer"])
        else:
            if result.get("selected") and not confirmed:
                emit(Line(f"Using approved sources ({_count(len(result['selected']), 'file', 'files')}).",
                          "muted"))
            if inconclusive and not self.identity_warned:
                emit(Note(_IDENTITY, "warn"))
            elif inconclusive:  # a safety signal: shorter after the first time, never hidden
                emit(Line(f"{theme.glyph('warn', theme.mode())} {tr(_IDENTITY_AGAIN)}", "muted"))
            emit(*_answer_blocks(result, self.provider, self.model, first=len(self.chat.history) <= 1))
            if result.get("selected") and not confirmed and self.chat.context:  # the confirmation has already said it
                emit(*terminal_chat.uncommitted_note(self.chat.context.revision.root, result["commit"], result["selected"]))
        self.identity_warned = self.identity_warned or inconclusive
        if privacy_flags({"answer": result["answer"]}):  # the conversation keeps no turn with a possible secret
            emit(Note(_NOT_KEPT, "info"))

    def show_cache(self):
        return terminal_chat.show_cache(self)

    def show_diagnostics(self) -> None:
        report = doctor()
        _fields(_doctor_screen(report, plain=not _rich()))
        emit(_doctor_verdict(report, self.provider, self.one_shot))

    def repository_action(self, action: repository_actions.Action, *, repo: Path | None = None,
                          scope: str | None = None, **values) -> dict:
        """Run an operation with the repository, scope and profile of this session. The user chose the repository."""
        request = repository_actions.RepositoryRequest(
            action=action, repo=repo or self.repo, scope=self.scope if scope is None else scope,
            profile=Path(self.data_dir), authorized=True, include_config=self.include_config, **values)
        return repository_actions.run(request, ast_cache=self.ast_cache if action == "analyze" else None,
                                      lookup_cache=self.lookup_cache if action == "search" else None)

    def review_settings(self) -> dict:
        """The destination, budget, lenses and case of a plan, a privacy preview or an audit."""
        validate_settings(self.provider, self.model, self.blue, self.skill)
        return {"provider": self.provider, "model": self.model, "budget": self.budget, "skill": self.skill,
                "lenses": self.lenses, "blue": self.blue, "case_id": self.investigation_id}

    def clear_index(self):
        self.paths = self.tab_paths = ()
        self.indexed_directory = "."

    def clear_navigation(self):
        self.local_checkout = None
        self.local_scope = None
        self.clear_index()
        self.page = self.search_page = None
        self.slice_line = None
        self.ast_cache = AstCache()
        self.lookup_cache = LookupCache()

    def lookup_repository(self, *, announce: bool = True) -> Path:
        """Resolve local follow-ups without changing the repository used by chat."""
        if self.local_checkout is None:
            return self.repo
        from .development_flow import check_checkout
        check_checkout(self.local_checkout)
        if announce:
            emit(Field("Repository", _path_label(self.local_checkout)))
        return self.local_checkout

    def lookup_scope(self, location: Path) -> str:
        if location == self.local_checkout and self.local_scope is not None:
            return self.local_scope
        return self.scope

    def read_page(self, path: str, previous=None, *, location: Path | None = None,
                  expected_commit: str | None = None):
        requested_line = last = None
        if previous:
            start = previous["next_line"]
            location = previous.get("location")
            expected_commit = previous["commit"]
        else:
            path, requested_line, last = _read_reference(path)
            start = requested_line if requested_line is not None else 1
            if requested_line is not None and not self.one_shot and _rich():
                start = max(1, requested_line - _CONTEXT_BEFORE)
        if location is None and not previous:
            location = self.lookup_repository()
        elif location is not None and location != self.repo and (previous or not expected_commit):
            from .development_flow import check_checkout
            check_checkout(location)
        location = location or self.repo
        try:
            result = read_source(location, self.lookup_scope(location), path, self.data_dir, start=start,
                                 **({"limit": min(100, last - start + 1)} if last else {}),
                                 include_config=self.include_config, tabs=_TAB, cache=self.lookup_cache,
                                 expected_commit=expected_commit)
        except RevisionChanged:
            if not previous:
                raise
            self.page = None
            emit(Note("O commit mudou. Use /ler CAMINHO para recomeçar a leitura.", "warn"))
            return
        except ValueError as error:
            if previous or expected_commit or not nearby.absent(error):
                raise
            return self.read_page(nearby.to_read(self, location, path, requested_line, last))
        if requested_line is not None and not result["withheld"] and requested_line > result["total_lines"]:
            raise ValueError("A linha solicitada ultrapassa o fim do arquivo.")
        rich = _rich()
        total = tr(_count(result["total_lines"], "line", "lines"))
        if rich:
            emit(Title(_path_label(result["path"]), note=f"{result['commit'][:12]} · {total}"))
        else:
            emit(Line(""), Spans((("accent", _path_label(result["path"])),
                                  ("muted", f"  ·  {result['commit'][:12]}  ·  {total}"))))
        if result["withheld"]:
            self.page = None
            emit(Note("File withheld by the privacy check.", "warn"))
            for flag in result["flags"]:
                emit(Field("Line", str(flag["line"] or "unknown")), Field("Rule", _safe(flag["rule"])))
            return
        if rich:
            theme.emit_fragments(_numbered_fragments(enumerate(result["lines"], start), mark=requested_line, last=last))
        else:
            emit(*(_numbered(line, content) for line, content in enumerate(result["lines"], start)))
        self.search_page = None  # /mais follows the last command
        # Advance only after a successful read and display. Ctrl+C or a Git timeout can be retried.
        if result["next_line"] is None:
            self.page = None
        else:
            self.page = {key: result[key] for key in ("commit", "path", "next_line")}
            if location != self.repo:
                self.page["location"] = location
            next_line = result["next_line"]
            if self.one_shot:
                # A copyable literal for ordinary paths in Bash, PowerShell and cmd.
                path = path.replace("\\", "/")
                copyable = re.fullmatch(r"[\w./ -]+", path) and not path.startswith("-")
                reference = f'"{path}:{next_line}"' if copyable else f"PATH:{next_line}"
                emit(Line(f"Continue with anaconda read {reference} and the same options.", "muted"))
            else:
                emit(Line(f"Use /more to continue at line {next_line}.", "muted"))

    def view(self, command, filters=None):
        action = {"/indexar": "index", "/cobertura": "index", "/privacidade": "privacy", "/politica": "policy"}[command]
        refresh_index = action == "index"
        if refresh_index:
            # A failed refresh must not leave suggestions from an older commit or policy.
            self.clear_index()
        location = self.lookup_repository() if command == "/indexar" else self.repo
        values = {**(filters or {}), **(self.review_settings() if command == "/privacidade" else {})}
        waiting = {"/indexar": "Indexing the local commit", "/cobertura": "Conferindo a cobertura de envio"}
        with _working(waiting[command]) if command in waiting else nullcontext():
            result = self.repository_action(action, repo=location, scope=self.lookup_scope(location), **values)
        if refresh_index:
            self.indexed_directory = result["scope"]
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
                say(f"Elegíveis: {len(self.paths)}   Mesmo conteúdo: {same}   Alterados: {changed}")
                say(f"Sem envio registrado: {len(self.paths) - len(old)}   Sem versão do arquivo: {legacy}")
        else:
            {"/indexar": _show_index, "/politica": _show_policy,
             "/privacidade": _show_privacy}[command](result)

    def audit(self, command, argument, *, authorized: bool = False):
        if command == "/comparar":
            # /analisar CAMINHO can select one file without changing the session scope.
            report = repository_report(self.data_dir, repository_root(self.repo), argument, directory=self.repo)
            scope = report["scope"]
            if self.scope != "." and scope != self.scope and not scope.startswith(self.scope + "/"):
                raise ValueError("A análise está fora do escopo selecionado. Consulte /escopo.")
            result = self.repository_action("compare", scope=scope, audit_id=argument)
            if result is not None:
                if _rich():
                    from . import evidence_views
                    emit(*evidence_views.comparison(result))
                comparison = result.get("source_comparison")
                if comparison is not None:
                    emit(Title("Fontes comparadas por SHA-256"),
                         Field("Mesmo conteúdo", comparison["unchanged"]), Field("Alterados", comparison["changed"]),
                         Field("Indisponíveis", comparison["unavailable"]))
                    for row in comparison["files"]:
                        if row["status"] == "changed":
                            emit(Line(f"{_path_label(row['path'])} · {row['original_sha256'][:12]} → "
                                      f"{row['current_sha256'][:12]}", "warn"))
                if not _rich():
                    _fields({key: value for key, value in result.items() if key != "source_comparison"})
            return
        settings = self.review_settings()
        if command == "/plano":
            _show_plan(self.repository_action("plan", **settings))
            self._plan_secrets(settings)
        else:
            providers.get(self.provider).require_audit()
            preview = self.repository_action("privacy", **settings)
            blocks = [Line(""), Field("Destino", DESTINATIONS[self.provider]), Field("Modelo", _safe(self.model)),
                      Field("Repositório", _path_label(self.repo)), Field("Histórico local", _path_label(self.data_dir)),
                      _program(self.blue)]
            if self.skill:
                blocks.append(Field("Foco", self.skill))
            if self.lenses:
                blocks.append(Field("Lentes", ", ".join(self.lenses)))
            emit(*blocks)
            _show_privacy(preview)
            if not preview["allowed_to_send"]:
                raise ValueError("Lote bloqueado. Confira a seleção, /politica e /privacidade.")
            if not authorized and not _confirm_send():
                raise Cancelled(_NOTHING_SENT)
            with motion.Waiting(f"Reviewing with {self.provider}"):
                result = self.repository_action("audit", **settings, expected_selection=preview["selection_id"])
            self.audit_id = result.get("audit_id")
            _show_report(result, self.data_dir, self.one_shot)

    def _plan_secrets(self, settings: dict) -> None:
        """After /plano: name the planned files a possible secret would block (the local /privacidade check)."""
        try:
            preview = self.repository_action("privacy", **settings)
        except (LedgerError, ValueError, OSError, RuntimeError):
            return  # the plan is already on screen; /privacidade reports the reason
        selected = set(preview.get("selected", ()))  # not the synthetic focus text the preview also checks
        paths = list(dict.fromkeys(_safe(flag["path"]) for flag in preview.get("flags", [])
                                   if flag["path"] in selected))
        if paths:
            emit(Note(f"{_count(len(paths), 'arquivo', 'arquivos')} com possível segredo "
                      f"{'bloqueia' if len(paths) == 1 else 'bloqueiam'} o envio: {', '.join(paths)}.", "warn"))

    def configure_review(self, command, arg):
        if command == "/skill" and not arg:
            from .skill_ui import show_tutorial
            show_tutorial(self.skill)
            return
        # An old checkpoint can have a retired destination. Allow replacing it before validation.
        if command == "/provedor":
            if arg:
                provider = arg.casefold()
                if provider not in DEFAULT_MODELS:
                    raise ValueError("Choose a provider from " + ", ".join(DEFAULT_MODELS) + ".")
                if provider != self.provider:
                    self.reset_models()
                    self.provider, self.model, self.blue = provider, DEFAULT_MODELS[provider], False
                    restart_chat(self.chat, english=True, preserve_last_response=True)
                    self.identity_warned = False
            validate_settings(self.provider, self.model, self.blue, self.skill)
            if _rich():
                blocks = [Field("Destination", DESTINATIONS[self.provider]), Field("Model", _safe(self.model))]
            else:
                blocks = [Field("Destination", f"{DESTINATIONS[self.provider]} · Model: {_safe(self.model)}")]
            capabilities = providers.get(self.provider).capabilities()
            for key, label in (("conversation", "Chat"), ("formal_audit", "Formal review")):
                capability = capabilities[key]
                supported = capability["supported"]
                blocks.append(Field(label, f"{'available' if supported else 'unavailable'}. {capability['reason']}",
                                    tone="ok" if supported else "warn"))
            emit(*blocks)
            return
        previous = self.chat_settings()
        if command in {"/modelo", "/esforco"}:
            from .model_ui import configure_model
            configure_model(self, command, arg)
        elif command == "/skill":
            skill = None if arg.casefold() == "off" else arg.casefold()
            if skill is not None and skill not in SKILLS:
                raise ValueError("Unknown review focus. Use /skill to see available names and examples.")
            validate_settings(self.provider, self.model, self.blue, skill)
            self.skill = skill
            emit(Field("Active focus", skill or "general"))
            if skill:
                from .commands import SKILL_HINTS
                emit(Line(SKILL_HINTS[skill]))
                if self.one_shot:
                    emit(Line("This focus applies only to this command. To start a chat with it, run", "muted"),
                         Line(f"  anaconda --console --skill {skill}", "brand"))
                else:
                    emit(Line("Ask a question or use /skill off to return to general assistance.", "muted"))
        elif command == "/daybreak":
            mode = (arg or "status").casefold()
            if mode not in {"on", "off", "status"}:
                raise ValueError("Use /daybreak [on|off|status].")
            if mode != "status":
                validate_settings(self.provider, self.model, mode == "on", self.skill)
                self.blue = mode == "on"
            _show_program(self.blue)
            if mode == "on" and _rich():
                emit(Line(_DAYBREAK_NOTE, "muted"))
        elif command == "/orcamento":
            if arg:
                if not re.fullmatch(r"[0-9]{1,19}", arg) or int(arg) >= 2**63:
                    raise ValueError("Use /budget BYTES with a whole number from 0 to 9223372036854775807.")
                self.budget = int(arg)
            emit(Field("Prompt limit", f"{self.budget} UTF-8 bytes"))
        if self.chat_settings() != previous:
            restart_chat(self.chat, english=command in {"/skill", "/modelo", "/orcamento"})
        if self.model != previous.model:
            self.identity_warned = False  # another model: its identity warning in full again

    def local_analysis(self, command, arg):
        if command == "/fatiar":
            if arg.casefold() == "off":
                self.slice_line = None
                restart_chat(self.chat, english=True)
                emit(Note("Source slicing is off.", "ok"))
                return
            usage = "Use /fatiar LINHA, /fatiar CAMINHO:LINHA ou /fatiar off em um arquivo de código-fonte."
            path, colon, line = (arg := nearby.with_line(self, arg)).rpartition(":")
            scope = self.scope
            if colon and path:  # /fatiar CAMINHO:LINHA = /escopo CAMINHO + /fatiar LINHA, only if the slice works
                if not language_for(path):
                    raise ValueError(usage)
                arg = line
            if not arg.isascii() or not arg.isdecimal() or len(arg) > 12:
                raise ValueError(usage)
            if colon and path:
                scope = self.checked_scope(path)
            result = committed_slice(GitScope(self.repo, scope, self.data_dir).revision(), int(arg))
            if colon and path and (scope != self.scope or not self.use_sources):  # the slice worked: now switch
                self.apply_scope(scope)
            if result is not None:
                self.slice_line, self.use_sources = int(arg), True
                restart_chat(self.chat, english=True)
                if result.get("mode") == "text":
                    emit(Note("Showing the text around this line. Dependencies were not analyzed.", "info"))
                elif result.get("mode") in {"tree_sitter", "python_ast"}:
                    emit(Note("Showing the enclosing declaration. Dependencies were not analyzed.", "info"))
                if _rich():
                    numbers = [row["line"] for row in result["lines"]]
                    span = f" · lines {min(numbers)}–{max(numbers)}" if numbers else ""
                    emit(Title(f"Slice at line {int(arg)}{span}",
                               note=f"{_path_label(result['path'])} · {result['commit'][:12]}"))
                    theme.emit_fragments(_numbered_fragments(((row["line"], row["text"]) for row in result["lines"]),
                                                             mark=int(arg)))
                else:
                    emit(Spans((("accent", _path_label(result["path"])), ("muted", f" · {result['commit'][:12]}"))),
                         *(_numbered(row["line"], row["text"]) for row in result["lines"]))
            return
        values, arg = filter_argument(arg)
        scope = self.scope
        if arg is not None and arg.isascii() and arg.isdecimal():
            if len(arg) > 18:
                raise ValueError("Orçamento de análise inválido.")
            values["review_bytes"] = int(arg)
        elif arg is not None:
            scope = typed_scope(self.repo, arg)
            if self.scope != "." and scope != self.scope and not scope.startswith(self.scope + "/"):
                raise ValueError("O caminho está fora do escopo selecionado. Consulte /escopo.")
        if scope == "." and self.scope == ".":
            scope = self.repo.resolve().relative_to(repository_root(self.repo)).as_posix()
        label = "Analyzing the repository" if scope == "." else f"Analyzing {display_path(scope)}"
        with _working(label) as waiting:
            if not getattr(waiting, "active", False):  # the progress line already shows the operation
                activity(f"Analyzing {display_path(scope)} at the local commit…")
            try:
                result = self.repository_action("analyze", scope=scope, case_id=self.investigation_id, **values)
            except ValueError as error:
                raise (nearby.not_found(self, scope) if nearby.absent(error) else error) from None
        if result is not None:
            self.audit_id = result["audit_id"]
            self.last_ast_usage = result["resource_usage"]
            paths_by_reason = self._skipped_paths(result, scope)
            if _rich():
                emit(*_analysis_blocks(result, paths_by_reason, self.one_shot))
                return result, scope, values
            findings, scanned = len(result["findings"]), len(result["coverage"]["scanned"])
            summary = (f"{_count(findings, 'local rule finding', 'local rule findings')} in "
                       f"{_count(scanned, 'Python file', 'Python files')}.")
            if result.get("method") == "static_source":
                summary = _safe(result["summary"])
            blocks = [Spans((("title", summary),)), Spans((("", tr("Analysis ID") + ": "), ("accent", self.audit_id)))]
            blocks += _batch_lines(result["coverage"])
            if result.get("method") == "static_source":
                blocks += _forensic_blocks(result)
            empty = _nothing_analyzed(result, self.one_shot)
            blocks += ([empty] if empty is not None else []) + _skipped_notes(result, paths_by_reason, self.one_shot)
            blocks += _batch_hint(result, self.one_shot)
            if result.get("omitted_findings"):
                blocks.append(Note(f"Findings omitted due to the report limit: {result['omitted_findings']}.", "warn"))
            planning = result["planning"]
            blocks.append(Line(f"Analyzed size: {_safe(planning['spent_bytes'])} bytes "
                               f"(limit {_size(planning['budget_bytes'])})"))
            metrics = result["cyclomatic_complexity"]
            if metrics["functions"]:
                peak = metrics["functions"][0]
                blocks.append(Line(f"Cyclomatic complexity across {_count(metrics['total'], 'function', 'functions')}. "
                                   f"Maximum {peak['complexity']} at {_path_label(peak['path'])}:{peak['line']} "
                                   f"({_safe(peak['name'])})."))
            blocks += [Spans((("warn", f"{finding['rule_id']}  "),
                              ("accent", f"{_path_label(finding['path'])}:{finding['line']}  "),
                              ("", tr(_safe(finding["observation"])))), hang=2)
                       for finding in result["findings"]]
            blocks += _closing(result, self.one_shot)
            emit(*blocks)
            return result, scope, values

    def checked_scope(self, arg: str) -> str:
        """The scope /escopo would select, validated without changing the session."""
        scope = typed_scope(self.repo, arg)
        try:
            root = repository_root(self.repo)
        except ValueError as exc:
            owner = str(exc) if "safe.directory" in str(exc) else ""
            raise ValueError(owner or repository_hint(self.repo, console=True)
                             or "Não foi possível abrir o repositório Git indicado.") from None
        if not (root / scope).is_relative_to(self.repo.resolve()):
            raise ValueError("O escopo ultrapassa o diretório indicado em --repo.")
        if head_kind(root, scope) is None:  # absent paths have no type to name
            raise nearby.not_found(self, scope)
        return scope

    def apply_scope(self, scope: str) -> None:
        if self.scope != scope or not self.use_sources:
            restart_chat(self.chat, english=True)
        if self.scope != scope:
            self._unlink_case("o escopo mudou", f"/escopo {_path_label(self.scope)} e /caso")
            self.investigation_id = None
        self.scope = scope
        if not self.investigation_id:
            self.audit_id = None
            self.clear_navigation()
        self.use_sources = True
        emit(Note(f"Selected scope: {_path_label(self.scope)}", "ok"))

    def _skipped_paths(self, result: dict, scope: str) -> dict:
        """Name the files /analisar left out for a secret or a syntax error (the report keeps only counts)."""
        if result["coverage"].get("source_batch"):
            return {}  # Do not open another batch to reconstruct omissions for display.
        if not {"privacy", "syntax_error"} & set(result["coverage"].get("skipped", {})):
            return {}
        try:
            root = repository_root(self.repo)
            authorized, targets = self.repo, set()
            if self.investigation_id:  # the same directory the CLI authorizes for a case
                from .investigations import audit_context
                case = audit_context(self.data_dir, self.repo, self.investigation_id)
                authorized, targets = root / case["authorized_directory"], set(case["targets"])
            index = inventory(authorized, scope, permits=policy_for(self.data_dir, root).includes,
                              include_config=self.include_config)
            if index.commit != result.get("commit"):
                return {}
            if labels := result.get("forensics", {}).get("language_filter"):
                index = index.for_languages(labels)
            scanned = set(result["coverage"]["scanned"])
            # The same capture as the analysis: a file outside it was not counted, so it is not named.
            files = read_inventory(index, _capture_order(index, list(filter(language_for, index.entries)), targets, {})).files
        except (LedgerError, ValueError, OSError):
            return {}  # the counts are still shown
        found: dict[str, list[str]] = {}
        for path, source in files.items():
            if path in scanned:
                continue
            if privacy_flags({path: source}):
                found.setdefault("privacy", []).append(path)
            elif path.casefold().endswith(".py") and self.ast_cache.parse(index.entries[path].oid, source)[0] is None:
                found.setdefault("syntax_error", []).append(path)
        return found

    def inspect_saved(self, command, arg):
        return terminal_history.inspect_saved(self, command, arg)

    def execute(self, line: str):
        """Run one line. Ctrl+C cancels the running command, never the session."""
        with git_cache.during(self.git_cache):
            return self._execute(stray_input.whole_characters(line).strip())

    def _execute(self, line: str):
        if self.repository_choices and line.isdecimal():
            from .development_flow import select_checkout
            self.commands_run += 1
            try:
                return select_checkout(self, line)
            except KeyboardInterrupt:
                emit(Note("Repository selection cancelled.", "warn"))
                return None
        self.repository_choices = ()
        parsed: tuple[str, str] | None
        if self.choosing_model and line.isascii() and line.isdecimal():
            # Reuse /model validation and chat transitions. Invalid numbers allow a retry.
            parsed = ("/modelo", line)
        else:
            self.choosing_model = False
            parsed = parse_command(line)
        if line and (parsed is None or parsed[0] != "/sair"):
            self.commands_run += 1
        action = parsed[0] if parsed else "/perguntar"
        try:
            if intent := request_intent(line, parsed):
                from .development_flow import handle_request
                action = "/implementar" if intent.action in {"implement", "preview"} else "/buscar"
                return handle_request(self, line, intent)
            if parsed is None:
                if line and not stray_input.explained(self, line):
                    keep_local(line)
                    source_offer.check_repository(self, line)
                    self.ask(line)
                return None
            result = self.execute_command(*parsed)
            following = (_NEXT_CODEX if self.provider == "codex" else {}).get(parsed[0], _NEXT.get(parsed[0]))
            if parsed[0] in {"/repo", "/escopo"} and not parsed[1]:
                following = None  # It only showed the current place, with its own next step.
            if result is not False and _rich() and following:
                emit(Line(following, "muted"))
            return result
        except KeyboardInterrupt:
            emit(Note(_CANCELLED.get(action, "Command cancelled."), "warn"))
            return None

    def execute_command(self, command: str, value: str, *, authorized: bool = False):
        return terminal_dispatch.execute_command(self, command, value, authorized=authorized)

    def _unlink_case(self, why: str, back: str) -> None:
        """Say that the selected case no longer applies, and how to come back to it."""
        if self.investigation_id:
            from .investigation_ui import short_case
            emit(Note(f"O caso {short_case(self.investigation_id)} foi desvinculado ({why}). Para voltar: "
                      f"{back} {_safe(self.investigation_id)}.", "info"))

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
            self._unlink_case("o repositório mudou" if candidate != self.repo else "o escopo mudou",
                              f"/repo {_path_label(self.repo)} e /caso" if candidate != self.repo
                              else f"/escopo {_path_label(self.scope)} e /caso")
            self.repo, self.scope, self.audit_id = candidate, target, None
            self.investigation_id = None
            self.clear_navigation()
            restart_chat(self.chat, english=True)
        elif not self.use_sources:
            restart_chat(self.chat, english=True)
        self.use_sources = True


def _initial_command(state: Session, command: tuple[str, str], console, *, authorized: bool) -> bool:
    """Use the same consent reader as the next turn, keeping script exit codes intact."""
    reader = nullcontext()
    interactive = False
    if not state.one_shot:
        from . import console_ui
        # TERM=dumb disables the visual editor, but the operator still has a prompt.
        interactive = console is not None or console_ui.interactive_terminal()
        reader = console_ui.active(console)
    try:
        with reader:
            if command[0] == "_development":
                return state.execute(command[1]) is False
            with git_cache.during(state.git_cache):
                return state.execute_command(*command, authorized=authorized) is False
    except EOFError:
        raise ValueError("Input closed before confirmation. Nothing was sent.") from None
    except (LedgerError, ValueError, OSError, RuntimeError) as exc:
        if not interactive:
            raise
        emit(*_error_blocks(exc, state.repo))
        if console is not None:
            console.mark_error(not isinstance(exc, Cancelled))
    except KeyboardInterrupt:
        if not interactive:
            raise
        emit(Note(_CANCELLED.get(command[0], "Command cancelled."), "warn"))
    finally:
        state.reviewed = None  # --yes-i-reviewed applies only to the initial /testar or /aplicar.
        if authorized:
            state.chat.approved = False
    return False


def session(*, data_dir: Path | None = None, provider: str = "codex", model: str = DEFAULT_MODELS["codex"],
            blue: bool = False, skill: str | None = None, budget: int = 32_000, scope: str | None = None,
            repo: Path | None = None, command: tuple[str, str] | None = None, keep_open: bool = False,
            authorized: bool = False, include_config: bool = False, case_id: str | None = None,
            reviewed: str | None = None, effort: str | None = None) -> int:
    """Run the same command dispatcher for the interactive bar and script input."""
    state = Session(data_dir=(data_dir or Path(".anaconda")).absolute(), provider=provider, model=model,
                    blue=blue, skill=skill, budget=budget, include_config=include_config, reviewed=reviewed, effort=effort)
    if scope is not None:
        scope = typed_scope(repo or Path.cwd(), scope)
    if command and command[0] == "/criar":
        state.repo = (repo or Path.cwd()).expanduser().resolve()
    elif repo is not None:
        state.select_repository(repo, scope)
    elif scope is not None:
        state.scope, state.use_sources = scope, True
    root = None
    if command is None:
        root, welcome_state = repository_context(state.repo)
    elif repo is None and scope is None and (keep_open or command[0] not in {
            "/ajuda", "/login", "/doctor", "/sair", "/benchmark", "/minimizar", "/ochiai", "/modelos", "/modelo",
            "/skill", "/compact", "/context-window"}):
        try:
            root = repository_root(state.repo)
        except ValueError:
            pass  # Commands that work outside Git remain available.
    if root is not None and repo is None and scope is None:
        state.scope = state.repo.resolve().relative_to(root).as_posix()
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
    console = interactive_console(completion_commands()) if command is None or keep_open else None
    if command is not None:
        state.one_shot = not keep_open
        finished = _initial_command(state, command, console, authorized=authorized)
        if not keep_open and command[0] == "/retomar" and state.page:
            print("Acrescente --console ao comando retomar para manter a sessão aberta.")
        if finished or not keep_open:
            return 0
        welcome_state = repository_state(state.repo)
    if console:
        state.clear_input_history = console.clear_history
        console.welcome(state.repo, state.scope, state.model, provider=state.provider, after_command=command is not None)
    else:
        print("ANACONDA · " + tr("Software engineering and defensive review"))
        if command is None:
            for name, purpose in first_steps(state.provider):
                print(f"  {tr_usage(name):<18} {tr(purpose)}")
        for label, value in (("Repository", _path_label(state.repo)), ("Scope", _path_label(state.scope)),
                             ("Model", _safe(state.model))):
            print(f"{tr(label)}: {value}")
    if state.effort:
        from .model_ui import effort_blocks
        emit(*effort_blocks(state.effort))
    if welcome_state == "none":
        emit(Note("No Git repository here. Use /repo PATH or type “List local repositories”.", "warn"))
    elif welcome_state == "empty":
        emit(Note("This repository has no commits. Create an initial commit before inspecting sources.", "warn"))
    from . import console_ui
    from .context_window import indicator
    with console_ui.active(console):  # confirmations read through the console (Ctrl+C cancels them)
        try:
            while True:
                meter = indicator(state)
                focus = " | " + tr(f"Focus {state.skill}") if state.skill in SKILLS else ""
                line = (console.read(state.repo, state.scope, state.model, paths=path_completion.kept(state),
                                     provider=state.provider, sources=state.use_sources, blue=state.blue,
                                     scope_root=state.indexed_directory, model_ids=state.model_ids,
                                     model_efforts=state.model_efforts, effort=state.effort, context_indicator=meter,
                                     skill=state.skill, choosing_model=state.choosing_model,
                                     repository_choices=state.repository_choices, load_paths=lambda: path_completion.load(state))
                        if console else input(f"\n{tr(meter)}{focus} | {tr_usage('/context-window')} | /skill\nanaconda> "))
                try:
                    if state.execute(line) is False:
                        return 0
                    if console:
                        console.mark_error(False)
                except (LedgerError, ValueError, OSError, RuntimeError) as exc:
                    emit(*_error_blocks(exc, state.repo))
                    if console:
                        console.mark_error(not isinstance(exc, Cancelled))
        except EOFError:
            emit(Line("\nSession closed.", "muted"))
            return 0
        except KeyboardInterrupt:
            emit(Line("\nSession interrupted.", "muted"))
            return 130
