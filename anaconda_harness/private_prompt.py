"""A single hidden question, isolated from the active conversation and Git context."""
from __future__ import annotations

import getpass
import warnings

from . import console_ui, prompt_privacy, terminal_chat
from .conversation import Conversation
from .display import Cancelled, safe_text
from .i18n import tr
from .review import DESTINATIONS
from .terminal_views import _working, client_missing
from .theme import Field, Note, emit


_NO_TTY = "Private input needs an interactive terminal with echo disabled. Nothing was sent."


def read_hidden() -> str:
    """Never accept getpass's ordinary, echoed stdin fallback."""
    if not console_ui.interactive_terminal():
        raise ValueError(_NO_TTY)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(tr("Hidden question (one line): "))
    except (OSError, getpass.GetPassWarning):
        raise ValueError(_NO_TTY) from None


def ask(session, *, authorized: bool) -> None:
    from .terminal import _confirm_send, client_present
    if not console_ui.interactive_terminal():
        raise ValueError(_NO_TTY)
    console_ui.discard_pending_input()
    try:
        settings = session.chat_settings()
        if not client_present(settings.provider):
            raise ValueError(client_missing(settings.provider))
        emit(Field("Chat destination", DESTINATIONS[settings.provider]), Field("Model", safe_text(settings.model)),
             Note("Private question. No chat history or Git sources. Only text outside [private]...[/private] goes to the provider.", "info"))
        question = prompt_privacy.without_private(read_hidden())
    finally:
        console_ui.discard_pending_input()
    if not authorized and not _confirm_send():
        raise Cancelled("Cancelado. Nada foi enviado.")
    chat = Conversation()
    try:
        with _working("Preparing question", prompt=True):
            result = chat.ask(question, settings, confirm=lambda _: True, data_dir=session.data_dir)
    finally:
        chat.clear()
    terminal_chat.show_once(result, withheld=result.get("answer_withheld") or prompt_privacy.sensitive(result["answer"]))
