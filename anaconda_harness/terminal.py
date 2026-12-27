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
    asked_actions, git_cache, motion, moved_profile, nearby, path_completion, providers, repository_actions, retry_line, source_offer, stray_input, terminal_chat,
    prompt_privacy, terminal_dispatch, terminal_history, terminal_slice, theme,
)
from .commands import first_steps, parse_command
from .choice_ui import Picker
from .conversation import ChatSettings, Conversation, GitScope, SourceContext
from .development_intent import keep_local, request_intent
from .display import Cancelled, activity, print_answer, repository_hint, safe_text as _safe
from .i18n import say, tr, usage as tr_usage
from .inspection import repository_report
from .languages import filter_argument, language_for
from .local_tools import doctor
from .locking import patient
from .path_spelling import directory_scope, from_root, typed_scope, within_directory
from .policy import policy_for
from .privacy import display_path, privacy_flags
from .reader import LookupCache, RevisionChanged, read_source
from .review import (
    DEFAULT_MODELS, DESTINATIONS, ProviderError, SKILLS, validate_settings,
)
from .snapshot import head_kind, inventory, read_inventory, repository_context, repository_root, repository_state
from .theme import Field, Line, Meter as Meter, Note, Spans, Title, emit
from .triage import AstCache, _capture_order
from .workflow import prior_git_blobs

from .terminal_chat import _answer_blocks
from .terminal_dispatch import initial_command as _initial_command
from .terminal_reports import (
    _CONTEXT_BEFORE, _TAB, _analysis_blocks, _batch_lines, _closing, _forensic_blocks, _nothing_analyzed, _numbered_fragments,
    _privacy_reason as _privacy_reason, _program, _screen_markdown as _screen_markdown,
    _screen_report as _screen_report, _search_fragments as _search_fragments, _show_index, _show_plan,
    _batch_hint, _show_policy, _show_privacy, _skipped_notes, code_fragments as code_fragments,
)
from .terminal_views import (
    _CANCELLED, _IDENTITY, _IDENTITY_AGAIN, _NEXT, _NOTHING_FOUND, _NOTHING_SENT, _plan_hints,
    _SEND_PROMPT, _argument, _count, _doctor_screen, _doctor_verdict, _error_blocks, _fields,
    _help as _help, _numbered, _path_label, _read_reference,
    _rich, _size, _usage as _usage, _when as _when, _working, client_missing, completion_commands, restart_chat,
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
    picker: Picker | None = field(default=None, init=False, repr=False, compare=False)
    inline_choices: bool = field(default=False, init=False, repr=False, compare=False)
    repository_choices: tuple[Path, ...] = field(default=(), init=False, repr=False, compare=False)
    repository_query: str = field(default="", init=False, repr=False, compare=False)
    local_checkout: Path | None = field(default=None, init=False, repr=False, compare=False)
    git_cache: git_cache.GitCache = field(default_factory=git_cache.GitCache, init=False, repr=False, compare=False)
    search_page: tuple | None = field(default=None, init=False, repr=False, compare=False)  # (search, next page, commit)
    local_scope: str | None = field(default=None, init=False, repr=False, compare=False)
    model_efforts: dict[str, tuple[str, ...]] = field(default_factory=dict, init=False, repr=False, compare=False)
    model_defaults: dict[str, str | None] = field(default_factory=dict, init=False, repr=False, compare=False)
    model_windows: dict[str, tuple[int | None, int | None]] = field(default_factory=dict, init=False, repr=False, compare=False)
    budget: int = 32_000
    data_dir: Path = field(default_factory=lambda: Path.cwd() / ".anaconda")
    paths: tuple[str, ...] = ()
    tab_paths: tuple[str, ...] = field(default=(), init=False, repr=False, compare=False)
    told_again: bool = field(default=False, init=False, repr=False, compare=False)
    failed_line: str = field(default="", init=False, repr=False, compare=False)  # what "tente de novo" repeats
    cancelled: bool = field(default=False, init=False, repr=False, compare=False)  # Ctrl+C stopped the present line
    tab_state: path_completion.MenuState | None = field(default=None, init=False, repr=False, compare=False)
    tab_filter: tuple[tuple[str, ...], path_completion.MenuState | None] = field(default=((), None), init=False, repr=False, compare=False)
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
    last_answer: str = field(default="", repr=False)  # for /copiar
    answer_sources: terminal_chat.AnswerSources | None = field(default=None, init=False, repr=False, compare=False)
    apply_offered: bool = field(default=False, init=False, repr=False, compare=False)
    applied_code: tuple | None = field(default=None, init=False, repr=False, compare=False)  # what `aplique isso` wrote, for `desfaça`
    transcript: list = field(default_factory=list, init=False, repr=False, compare=False)  # for /copiar conversa, in memory only
    started: float = field(default_factory=time.monotonic)
    identity_warned: bool = False  # the inconclusive-identity warning was shown in full once
    effort: str | None = None
    _login_effort: tuple[str, str] | None = field(default=None, init=False, repr=False, compare=False)

    def chat_settings(self) -> ChatSettings:
        return ChatSettings(self.provider, self.model, self.blue, self.skill, self.budget, self.effort)

    def clear_answer(self) -> None:
        self.last_answer = ""
        self.answer_sources = None

    @property
    def choosing_model(self) -> bool:
        return self.picker is not None and self.picker.kind in {"model", "effort-model"}

    def clear_model_catalog(self) -> None:
        self.picker = None
        self.model_ids = ()
        self.model_efforts.clear()
        self.model_defaults.clear()
        self.model_windows.clear()

    def reset_models(self) -> None:
        self.clear_model_catalog()
        self.effort = None
        self._login_effort = None

    def failed_codex_login(self, provider: str, model: str, effort: str | None) -> None:
        pending = self._login_effort
        if self.inline_choices and not self.one_shot and provider == self.provider == "codex" and self.model == model:
            if effort is not None:
                pending = (model, effort)
            elif pending is not None and pending[0] != model:
                pending = None
        else:
            pending = None
        self.reset_models()
        self._login_effort = pending

    def recover_codex_login_effort(self) -> bool:
        pending, self._login_effort = self._login_effort, None
        if (pending is None or not self.inline_choices or self.one_shot or self.provider != "codex"
                or self.model != pending[0] or self.effort is not None):
            return False
        self.effort = pending[1]
        return True

    def chat_source(self) -> GitScope | None:
        if self.use_sources:
            return GitScope(self.repo, self.scope, self.data_dir, self.slice_line, self.include_config)
        return None

    def preview_prompt(self, question: str, *, include_tokens: bool = False) -> None:
        return terminal_chat.preview_prompt(self, question, include_tokens=include_tokens)

    def confirm_sources(self, context: SourceContext | None) -> bool:
        fields = Field("Chat destination", DESTINATIONS[self.provider]), Field("Model", _safe(self.model), data=True)
        if context is not None:
            terminal_chat.show_sources(self, context, fields)
            if self.chat.history:
                emit(Note(f"Previous questions and answers of this chat go too: {len(self.chat.history)}.", "info"))
        else:
            emit(*fields)
        question = ("Use these sources for this chat?" if context is not None
                    else "Send this question and the chat history?")
        emit(Spans((("title", question),)))
        return _confirm_send()

    def ask(self, question: str, *, authorized: bool = False):
        prompt_privacy.check(question)
        if not client_present(self.provider):  # before any confirmation: nothing could be sent anyway
            raise ValueError(client_missing(self.provider))
        question = terminal_chat.without_repetition(self, question)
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
        from .live_code import showing
        with _working(label, prompt=True) as waiting, showing(waiting):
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
        if result.get("answer_withheld") or prompt_privacy.sensitive(result["answer"]):
            self.clear_answer()
            terminal_chat.show_once(result, withheld=True)
            return
        terminal_chat.remember(self, question, result)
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
        terminal_chat.offer_to_apply(self)
        if reason := (result.get("provider_execution") or {}).get("receipt_error"):
            emit(Note(f"A resposta está completa, mas o recibo dela não foi gravado: {reason}.", "warn"))
        self.identity_warned = self.identity_warned or inconclusive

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
        self.tab_state = None
        self.tab_filter = (), None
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
            raise ValueError(f"A linha {requested_line} passa do fim do arquivo: a última é a {result['total_lines']}." if result["total_lines"] else "O arquivo está vazio.")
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
        state = path_completion.menu_state(self, location) if refresh_index and filters else None
        with _working(waiting[command]) if command in waiting else nullcontext():
            result = self.repository_action(action, repo=location, scope=self.lookup_scope(location), **values)
        if refresh_index:
            self.indexed_directory = result["scope"]
            self.paths = tuple(entry["path"] for entry in result["files"])
            if state is not None and state.revision == (Path(result["repository"]), result["commit"]):
                self.tab_filter = self.paths, state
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
        elif command == "/privacidade":
            _show_privacy(result, self.one_shot)
        else:
            {"/indexar": _show_index, "/politica": _show_policy}[command](result)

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
        if argument:
            settings["from_line"] = int(argument)
        if command == "/plano":
            plan = self.repository_action("plan", **settings)
            _show_plan(plan, self.one_shot)
            allowed = self._plan_secrets(settings)
            if plan["selected"] and _rich() and not self.one_shot:
                emit(*_plan_hints(self.provider, settings.get("from_line"), allowed))
        else:
            providers.get(self.provider).require_audit()
            preview = self.repository_action("privacy", **settings)
            blocks = [Line(""), Field("Destino", DESTINATIONS[self.provider]), Field("Modelo", _safe(self.model), data=True),
                      Field("Repositório", _path_label(self.repo)), Field("Histórico local", _path_label(self.data_dir)),
                      _program(self.blue)]
            if self.skill:
                blocks.append(Field("Foco", self.skill))
            if self.lenses:
                blocks.append(Field("Lentes", ", ".join(self.lenses)))
            emit(*blocks)
            _show_privacy(preview, self.one_shot)
            if not preview["allowed_to_send"]:
                raise ValueError("Lote bloqueado. Confira a seleção, /politica e /privacidade.")
            if not authorized and not _confirm_send():
                raise Cancelled(_NOTHING_SENT)
            with motion.Waiting(f"Reviewing with {self.provider}"):
                result = self.repository_action("audit", **settings, expected_selection=preview["selection_id"])
            self.audit_id = result.get("audit_id")
            terminal_dispatch.show_report(self, result)
            return None if result.get("findings") else "clean"

    def _plan_secrets(self, settings: dict) -> bool:
        """After /plano: name the planned files a possible secret would block (the local /privacidade check)."""
        try:
            preview = self.repository_action("privacy", **settings)
        except (LedgerError, ValueError, OSError, RuntimeError):
            return False  # the plan is already on screen; /privacidade reports the reason
        selected = set(preview.get("selected", ()))  # not the synthetic focus text the preview also checks
        paths = list(dict.fromkeys(_safe(flag["path"]) for flag in preview.get("flags", [])
                                   if flag["path"] in selected))
        if paths:
            message = tr(f"{_count(len(paths), 'arquivo', 'arquivos')} com possível segredo "
                         f"{'bloqueia' if len(paths) == 1 else 'bloqueiam'} o envio: {{}}.")
            emit(Note(message.format(", ".join(paths)), "warn", data=True))
        return bool(preview.get("allowed_to_send"))

    def configure_review(self, command, arg):
        from .review_options import configure
        configure(self, command, arg)
        if command in {"/modelo", "/esforco"} and arg and not self.picker:
            self._login_effort = None
        if not self.inline_choices or not arg or self.picker or command not in {"/modelo", "/esforco", "/skill"}:
            return
        from . import console_preferences
        try:
            if command == "/skill":
                console_preferences.save_skill(self.data_dir, self.provider, self.skill)
            else:
                console_preferences.save_model(self.data_dir, self.provider, self.model, self.effort)
        except (LedgerError, OSError, ValueError):
            emit(Note("Could not save this choice. It still applies to this session.", "warn"))

    def _saved_choices(self) -> dict:
        from . import console_preferences
        try:
            return console_preferences.load(self.data_dir, self.provider)
        except (LedgerError, OSError, ValueError):
            emit(Note("Could not load saved choices. Using the current settings.", "warn"))
            return {}

    def restore_effort(self) -> None:
        """A login or checkpoint can select the model independently of console preferences."""
        if self.inline_choices and self.provider == "codex" and self.effort is None:
            saved = self._saved_choices()
            if saved.get("model") == self.model:
                self.effort = saved["effort"]

    def restore_choices(self, *, model: bool = True, skill: bool = True) -> None:
        """Only interactive selections persist. Explicit startup options take precedence."""
        saved = self._saved_choices()
        if model and "model" in saved:
            self.model = saved["model"]
            if self.effort is None:
                self.effort = saved["effort"]
        if skill and "skill" in saved:
            self.skill = saved["skill"]

    def local_analysis(self, command, arg):
        if command == "/fatiar":
            return terminal_slice.show(self, arg)
        values, arg = filter_argument(arg)
        if values and arg is not None:
            arg = _argument(arg, preserve_spaces=True)
            if arg is None:
                raise terminal_dispatch._usage_error(command, one_shot=self.one_shot, extra=False)
        scope = self.scope
        if arg is not None and arg.isascii() and arg.isdecimal():
            if len(arg) > 18:
                raise ValueError("Orçamento de análise inválido.")
            values["review_bytes"] = int(arg)
        elif arg is not None:
            scope = typed_scope(self.repo, arg)
            if self.scope != "." and scope != self.scope and not scope.startswith(self.scope + "/"):
                if head_kind(repository_root(self.repo), scope) is None:
                    raise nearby.not_found(self, scope)
                raise ValueError("O caminho está fora do escopo selecionado. Consulte /escopo.")
        if scope == "." and self.scope == ".":
            scope = directory_scope(repository_root(self.repo), self.repo.resolve())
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
            blocks = [Spans((("title", summary),))] if scanned else []
            blocks.append(Spans((("", tr("Analysis ID") + ": "), ("accent", self.audit_id))))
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
            if scanned:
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
        if not within_directory(scope, directory_scope(root, self.repo.resolve())):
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
            if scope in index.resolution_paths and result.get("read_count") == 1:
                return {key: [scope] for key in ("privacy", "syntax_error") if result["coverage"]["skipped"].get(key)}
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

    def execute(self, line: str, *, interactive: bool = True):
        """Ctrl+C cancels the line in a live console and propagates to the caller in a script."""
        line = stray_input.whole_characters(line).strip()
        if prompt_privacy.sensitive_entry(line) or prompt_privacy.sensitive_entry(self.failed_line):
            self.failed_line = ""
            raise prompt_privacy.SensitivePrompt()
        if self.failed_line and retry_line.asked(line):
            line = self.failed_line
            emit(Line(tr("Repeating: ") + retry_line.shown(line), "muted", data=True))
        pending = self.failed_line
        if not (pending and line.startswith("/login")):  # a login that fails is a step of the question that waits for it
            self.failed_line = line
        try:
            with git_cache.during(self.git_cache):
                result, command = self._execute(line, interactive=interactive)
        except prompt_privacy.SensitivePrompt:
            self.failed_line = ""
            raise
        if not line:
            self.failed_line = pending
        elif not self.cancelled and self.failed_line:
            self.failed_line = retry_line.after_success(line, pending, command)
        self.cancelled = False
        return result

    def _execute(self, line: str, *, interactive: bool = True) -> tuple[object, str | None]:
        """Return the result and the command typed, excluding prose and numeric menu choices."""
        if self.repository_choices and line.isdecimal():
            from .development_flow import select_checkout
            self.failed_line = self.repository_query
            self.commands_run += 1
            try:
                return select_checkout(self, line), None
            except KeyboardInterrupt:
                if not interactive:
                    raise
                self.cancelled = True
                emit(Note("Repository selection cancelled.", "warn"))
                return None, None
        self.repository_choices = ()
        self.repository_query = ""
        parsed = None if " " in line and asked_actions.find(line) else parse_command(line)
        choice = None
        if self.picker and not parsed:
            try:
                choice = self.picker.command(line)
            except ValueError:
                # A prefix cannot be replayed safely once the user has left this menu.
                self.failed_line = {
                    "model": "/models", "effort-model": "/effort",
                    "effort": f"/effort {self.picker.model}", "skill": "/skill",
                }[self.picker.kind]
                raise
        if choice:
            line = self.failed_line = choice
            parsed = parse_command(line)
        elif self.picker and not line:
            self.picker = None
            emit(Line("Selection cancelled. Settings unchanged.", "muted"))
            return None, None
        if not choice and (not parsed or parsed[0] not in {"/modelo", "/esforco", "/skill"}):
            self.picker = None
        line = terminal_chat.without_repetition(self, line) if parsed is None else line
        line = from_root(line, self.repo, question=True) if parsed is None else line
        if line and (parsed is None or parsed[0] != "/sair"):
            self.commands_run += 1
        action = parsed[0] if parsed else "/perguntar"
        try:
            if parsed is None and line:
                from . import finding_request, patch_follow_up
                if (done := asked_actions.answered(self, line)) is not None:
                    return (None if done else False), None
                if patch_follow_up.asks(line) or finding_request.mentions(line):
                    from .development_flow import continue_request
                    action = "/implementar"
                    if continue_request(self, line):
                        return None, None
                    action = "/perguntar"
                if request_intent(line, parsed) is None and request_intent(marked := patch_follow_up.with_marked_names(self, line), parsed):
                    line = marked  # a question goes to the model as it was typed
            if intent := request_intent(line, parsed):
                from .development_flow import handle_request
                action = "/implementar" if intent.action in {"implement", "preview"} else "/buscar"
                return handle_request(self, line, intent), None
            if parsed is None:
                if line and not stray_input.explained(self, line):
                    keep_local(line)
                    source_offer.check_repository(self, line)
                    self.ask(finding_request.question(self, line))
                return None, None
            result = self.execute_command(*parsed)
            following = _NEXT.get(parsed[0])
            if parsed[0] in {"/repo", "/escopo"} and not parsed[1]:
                following = None  # It only showed the current place, with its own next step.
            if parsed[0] == "/auditar" and result == "clean":
                following = _NOTHING_FOUND
            if result is not False and _rich() and following:
                emit(Line(following, "muted"))
            return result, None if choice else parsed[0]
        except KeyboardInterrupt:
            if not interactive:
                raise
            emit(Note(_CANCELLED.get(action, "Command cancelled."), "warn"))
            self.cancelled = True
            return None, None

    def execute_command(self, command: str, value: str, *, authorized: bool = False):
        prompt_privacy.check(value)
        # Report commands can resolve a private project or list private Git paths before filtering.
        with git_cache.during(git_cache.GitCache()) if command in {"/comparar", "/relatorio", "/exportar"} else nullcontext():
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
        subdir = directory_scope(root, candidate)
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


def session(*, data_dir: Path | None = None, provider: str = "codex", model: str | None = None,
            blue: bool = False, skill: str | None = None, budget: int = 32_000, scope: str | None = None,
            repo: Path | None = None, command: tuple[str, str] | None = None, keep_open: bool = False,
            authorized: bool = False, include_config: bool = False, case_id: str | None = None,
            reviewed: str | None = None, effort: str | None = None) -> int:
    """Run the same command dispatcher for the interactive bar and script input."""
    state = Session(data_dir=(data_dir or Path(".anaconda")).absolute(), provider=provider,
                    model=model if model is not None else DEFAULT_MODELS[provider],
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
            "/skill", "/esforco", "/compact", "/context-window", "/privado", "/cofre"}):
        try:
            root = repository_root(state.repo)
        except ValueError:
            pass  # Commands that work outside Git remain available.
    if root is not None and repo is None and scope is None:
        state.scope = directory_scope(root, state.repo.resolve())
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
    state.inline_choices = getattr(console, "inline_choices", False) is True
    resuming = command is not None and command[0] == "/retomar"
    check_profile = state.inline_choices and (not command or command[0] not in {"/privado", "/cofre", "/sair"})
    profile_ready = False
    if check_profile:
        from . import console_ui
        try:
            with console_ui.active(console), patient():
                profile_ready = moved_profile.offer(state.data_dir)
        except EOFError:
            emit(Line("\nSession closed.", "muted"))
            return 0
        if profile_ready and not resuming and (model is None or skill is None):
            state.restore_choices(model=model is None, skill=skill is None)
    if effort is not None and model is None and not resuming:
        from .codex_models import validate_effort
        validate_effort(provider, state.model, effort)
    if command is not None:
        state.one_shot = not keep_open
        finished = _initial_command(state, command, console, authorized=authorized)
        if not keep_open and command[0] == "/retomar" and state.page:
            say("Acrescente --console ao comando retomar para manter a sessão aberta.")
        if finished or not keep_open:
            return 0
        if resuming:
            if effort is not None:
                from .codex_models import validate_effort
                validate_effort(state.provider, state.model, effort)
                state.effort = effort
            elif profile_ready:
                state.restore_effort()
        welcome_state = repository_state(state.repo)
    if console:
        state.clear_input_history = console.clear_history
        console.welcome(state.repo, state.scope, state.model, provider=state.provider, after_command=command is not None,
                        effort=state.effort, skill=state.skill)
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
        show_value = not state.inline_choices or (command is not None and not state.picker)
        if blocks := effort_blocks(state.effort, show_value=show_value):
            emit(*blocks)
    if welcome_state == "none":
        emit(Note("No Git repository here. Use /repo PATH or type “List local repositories”.", "warn"))
    elif welcome_state == "empty":
        emit(Note("This repository has no commits. Create an initial commit before inspecting sources.", "warn"))
    from . import console_ui
    from .context_window import indicator
    # Confirmations read through the console (Ctrl+C cancels them), and a second console of the project waits for its turn.
    with console_ui.active(console), patient() if console else nullcontext():
        try:
            if console and not check_profile:
                moved_profile.offer(state.data_dir)
            while True:
                meter = indicator(state)
                focus = " | " + tr(f"Focus {state.skill}") if state.skill in SKILLS else ""
                try:
                    line = (console.read(state.repo, state.scope, state.model, paths=path_completion.kept(state),
                                         provider=state.provider, sources=state.use_sources, blue=state.blue,
                                         scope_root=state.lookup_scope(state.local_checkout or state.repo), model_ids=state.model_ids,
                                         model_efforts=state.model_efforts, effort=state.effort, context_indicator=meter,
                                         skill=state.skill, choosing_model=state.choosing_model, picker=state.picker,
                                         repository_choices=state.repository_choices, menu=path_completion.Menu(state))
                            if console else prompt_privacy.read_line(f"\n{tr(meter)}{focus} | {tr_usage('/context-window')} | /skill\nanaconda> "))
                except prompt_privacy.SensitivePrompt as exc:
                    state.failed_line = ""
                    emit(*_error_blocks(exc, state.repo))
                    if console:
                        console.mark_error(True)
                    continue
                try:
                    if state.execute(line) is False:
                        return 0
                    if console:
                        console.mark_error(False)
                except (LedgerError, ValueError, OSError, RuntimeError) as exc:
                    emit(*_error_blocks(exc, state.repo))
                    if console:
                        console.mark_error(not isinstance(exc, Cancelled))
                        if (not state.picker and not isinstance(exc, prompt_privacy.SensitivePrompt) and console.bring_back(state.failed_line)
                                and _rich() and (isinstance(exc, Cancelled) or not state.told_again)):
                            state.told_again = True
                            emit(Line("Press the up arrow to bring this text back." if line.startswith("/") else
                                      "Type try again to repeat this, or press the up arrow to edit it.", "muted"))
                finally:
                    del line
        except EOFError:
            emit(Line("\nSession closed.", "muted"))
            return 0
        except KeyboardInterrupt:
            emit(Line("\nSession interrupted.", "muted"))
            return 130
