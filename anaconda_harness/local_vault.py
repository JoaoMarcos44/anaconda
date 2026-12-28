"""Explicit, local-only confidential text storage and optional redacted questions."""
from __future__ import annotations

import asyncio
import os

from review_ledger.models import LedgerError

from . import console_ui, private_prompt, prompt_privacy, vault_store
from .display import safe_text, whole_characters
from .i18n import say, tr
from .review import DESTINATIONS
from .terminal_views import client_missing
from .theme import Field, emit


_NO_TTY = "The vault needs an interactive terminal."
_MENU = (
    "Local vault\n"
    "  1  Save a confidential text\n"
    "  2  Save marked passages from a question\n"
    "  3  List IDs and dates\n"
    "  4  Show a text briefly on this terminal\n"
    "  5  Delete an entry"
)


def _read(reader, prompt: str):
    console_ui.discard_pending_input()
    try:
        return reader(prompt)
    finally:
        console_ui.discard_pending_input()


def _show(data_dir, ident: str) -> None:
    """Use the alternate screen, never write the text to normal scrollback."""
    if not console_ui.interactive_terminal() or os.environ.get("TERM", "").strip().casefold() == "dumb":
        raise ValueError(_NO_TTY)
    from prompt_toolkit.application import Application
    from prompt_toolkit.clipboard import DummyClipboard
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout
    from prompt_toolkit.widgets import Label, TextArea

    bindings = KeyBindings()

    @bindings.add("c-c")
    @bindings.add("c-d")
    @bindings.add("escape")
    @bindings.add("enter")
    def hide(event):
        event.app.exit()

    async def timeout():
        await asyncio.sleep(30)
        if not app.is_done:
            app.exit()

    console_ui.discard_pending_input()
    try:
        area = TextArea(read_only=True, wrap_lines=True, scrollbar=True,
                        text=safe_text(vault_store.reveal(data_dir, ident)))
        footer = Label(tr("Enter to hide. This screen closes in 30 seconds."))
        app = Application(layout=Layout(HSplit([area, footer])), key_bindings=bindings,
                          clipboard=DummyClipboard(), full_screen=True, erase_when_done=True)
        app.run(pre_run=lambda: app.create_background_task(timeout()))
    finally:
        console_ui.discard_pending_input()


def _hidden(prompt: str) -> str:
    try:
        return _read(private_prompt.read_hidden, prompt)
    except (EOFError, KeyboardInterrupt):
        say("No text was saved.")
        raise


def _save(data_dir, marked: bool) -> tuple[tuple[str, ...], str | None]:
    if marked:
        question, texts = prompt_privacy.split_private(_hidden(
            "Question with [confidential]...[/confidential] (hidden, one line): "))
        if not texts or prompt_privacy.has_private_copy(question, texts):
            raise ValueError("Mark each confidential passage and remove any copy outside the marks.")
    else:
        try:
            text = whole_characters(_hidden("Confidential text (hidden, one line): "), strict=True)
        except UnicodeDecodeError:
            raise ValueError("O prompt contém texto UTF-8 inválido.") from None
        question, texts = None, (text,)
    return vault_store.save(data_dir, texts), question


def _offer_question(session, question: str) -> None:
    from .terminal import client_present

    say("The passages are saved. Cancelling the send leaves them in this vault.")
    settings = session.send_settings()
    emit(Field("Chat destination", DESTINATIONS[settings.provider]),
         Field("Model", safe_text(settings.model), data=True))
    if _read(console_ui.agreed, "Type yes to send only the redacted question, without chat history or Git (Enter keeps it local): "):
        if not client_present(settings.provider):
            raise ValueError(client_missing(settings.provider))
        private_prompt.send_visible(session, settings, question)


def _existing(data_dir, choice: str) -> None:
    entries = vault_store.entries(data_dir)
    if not entries:
        say("The vault is empty.")
        return
    for index, entry in enumerate(entries, 1):
        print(index, entry.id, entry.created_at)
    if choice == "3":
        return
    number = _read(console_ui.ask, "Entry number (Enter cancels): ").strip()
    if not number:
        return
    if not (number.isascii() and number.isdecimal() and len(number) <= len(str(len(entries)))
            and 1 <= int(number) <= len(entries)):
        raise ValueError("Choose a listed entry number.")
    ident = entries[int(number) - 1].id
    if choice == "4":
        if _read(console_ui.agreed, "Recordings may capture this text. Type yes to display it locally (Enter cancels): "):
            _show(data_dir, ident)
    elif _read(console_ui.agreed, "Type yes to delete this vault entry (Enter cancels): "):
        vault_store.remove(data_dir, ident)
        say("Vault entry deleted.")


def run(session) -> None:
    """Each action requires a new choice. General send authorizations never apply."""
    if not console_ui.interactive_terminal():
        raise ValueError(_NO_TTY)
    console_ui.discard_pending_input()
    try:
        try:
            vault_store.require(session.data_dir)
        except LedgerError as error:
            if error.code == "vault_required":
                raise ValueError("Protect the profile first with anaconda --encrypt-profile.") from None
            raise
        say(_MENU)
        choice = _read(console_ui.ask, "Choose 1 to 5 (Enter cancels): ").strip()
        if choice in {"1", "2"}:
            if _read(console_ui.agreed, "Type yes to save confidential text in this local encrypted vault (Enter cancels): "):
                identifiers, question = _save(session.data_dir, choice == "2")
                say("Saved locally. Vault IDs")
                for ident in identifiers:
                    print(ident)
                if question is not None:
                    _offer_question(session, question)
        elif choice in {"3", "4", "5"}:
            _existing(session.data_dir, choice)
        elif choice:
            raise ValueError("Choose a vault action from 1 to 5.")
    finally:
        console_ui.discard_pending_input()
