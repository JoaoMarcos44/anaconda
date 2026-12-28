"""Choose a Codex model and reasoning level without changing the chat mid-selection."""
import shutil

from . import theme
from .choice_ui import Picker
from .commands import effort_model_ref, numbered_choice as model_by_number
from .display import safe_text as _safe
from .i18n import tr, usage as tr_usage, word
from .review import ProviderError, validate_settings
from .theme import Commands, Field, Line, Note, Spans, Title, emit


EFFORT_HINTS = {
    "auto": "Follow Codex settings.",
    "none": "Skip extra reasoning for direct answers.",
    "minimal": "Make a quick edit or reformat a snippet.",
    "low": "Handle a small, well-defined change.",
    "medium": "Balance speed and depth for coding.",
    "high": "Trace a bug or plan a multi-file change.",
    "xhigh": "Check interactions and edge cases.",
    "max": "Work through complex design tradeoffs.",
    "ultra": "Spend more time on multi-step tasks.",
    "persistent": "Work up to 24 hours. Ctrl+C cancels.",
}

EFFORT_SUMMARIES = {
    "auto": "Use Codex settings",
    "none": "Direct answers",
    "minimal": "Quick edits",
    "low": "Small fixes",
    "medium": "Everyday coding",
    "high": "Debug across files",
    "xhigh": "Check edge cases",
    "max": "Design tradeoffs",
    "ultra": "Multi-step tasks",
    "persistent": "Up to 24 hours",
}
AUTO_GUIDE = "Use Codex settings and keep this chat."
PERSISTENT_NOTE = "Persistent can run up to 24 hours and use more tokens. Ctrl+C cancels."
_EFFORT_GUIDE = "Effort sets reasoning depth. Higher levels may cost time and tokens."
_NO_MODELS = "No models were listed by Codex. Check /login or select a known model with /model ID."
_UNLISTED = "Choose a listed model with /effort, or use /model ID for a custom model."


def interactive_model_guide(width):
    """Lead with the paired picker, then show how to select just a model."""
    compact = width < 64
    rows = (
        ("/effort", "Model and level" if compact else "Choose a model, then its reasoning level."),
        ("/effort 2 high", "Model 2, high effort" if compact else "Use high on model 2 when supported."),
        ("/help effort", "Compare levels" if compact else "Compare levels and learn when to use them."),
        ("/models", "Browse by number" if compact else "Browse models and their reasoning levels."),
        ("/model 1", "First listed model" if compact else "Select the first model from the latest list."),
        ("/model ID", "Use a known ID" if compact else "Select a known model ID directly."),
        ("/context-window", "Token limits" if compact else "Check the model's reported token limits."),
    )
    return [
        Title("Codex models", note="Choices are saved." if compact else "Confirmed choices are saved for this profile.",
              lead=False),
        Commands(rows, indent="" if compact else "  ", compact=compact),
        Line("Number + Enter to select. Esc cancels." if compact else
             "Type a number and press Enter. Press Enter alone to cancel.", "muted"),
        Line("Changing models starts a new chat."),
        Line("Changing effort keeps this chat."),
        Line("The catalog can be cached. Listing a model does not verify account access.", "muted"),
    ]


def interactive_effort_guide(mode, *, short):
    """Keep every level above the prompt, with the full guide available on demand."""
    from .codex_models import ASTRA

    levels = tuple((level, tr(hint) + ("  " + tr(f"{ASTRA} only") if level == "persistent" else ""))
                   for level, hint in EFFORT_HINTS.items())
    guide = [
        Title("Model and effort", note="Confirmed choices are saved for this profile.", lead=False),
        Line(_EFFORT_GUIDE),
        Commands((
            ("/effort", tr("Model, then level.") + " " + tr("Changing models starts a new chat.")),
            (f"/effort {ASTRA}", "Go straight to this model's reasoning levels."),
            ("/effort 2 high", "Model 2 on high. In the menu, 2 3 picks level 3."),
            ("/effort high", "Change just the level and keep your chat."),
            ("/effort auto", AUTO_GUIDE),
        )),
        Title("Reasoning levels", note="Available levels depend on the Codex catalog.", level=2),
        Commands(levels, data=True),
    ]
    # The input box and toolbar occupy five rows. Count after translation and wrapping.
    if not short or theme.render_text(guide, mode).count("\n") + 5 <= shutil.get_terminal_size().lines:
        return guide
    shortcuts = (("/effort", "Model and level"), ("/effort 2 high", "Model 2, high effort"))
    # Align with the shortcuts where possible. Let longer rows wrap individually.
    column = len(tr_usage("/effort 2 high")) if mode.width >= 38 else max(map(len, EFFORT_SUMMARIES))
    return [
        Title("Reasoning depth", note=tr_usage("/help effort all"), lead=False),
        Commands(shortcuts, indent="", compact=True),
        *(Spans((("accent", f"{level:<{column}}  "), ("", tr(hint)),
                 ("muted", "  Ctrl+C" if level == "persistent" else "")), hang=2)
          for level, hint in EFFORT_SUMMARIES.items()),
    ]


def effort_guide(*, one_shot=False, warned=False):
    hints = EFFORT_HINTS
    if warned:
        hints = {**hints, "persistent": "Keep working on a long task."}
    return [Line(_EFFORT_GUIDE),
            Commands(tuple(hints.items()), column=12, data=True),
            Line("Run anaconda --console effort to choose both settings." if one_shot else
                 "Available levels depend on the model. Use /effort to choose both.", "muted")]


def effort_caption(session):
    """Label the next send without confirming a level after a failed login."""
    if pending := session.pending_codex_effort:
        return f"{pending} ({word('pending')})"
    return session.effort


def effort_blocks(effort, *, show_value=True, compact=False, pending=None):
    label = "Effort" if compact else "Requested effort"
    if pending:
        label, effort = "Pending effort", pending
    blocks = [Field(label, effort or "auto", data=True)] if show_value else []
    if effort == "persistent":
        blocks.append(Note(PERSISTENT_NOTE, "warn"))
    return blocks


def _load_models(session):
    from .codex_models import catalog
    from .motion import Waiting

    session.clear_model_catalog()
    with Waiting("Loading Codex models"):
        models = catalog()["models"]
    session.model_ids = tuple(model["id"] for model in models)
    session.model_efforts = {model["id"]: tuple(model["reasoning_efforts"]) for model in models}
    session.model_defaults = {model["id"]: model.get("default_reasoning_effort") for model in models}
    session.model_windows = {
        model["id"]: (model.get("context_window"), model.get("max_context_window"))
        for model in models if "context_window" in model or "max_context_window" in model
    }


def _levels(session, model):
    default = session.model_defaults.get(model)
    return ", ".join(_safe(level) + (f" ({word('default')})" if level == default else "")
                     for level in session.model_efforts[model]) or tr("No levels reported")


def _level_choices(session, model):
    """The catalog already filtered unsupported levels and kept the client's order."""
    return ("auto", *session.model_efforts[model])


def _window(session, model):
    """Keep a maximum distinct from the model's reported context window."""
    window, maximum = session.model_windows.get(model, (None, None))
    if window:
        return tr(f"{window:,} tokens"), tr(f"max {maximum:,}") if maximum and maximum > window else ""
    return (tr(f"max {maximum:,} tokens") if maximum else ""), ""


def show_models(session, *, with_effort=False):
    if session.provider != "codex":
        session.clear_model_catalog()
        emit(Note("The catalog is available through Codex. Use /provider codex to switch "
                  "or select a model manually with /model ID.", "info"))
        return

    previous = session.picker
    returning = previous.model if with_effort and previous and previous.kind == "effort" else ""
    if not with_effort or not session.model_ids:
        _load_models(session)
    models = session.model_ids
    windows = tuple(_window(session, model) for model in models)
    levels = tuple(_levels(session, model) for model in models)
    choosing = bool(models) and not session.one_shot
    if choosing:
        session.picker = Picker("effort-model" if with_effort else "model", "Choose a model",
                                _EFFORT_GUIDE if with_effort else "Choose a model for this chat.",
                                models, levels, session.model, model=returning, effort=effort_caption(session) or "auto",
                                defaults=tuple(session.model_defaults.get(model) for model in models),
                                windows=windows, model_levels=tuple(_level_choices(session, model) for model in models))
        if session.inline_choices:
            return
    if with_effort:
        blocks = [Title("Choose a model", note="1/2")]
        if models:
            blocks.append(Line(_EFFORT_GUIDE))
    else:
        blocks = [Title("OpenAI models", note="Codex · ChatGPT login")]
    blocks.append(Field("Selected model", _safe(session.model), data=True))
    pending = session.pending_codex_effort
    if session.effort or pending:
        blocks.extend(effort_blocks(session.effort, pending=pending))
    rows = []
    listed = session.model in models
    for number, (model, efforts) in enumerate(zip(models, levels), 1):
        marker = "* " if model == session.model else "  "
        size, maximum = windows[number - 1]
        if size:
            efforts += "  |  " + size + (f" ({maximum})" if maximum else "")
        rows.append((f"{marker}{number}. {_safe(model)}", efforts))
    if rows:
        if not listed:
            blocks.append(Note("The selected ID is not in this catalog. Choose a listed model or use /model ID.", "info"))
        blocks.extend((Title("Models and reasoning levels", note="* selected" if listed else "", level=2),
                       Commands(tuple(rows), column=23, stack=True, data=True)))
        if with_effort:
            blocks.append(Line("Choose a model number to see its levels, or type N LEVEL to set both.", "muted"))
        elif choosing:
            blocks.append(Line("Use /model N LEVEL to set effort or /context-window to check limits.", "muted"))
        else:
            blocks.append(Line("Run anaconda --console models to choose a number or use --model ID.", "muted"))
    else:
        blocks.append(Note(_NO_MODELS, "info"))
        if with_effort:
            blocks.extend(effort_guide(warned=(pending or session.effort) == "persistent"))
    blocks.append(Line("The catalog can be cached. Listing a model does not verify account access.", "muted"))
    if choosing:
        blocks.append(Line("Type a model number and press Enter. Press Enter alone to cancel.", "brand"))
    emit(*blocks)


def _choose_effort(session, model):
    if model not in session.model_ids:
        raise ValueError(_UNLISTED)
    levels = _level_choices(session, model)
    current = (session.pending_codex_effort or session.effort or "auto") if model == session.model else None
    hints = tuple(tr(EFFORT_HINTS[level]) for level in levels)
    if (default := session.model_defaults.get(model)) in levels:
        hints = (tr(f"Follow Codex settings (listed default {default})."), *hints[1:])
    if not session.one_shot:
        session.picker = Picker("effort", "Choose effort", _EFFORT_GUIDE, levels, hints, current, model,
                                model_number=session.model_ids.index(model) + 1 if model.isdecimal() else None,
                                model_ids=session.model_ids,
                                summaries=tuple(tr(EFFORT_SUMMARIES[level]) for level in levels))
        if session.inline_choices:
            return
    rows = tuple((f"{'*' if level == current else ' '} {number}. {level}", hint)
                 for number, (level, hint) in enumerate(zip(levels, hints), 1))
    blocks = [Title("Choose effort", note="2/2"), Field("Model", _safe(model), data=True)]
    if current and current not in levels:
        blocks.append(Field("Unlisted effort", _safe(current), tone="warn", data=True))
    blocks.append(Commands(rows, column=17, data=True))
    if model != session.model and not session.one_shot:
        blocks.append(Line("Changing the model starts a new chat when you confirm.", "muted"))
    if session.one_shot:
        blocks.extend((Line("To choose a level in the console, run", "muted"),
                       Line(f"  anaconda --console effort {_safe(model)}", "brand")))
    else:
        blocks.append(Line("Type a level or number. Use back for models. Press Enter alone to cancel.", "brand"))
    emit(*blocks)


def resolve_model(session, value):
    if not (value.isascii() and value.isdecimal()):
        return value
    model = model_by_number(session.model_ids, value)
    if model is None:
        if session.one_shot and not session.model_ids:
            raise ValueError("Run anaconda --console models to choose a number or use --model ID.")
        raise ValueError("That number is outside this session's list. Try a listed number or refresh with /models.")
    return model


def configure_model(session, command, arg):
    """Apply a model and its requested effort together, after validating both."""
    model, effort = session.model, session.effort
    effort_menu = command == "/esforco"
    if effort_menu and session.provider != "codex":
        raise ValueError("Use /provider codex before setting a reasoning level.")
    if not arg:
        if not effort_menu:
            show_models(session)
        elif session.one_shot:
            emit(Field("Selected model", _safe(model), data=True), *effort_blocks(effort),
                 *effort_guide(one_shot=True, warned=effort == "persistent"))
        else:
            try:
                show_models(session, with_effort=True)
            except ProviderError as exc:
                pending = session.pending_codex_effort
                emit(Note(str(exc), "warn"), *effort_blocks(effort, pending=pending),
                     *effort_guide(warned=(pending or effort) == "persistent"))
        return
    words = arg.split()
    if len(words) > 2:
        if session.one_shot and not effort_menu:
            raise ValueError("Use anaconda --console --model ID [--effort LEVEL].")
        raise ValueError("Use /effort ID [LEVEL] or /effort N [LEVEL]." if effort_menu else
                         "Use /model ID [LEVEL] or /model N [LEVEL].")
    paired = len(words) == 2
    level_only = effort_menu and not paired and words[0].casefold() in EFFORT_HINTS
    if level_only:
        effort = words[0].casefold()
    else:
        # A direct /effort ID or /effort N LEVEL can be the first command of the session.
        if effort_menu and not session.model_ids:
            validate_settings(session.provider, words[0], session.blue, session.skill)
            if session.one_shot and not paired and not effort_model_ref(words[0]):
                raise ValueError("Use /effort ID [LEVEL] or /effort N [LEVEL].")
            _load_models(session)
            if not session.model_ids:
                raise ValueError(_NO_MODELS)
        model = resolve_model(session, words[0])
        if paired and words[0].isdecimal() and session.failed_line:
            # Login can reorder the catalog. Replay the resolved ID and check its levels again.
            # A numeric ID would be reinterpreted as a position in the new catalog.
            session.failed_line = "/effort" if model.isdecimal() else f"/effort {model} {words[1]}"
        if effort_menu and session.model_ids and model not in session.model_ids:
            raise ValueError(_UNLISTED)
        validate_settings(session.provider, model, session.blue, session.skill)
        if effort_menu and not paired:
            _choose_effort(session, model)
            return
        if model != session.model:
            effort = None
        if paired:
            effort = words[1].casefold()

    if effort == "auto":
        effort = None
    if effort is not None:
        from .codex_models import validate_effort
        if (paired or level_only) and session.model_ids and model not in session.model_ids:
            raise ValueError(_UNLISTED)
        if model in session.model_efforts and effort not in session.model_efforts[model]:
            levels = ", ".join(_level_choices(session, model))
            raise ValueError(f"Choose a supported level for {_safe(model)}. Available levels: {levels}.")
        validate_effort(session.provider, model, effort)
    session.model, session.effort = model, effort
    session.picker = None
    mode = theme.mode()
    compact = mode.rich and mode.width < 48
    blocks = []
    if mode.rich or not effort_menu or paired:
        blocks.append(Field("Model" if compact else "Selected model", _safe(model), tone="ok", data=True))
    if session.provider == "codex":
        blocks.extend(effort_blocks(effort, compact=compact))
        if effort != "persistent":
            blocks.append(Line(EFFORT_HINTS[effort or "auto"], "muted"))
        if effort and model not in session.model_efforts:
            blocks.append(Line("Codex will check support before sending. Use /effort to see listed levels.", "muted"))
    emit(*blocks)
    if effort_menu and session.one_shot:
        selected = f" --model {_safe(model)}" if paired else ""
        option = f"--effort {effort}" if effort else "effort auto"
        emit(Line("This setting applies only to this command. To start a chat with it, run", "muted"),
             Line(f"  anaconda --console{selected} {option}", "brand"))
