"""List Codex models and resolve only selections made from this session's list."""
from .commands import numbered_choice as model_by_number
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
    session.clear_model_catalog()
    if session.provider != "codex":
        emit(Note("The catalog is available through Codex. Use /provider codex to switch "
                  "or select a model manually with /model ID.", "info"))
        return

    from .codex_models import catalog

    models = catalog()["models"]
    blocks = [Title("OpenAI models", note="Codex · ChatGPT login"),
              Field("Selected model", _safe(session.model), data=True)]
    if session.effort:
        blocks.extend(effort_blocks(session.effort))
    rows = []
    listed = False
    for number, model in enumerate(models, 1):
        default = model["default_reasoning_effort"]
        efforts = ", ".join(_safe(level) + (f" ({word('default')})" if level == default else "")
                            for level in model["reasoning_efforts"])
        selected = model["id"] == session.model
        listed |= selected
        marker = "* " if selected else "  "
        rows.append((f"{marker}{number}. {_safe(model['id'])}", efforts or "No levels reported"))
    choosing = bool(rows) and not session.one_shot
    if rows:
        if not listed:
            blocks.append(Note("The selected ID is not in this catalog. Choose a listed model or use /model ID.", "info"))
        blocks.extend((Title("Models and reasoning levels", note="* selected" if listed else "", level=2),
                       Commands(tuple(rows), column=23, stack=True, data=True)))
        if choosing:
            blocks.append(Line("Use /model N LEVEL to set effort or /context-window to check limits.", "muted"))
        else:
            blocks.append(Line("Run anaconda --console models to choose a number or use --model ID.", "muted"))
    else:
        blocks.append(Note("No models were listed by Codex. Check /login or select a known model with /model ID.", "info"))
    blocks.append(Line("The catalog can be cached. Listing a model does not verify account access.", "muted"))
    if choosing:
        blocks.append(Line("Type a model number and press Enter. Press Enter alone to cancel.", "brand"))
    emit(*blocks)
    session.model_ids = tuple(model["id"] for model in models)
    session.choosing_model = choosing
    session.model_efforts = {model["id"]: tuple(model["reasoning_efforts"]) for model in models}
    session.model_windows = {
        model["id"]: (model.get("context_window"), model.get("max_context_window"))
        for model in models if "context_window" in model or "max_context_window" in model
    }


def resolve_model(session, value):
    if not (value.isascii() and value.isdecimal()):
        return value
    model = model_by_number(session.model_ids, value)
    if model is None:
        raise ValueError("That number is outside this session's list. Try a listed number or refresh with /models.")
    return model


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
        session.choosing_model = False
        emit(Field("Selected model", _safe(model), tone="ok", data=True))
    if command == "/esforco" or effort:
        emit(*effort_blocks(effort))
    if command == "/esforco" and not arg:
        levels = session.model_efforts.get(model, ())
        emit(Line(", ".join(levels) if levels else "Run /models to see the available levels.", "muted"))
