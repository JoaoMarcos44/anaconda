"""What the arrows bring back at the prompt: commands, and once a question that was cancelled or failed. Nothing goes to disk."""
from __future__ import annotations

from collections import deque

from prompt_toolkit.history import History

from .commands import COMMANDS, command_name, explicit_command, parse_command
from .prompt_privacy import sensitive_entry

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
