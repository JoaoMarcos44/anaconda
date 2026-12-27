"""What the arrows bring back at the prompt: commands, and once a question that was cancelled or failed. Nothing goes to disk."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable

from prompt_toolkit import PromptSession
from prompt_toolkit.clipboard import DynamicClipboard, InMemoryClipboard
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import DummyHistory, History
from prompt_toolkit.search import stop_search

from .commands import COMMANDS, command_name, explicit_command, parse_command
from .prompt_privacy import sensitive_entry, unfinished_entry

# Commands whose arguments are paths, IDs or class names: their whole line returns with the arrows.
# Never questions, searches, patches, decisions, login or anything else that may carry text or a secret.
_HISTORY_WITH_ARGUMENTS = frozenset({
    "/analisar", "/escopo", "/ler", "/lentes", "/investigar", "/ajuda", "/repo", "/relatorio", "/findings",
    "/fatiar", "/indexar", "/plano", "/privacidade", "/arquitetura", "/historico"})
_HISTORY_MAX_CHARS = 120
_MOST_AGAIN = 4_000


def history_line(string: str) -> str | None:
    """The line kept in arrow history, or None: a command alone, or a safe command with its arguments."""
    line = string.strip()
    if not line or len(line) > _HISTORY_MAX_CHARS or "\n" in line or "\r" in line or sensitive_entry(line):
        return None
    words = line.split(maxsplit=1)
    if len(words) == 1:
        return explicit_command(line) if len(line) <= 40 and command_name(line) in COMMANDS else None
    try:
        parsed = parse_command(line)
    except ValueError:
        return None
    return line if parsed is not None and parsed[0] in _HISTORY_WITH_ARGUMENTS else None


class CommandHistory(History):
    """One bounded navigation buffer. Questions and arguments of other commands stay out of arrow history."""

    def __init__(self):
        super().__init__()
        self._commands = deque(maxlen=64)
        self.again = ""  # a line that failed or was cancelled, only for the next prompt

    def store_string(self, string):
        line = history_line(string)
        if line is not None and (not self._commands or self._commands[-1] != line):
            self._commands.append(line)

    def append_string(self, string):
        self.store_string(string)

    def get_strings(self):
        return [*self._commands, *filter(None, (self.again,))]

    def load_history_strings(self):
        return reversed(self.get_strings())

    async def load(self):
        for command in self.load_history_strings():
            yield command

    def bring_back(self, line: str) -> bool:
        """Offer a line that did not run to the next prompt, unless the arrows have it already. It is forgotten after that prompt."""
        line = line.strip()
        if not line or len(line) > _MOST_AGAIN or history_line(line) is not None or sensitive_entry(line):
            return False
        self.again = line
        return True


class ProtectedSession(PromptSession[str]):
    """Guard both ordinary prompts and confirmations, including their separate history search field."""

    def __init__(self, **options):
        self.masked = self.discard = False
        self._partial_entry = 0
        clipboard = InMemoryClipboard()
        super().__init__(clipboard=DynamicClipboard(lambda: None if self.discard else clipboard),
                         is_password=Condition(lambda: self.masked), **options)
        self.default_buffer.on_text_changed += self._protect_input
        # Ctrl+R/S searches command history, but prompt_toolkit also gives the
        # search field an unbounded history of its own, even in confirmations.
        self.search_buffer.history = DummyHistory()
        self.search_buffer.on_text_changed += self._protect_search

    def rejects(self, line: str) -> bool:
        """Check the returned line even if the last edit never fired a change event."""
        if self.masked or not isinstance(line, str) or sensitive_entry(line):
            self.discard = True
            return True
        return False

    def forget_sensitive_input(self) -> bool:
        """Purge the retiring session, including when an interrupted prompt keeps it alive."""
        buffers = self.default_buffer, self.search_buffer
        if not self.discard and not any(sensitive_entry(buffer.text) for buffer in buffers):
            return False
        self.discard = True
        self.app.key_processor.reset()
        self.app.emacs_state.reset()
        self.app.emacs_state.macro = None
        for buffer in buffers:
            buffer.reset()
            # Buffer.reset clears undo and working lines. prompt_toolkit 3 also
            # keeps the raw text in a document cache and in its eviction queue.
            cache = getattr(buffer, "_document_cache", None)
            if cache is not None:
                cache.clear()
                if keys := getattr(cache, "_keys", None):
                    keys.clear()
        return True

    def _protect_search(self, buffer) -> None:
        # Search has its own unmasked input and history. Leave it before rendering
        # or accepting a query, and handle further keystrokes in the masked editor.
        if sensitive_entry(buffer.text):
            query = buffer.document
            stop_search()
            self.default_buffer.document = query

    def _protect_input(self, buffer) -> None:
        # Paste and cut can both precede the first render. A cut writes to the clipboard
        # after deletion, so keep it disabled even after the input looks harmless again.
        text = buffer.text
        # "Onde a senha é val" can still become an ordinary question. A deletion locks
        # the field until it is cleared, so removing a label cannot expose its value.
        growing = 0 < self._partial_entry < len(text) and buffer.cursor_position == len(text)
        locked = self.masked and not growing
        mask = bool(text) and (locked or sensitive_entry(text))
        if not (mask or self.masked):
            return
        self.masked = mask
        self._partial_entry = len(text) if mask and not locked and unfinished_entry(text) else 0
        self.discard = True
        # A recording can contain only the value, ready to replay after Ctrl+U removes the label.
        self.app.emacs_state.reset()
        self.app.emacs_state.macro = None
        buffer.history = DummyHistory() if mask else self.history
        buffer.reset(document=buffer.document)  # forget undo and redo for the previous text


class MenuGuard:
    """Check an open Git menu before a key can edit, accept or save its current selection."""

    def __init__(self, stale_paths: Callable[[], bool]):
        self.stale_paths = stale_paths
        self.cancelled = self.selected = False

    def watch(self, session: ProtectedSession) -> None:
        buffer = session.default_buffer
        rendered = None

        def check(_):
            if (state := buffer.complete_state) and self.stale_paths():
                self.cancelled, self.selected = True, state.complete_index is not None
                buffer.cancel_completion()
                # Earlier choices can still be restored with Undo. A full reset
                # also drops loaded history before a queued Up can use it.
                undo, redo = getattr(buffer, "_undo_stack", None), getattr(buffer, "_redo_stack", None)
                if undo is None or redo is None:
                    buffer.reset(document=state.original_document)
                else:
                    undo.clear()
                    redo.clear()

        def before_render(app):
            nonlocal rendered
            # Check once before publishing a new menu, never on animation frames.
            if not app.is_done and buffer.complete_state is not rendered:
                check(app)
                rendered = buffer.complete_state

        def after_key(_):
            self.cancelled = self.selected = False

        def ignore(event):
            # This key targeted the old menu. Do not navigate history or submit the prefix.
            pass

        for key in ("s-tab", "up", "down", "c-n", "c-p"):
            session.key_bindings.add(key, filter=Condition(lambda: self.cancelled))(ignore)
        for key in ("left", "right", "enter"):
            session.key_bindings.add(key, filter=Condition(lambda: self.selected))(ignore)
        session.app.on_reset += after_key
        session.app.before_render += before_render
        session.app.key_processor.before_key_press += check
        session.app.key_processor.after_key_press += after_key
