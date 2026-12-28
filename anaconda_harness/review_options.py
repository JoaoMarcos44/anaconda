"""Change what a review and the chat use: the provider, the model, the effort, the focus, the program and the size limit."""
from __future__ import annotations

import re

from . import providers, theme
from .display import safe_text as _safe
from .i18n import tr, word
from .review import DEFAULT_MODELS, DESTINATIONS, SKILLS, validate_settings
from .terminal_reports import _show_program
from .terminal_views import _DAYBREAK_NOTE, _rich, restart_chat
from .theme import Field, Line, Note, emit


def configure(session, command: str, arg: str) -> None:
    """Run one of the options. The chat starts again when an option that it depends on changes."""
    if command == "/skill" and not arg:
        from .choice_ui import Picker
        from .commands import SKILL_HINTS, SKILL_SUMMARIES
        from .skill_ui import show_catalog, show_tutorial
        if session.one_shot:
            show_tutorial(session.skill)
            return
        has_context = session.chat.history or session.chat.excerpts
        guide = "Changing focus starts a new chat." if has_context else "Set a focus for chat and reviews."
        session.picker = Picker("skill", "Review skills", guide,
                                tuple(SKILLS), tuple(tr(SKILL_HINTS[name]) for name in SKILLS), session.skill,
                                summaries=tuple(tr(SKILL_SUMMARIES[name]) for name in SKILLS))
        if not session.inline_choices:
            show_catalog(session.skill)
        return
    # An old checkpoint can have a retired destination. Allow replacing it before validation.
    if command == "/provedor":
        if arg:
            provider = arg.casefold()
            if provider not in DEFAULT_MODELS:
                raise ValueError("Choose a provider from " + ", ".join(DEFAULT_MODELS) + ".")
            if provider != session.provider:
                if session.remember_choices:
                    # A temporary startup override or an unsaved choice lasts for this session.
                    session.provider_choices[session.provider] = (session.model, session.effort, session.skill)
                session.reset_models()
                session.provider, session.model, session.blue = provider, DEFAULT_MODELS[provider], False
                if session.remember_choices:
                    if provider in session.provider_choices:
                        session.model, session.effort, session.skill = session.provider_choices.pop(provider)
                    else:
                        session.skill = None
                        session.restore_choices()
                restart_chat(session.chat, english=True, preserve_last_response=True)
                session.identity_warned = False
        validate_settings(session.provider, session.model, session.blue, session.skill)
        destination, model = DESTINATIONS[session.provider], _safe(session.model)
        mode = theme.mode()
        compact = mode.rich and mode.width < 64
        if mode.rich:
            blocks = [Field("Destination", destination), Field("Model", model, data=True)]
        else:
            blocks = [Field("Destination", f"{tr(destination)} · {tr('Model')}: {model}", data=True)]
        pending = session.pending_codex_effort
        if session.provider == "codex":
            label = "Pending effort" if pending else "Effort"
            blocks.append(Field(label, pending or session.effort or "auto", data=True))
        blocks.append(Field("Active focus", session.skill or "general"))
        capabilities = providers.get(session.provider).capabilities()
        for key, label in (("conversation", "Chat"), ("formal_audit", "Formal review")):
            capability = capabilities[key]
            supported = capability["supported"]
            status = "available" if supported else "unavailable"
            value = word(status) if compact else f"{status}. {capability['reason']}"
            blocks.append(Field(label, value, tone="ok" if supported else "warn"))
        if compact:
            reason = capabilities["formal_audit"]["reason"]
            if session.provider == "codex" and not capabilities["formal_audit"]["supported"]:
                reason = "Codex cannot verify the model ID. Formal reviews stop before sending."
            blocks.append(Line(reason, "muted"))
        if (pending or session.effort) == "persistent":
            from .model_ui import PERSISTENT_NOTE
            blocks.append(Note(PERSISTENT_NOTE, "warn"))
        emit(*blocks)
        return
    previous = session.chat_settings()
    if command in {"/modelo", "/esforco"}:
        from .model_ui import configure_model
        configure_model(session, command, arg)
    elif command == "/skill":
        from .commands import numbered_choice
        if arg.isdecimal():
            skill = numbered_choice(tuple(SKILLS), arg)
            if skill is None:
                raise ValueError(f"Choose a skill number from 1 to {len(SKILLS)}. Use /skill to see the list.")
        else:
            skill = None if arg.casefold() == "off" else arg.casefold()
        if skill is not None and skill not in SKILLS:
            raise ValueError("Unknown review focus. Use /skill to see available names and examples.")
        validate_settings(session.provider, session.model, session.blue, skill)
        session.picker = None
        session.skill = skill
        emit(Field("Active focus", skill or "general"))
        if skill:
            from .commands import SKILL_HINTS
            emit(Line(SKILL_HINTS[skill]))
            if session.one_shot:
                emit(Line("This focus applies only to this command. To start a chat with it, run", "muted"),
                     Line(f"  anaconda --console --skill {skill}", "brand"))
            else:
                emit(Line("Ask a question or use /skill off to return to general assistance.", "muted"))
    elif command == "/daybreak":
        mode = (arg or "status").casefold()
        if mode not in {"on", "off", "status"}:
            raise ValueError("Use /daybreak [on|off|status].")
        if mode != "status":
            validate_settings(session.provider, session.model, mode == "on", session.skill)
            session.blue = mode == "on"
        _show_program(session.blue)
        if mode == "on" and _rich():
            emit(Line(_DAYBREAK_NOTE, "muted"))
    elif command == "/orcamento":
        if arg:
            if not re.fullmatch(r"[0-9]{1,19}", arg) or int(arg) >= 2**63:
                raise ValueError("Use /budget BYTES with a whole number from 0 to 9223372036854775807.")
            session.budget = int(arg)
        emit(Field("Prompt limit", f"{session.budget} UTF-8 bytes"))
    if session.chat_settings() != previous:
        restart_chat(session.chat, english=command in {"/skill", "/modelo", "/esforco", "/orcamento"})
    if session.model != previous.model:
        session.identity_warned = False  # another model: its identity warning in full again
