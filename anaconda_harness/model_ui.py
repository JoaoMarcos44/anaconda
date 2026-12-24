"""List Codex models and resolve only selections made from this session's list."""
from .display import safe_text as _safe
from .i18n import word
from .review import validate_settings
from .theme import Commands, Field, Line, Note, Title, emit


def effort_blocks(effort):
    blocks = [Field("Requested effort", effort or "Codex default")]
    if effort == "persistent":
        blocks.append(Note("Persistent can use more tokens and run for up to 24 hours. Press Ctrl+C to cancel.", "warn"))
    return blocks


def show_models(session):
    session.model_ids = ()
    session.model_efforts.clear()
    session.model_windows.clear()
    if session.provider != "codex":
        emit(Note("The catalog is available through Codex. Use /provider codex to switch "
                  "or select a model manually with /model ID.", "info"))
        return

    from .codex_models import catalog

    models = catalog()["models"]
    blocks = [Title("OpenAI models", note="Codex · ChatGPT login"),
              Field("Selected model", _safe(session.model))]
    if session.effort:
        blocks.extend(effort_blocks(session.effort))
    rows = []
    for number, model in enumerate(models, 1):
        default = model["default_reasoning_effort"]
        efforts = ", ".join(_safe(level) + (f" ({word('default')})" if level == default else "")
                            for level in model["reasoning_efforts"])
        rows.append((f"{number}. {_safe(model['id'])}", efforts or "No levels reported"))
    if rows:
        blocks.extend((Title("Reasoning levels", level=2), Commands(tuple(rows), column=23, stack=True),
                       Line("Use /model N or /model ID in this session. In the shell, use --model ID.", "muted"),
                       Line("Set a level with /effort LEVEL or /model N LEVEL. Reset it with /effort auto.", "muted"),
                       Line("Use /context-window for model limits or /help effort for examples.", "muted"),
                       Line("To open the console with this list, run anaconda --console models.", "muted")))
    else:
        blocks.append(Note("No models were listed by Codex.", "info"))
    blocks.append(Line("The catalog can be cached. Listing a model does not verify account access.", "muted"))
    emit(*blocks)
    session.model_ids = tuple(model["id"] for model in models)
    session.model_efforts = {model["id"]: tuple(model["reasoning_efforts"]) for model in models}
    session.model_windows = {
        model["id"]: (model.get("context_window"), model.get("max_context_window"))
        for model in models if "context_window" in model or "max_context_window" in model
    }


def resolve_model(session, value):
    if value.isascii() and value.isdecimal():
        number = value.lstrip("0") or "0"
        if len(number) <= len(str(len(session.model_ids))):
            index = int(number) - 1
            if 0 <= index < len(session.model_ids):
                return session.model_ids[index]
        raise ValueError("That number is outside this session's list. Run /models and choose a listed number.")
    return value


def configure_model(session, command, arg):
    """Apply a model and its requested effort together, after validating both."""
    model, effort = session.model, session.effort
    if command == "/modelo":
        if not arg:
            show_models(session)
            return
        words = arg.split()
        if len(words) > 2:
            raise ValueError("Use /model ID [LEVEL] or /model N [LEVEL].")
        model = resolve_model(session, words[0])
        validate_settings(session.provider, model, session.blue, session.skill)
        if model != session.model:
            effort = None
        if len(words) == 2:
            effort = words[1].casefold()
    elif session.provider != "codex":
        raise ValueError("Use /provider codex before setting a reasoning level.")
    elif arg:
        effort = None if arg.casefold() == "auto" else arg.casefold()

    if effort is not None:
        from .codex_models import validate_effort
        validate_effort(session.provider, model, effort)
        if model in session.model_efforts and effort not in session.model_efforts[model]:
            raise ValueError("This reasoning level is missing from the model's catalog entry. Check /models.")
    session.model, session.effort = model, effort
    if command == "/modelo":
        emit(Note(f"Selected model: {_safe(model)}", "ok"))
    if command == "/esforco" or effort:
        emit(*effort_blocks(effort))
    if command == "/esforco" and not arg:
        levels = session.model_efforts.get(model, ())
        emit(Line(", ".join(levels) if levels else "Run /models to see the available levels.", "muted"))
