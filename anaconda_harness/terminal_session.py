"""Startup and input loop for an interactive or one-shot terminal session."""
from __future__ import annotations

from pathlib import Path

from . import terminal as t


def run(*, data_dir: Path | None = None, provider: str = "codex", model: str | None = None,
        blue: bool = False, skill: str | None = None, budget: int = 32_000, scope: str | None = None,
        repo: Path | None = None, command: tuple[str, str] | None = None, keep_open: bool = False,
        authorized: bool = False, include_config: bool = False, case_id: str | None = None,
        reviewed: str | None = None, effort: str | None = None) -> int:
    state = t.Session(data_dir=(data_dir or t.Path(".anaconda")).absolute(), provider=provider,
                      model=model if model is not None else t.DEFAULT_MODELS[provider],
                      blue=blue, skill=skill, budget=budget, include_config=include_config, reviewed=reviewed, effort=effort)
    if scope is not None:
        scope = t.typed_scope(repo or t.Path.cwd(), scope)
    if command and command[0] == "/criar":
        state.repo = (repo or t.Path.cwd()).expanduser().resolve()
    elif repo is not None:
        state.select_repository(repo, scope)
    elif scope is not None:
        state.scope, state.use_sources = scope, True
    root = None
    if command is None:
        root, welcome_state = t.repository_context(state.repo)
    elif repo is None and scope is None and (keep_open or command[0] not in {
            "/ajuda", "/login", "/doctor", "/sair", "/benchmark", "/minimizar", "/ochiai", "/modelos", "/modelo",
            "/skill", "/esforco", "/compact", "/context-window", "/privado", "/cofre"}):
        try:
            root = t.repository_root(state.repo)
        except ValueError:
            pass  # Commands that work outside Git remain available.
    if root is not None and repo is None and scope is None:
        state.scope = t.directory_scope(root, state.repo.resolve())
    if (repo is not None and scope is None and case_id is None and command
            and command[0] == "/caso-retomar" and command[1]):
        case_id = t._argument(command[1])
    if case_id is not None:
        from .investigation_ui import select_case
        if command and command[0] == "/caso-retomar" and command[1] and t._argument(command[1]) != case_id:
            raise ValueError("O ID de /caso-retomar difere de --case-id.")
        select_case(state, case_id, adopt_scope=scope is None)
    # Windows text pipelines can have a legacy encoding without box-drawing characters.
    if isinstance(t.sys.stdout, t.io.TextIOWrapper) and not t.sys.stdout.isatty():
        t.sys.stdout.reconfigure(errors="backslashreplace")
    console = t.interactive_console(t.completion_commands()) if command is None or keep_open else None
    state.inline_choices = getattr(console, "inline_choices", False) is True
    if console is None and (command is None or keep_open):
        from . import console_ui
        state.line_terminal = console_ui.interactive_terminal()
    resuming = command is not None and command[0] == "/retomar"
    check_profile = state.remember_choices and (not command or command[0] not in {"/privado", "/cofre", "/sair"})
    profile_ready = False
    needs_choices = model is None or skill is None or (provider == "codex" and effort is None)
    if check_profile:
        from . import console_ui
        try:
            with console_ui.active(console), t.patient():
                profile_ready = t.moved_profile.offer(state.data_dir)
        except EOFError:
            t.emit(t.Line("\nSession closed.", "muted"))
            return 0
        if profile_ready and not resuming and needs_choices:
            state.restore_choices(model=model is None, skill=skill is None)
    if effort is not None and model is None and not resuming:
        from .codex_models import validate_effort
        validate_effort(provider, state.model, effort)
    initial_question = ((console is not None or state.line_terminal) and keep_open
                        and command is not None and command[0] == "/perguntar")
    if initial_question:
        from .model_ui import effort_blocks
        mode = t.theme.mode()
        compact = mode.rich and mode.width < 50
        choices = effort_blocks(state.effort, compact=compact) if state.effort else []
        if compact and choices:
            # Give each field its own label column so longer focus names can fit.
            t.emit(*choices)
            choices = []
        choices.append(t.Field("Focus" if compact else "Active focus", state.skill or "general"))
        t.emit(*choices)
    finished = None
    if command is not None:
        state.one_shot = not keep_open
        finished = t._initial_command(state, command, console, authorized=authorized)
        if not keep_open and command[0] == "/retomar" and state.page:
            t.say("Acrescente --console ao comando retomar para manter a sessão aberta.")
        if finished or not keep_open:
            return 0
        if resuming:
            if profile_ready and finished is None and needs_choices:
                # No checkpoint was restored. Use the same choices as a normal console startup.
                state.restore_choices(model=model is None, skill=skill is None)
            if effort is not None:
                from .codex_models import validate_effort
                validate_effort(state.provider, state.model, effort)
                state.effort = effort
            elif profile_ready and finished is not None:
                state.restore_effort()
        welcome_state = t.repository_state(state.repo)
    notices = []
    effort_reported = initial_question or (
        command is not None and finished is False and command[0] in {"/provedor", "/modelo", "/modelos", "/esforco"}
        and (state.picker is None or
             not state.inline_choices and state.picker.kind in {"model", "effort-model"})
    )
    if command and command[0] == "/login" and finished is False and state.effort == "persistent":
        # Successful browser and device sign-in already show the retained level and its cost.
        login = (t._argument(command[1]) or "").casefold().split()
        effort_reported = bool(login) and login[-1] in {"entrar", "dispositivo"}
    if state.effort and not effort_reported:
        from .model_ui import effort_blocks
        show_value = not state.inline_choices or (command is not None and not state.picker)
        notices.extend(effort_blocks(state.effort, show_value=show_value))
    if welcome_state == "none":
        notices.append(t.Note("No Git repository here. Use /repo PATH or type “List local repositories”.", "warn"))
    elif welcome_state == "empty":
        notices.append(t.Note("This repository has no commits. Create an initial commit before inspecting sources.", "warn"))
    if console:
        state.clear_input_history = console.clear_history
        console.welcome(state.repo, state.scope, state.model, provider=state.provider, after_command=command is not None,
                        effort=state.effort, skill=state.skill, notices=notices)
    else:
        print("ANACONDA · " + t.tr("Software engineering and defensive review"))
        if command is None:
            for name, purpose in t.first_steps(state.provider, effort=state.line_terminal):
                print(f"  {t.tr_usage(name):<18} {t.tr(purpose)}")
        for label, value in (("Repository", t._path_label(state.repo)), ("Scope", t._path_label(state.scope)),
                             ("Model", t._safe(state.model))):
            print(f"{t.tr(label)}: {value}")
    if notices:
        t.emit(*notices)
    from . import console_ui
    from .context_window import indicator
    from .model_ui import effort_caption
    # Confirmations read through the console (Ctrl+C cancels them), and a second console of the project waits for its turn.
    with console_ui.active(console), t.patient() if console or state.line_terminal else t.nullcontext():
        try:
            if (console or state.line_terminal) and not check_profile:
                t.moved_profile.offer(state.data_dir)
            while True:
                meter = indicator(state)
                focus = " | " + t.tr(f"Focus {state.skill}") if state.skill in t.SKILLS else ""
                try:
                    line = (console.read(state.repo, state.scope, state.model, paths=t.path_completion.kept(state),
                                         provider=state.provider, sources=state.use_sources, blue=state.blue,
                                         scope_root=state.lookup_scope(state.local_checkout or state.repo), model_ids=state.model_ids,
                                         model_efforts=state.model_efforts, effort=effort_caption(state),
                                         context_indicator=meter,
                                         skill=state.skill, choosing_model=state.choosing_model, picker=state.picker,
                                         repository_choices=state.repository_choices, menu=t.path_completion.Menu(state))
                            if console else t.prompt_privacy.read_line(f"\n{t.tr(meter)}{focus} | {t.tr_usage('/context-window')} | /skill\nanaconda> "))
                except t.prompt_privacy.SensitivePrompt as exc:
                    state.failed_line = ""
                    t.emit(*t._error_blocks(exc, state.repo))
                    if console:
                        console.mark_error(True)
                    continue
                try:
                    if state.execute(line) is False:
                        return 0
                    if console:
                        console.mark_error(False)
                except (t.LedgerError, ValueError, OSError, RuntimeError) as exc:
                    t.emit(*t._error_blocks(exc, state.repo))
                    if console:
                        console.mark_error(not isinstance(exc, t.Cancelled))
                        if (not state.picker and not isinstance(exc, t.prompt_privacy.SensitivePrompt) and console.bring_back(state.failed_line)
                                and t._rich() and (isinstance(exc, t.Cancelled) or not state.told_again)):
                            state.told_again = True
                            t.emit(t.Line("Press the up arrow to bring this text back." if line.startswith("/") else
                                          "Type try again to repeat this, or press the up arrow to edit it.", "muted"))
                finally:
                    del line
        except EOFError:
            t.emit(t.Line("\nSession closed.", "muted"))
            return 0
        except KeyboardInterrupt:
            t.emit(t.Line("\nSession interrupted.", "muted"))
            return 130
