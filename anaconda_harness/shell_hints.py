"""The next step that a message suggests, spelled for where it is read.

The messages name the commands of the console, such as `/testar ID`. A shell has no such command, so there the same step is
`anaconda testar ID`, and a setting that only lasts for a session, such as `/escopo PASTA`, is an option: `--scope PASTA`.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
import sys

from . import lazy_re as re

_ACTIVE: ContextVar[bool] = ContextVar("anaconda_hints_for_the_shell", default=False)
# Neither a part of a path nor of a web address. What follows is a space, the end or punctuation.
_COMMAND = re.compile(r"(?<![\w./\\:~<>-])/(?P<name>[a-z][a-z-]{1,30})(?![\w/\\-]|\.\w)(?=(?P<next> [^\s.,;)]+)?)")
# They change the session, and the next command of the shell starts another one.
_OPTIONS = {"/escopo": "--scope", "/repo": "--repo", "/orcamento": "--budget-bytes", "/modelo": "--model", "/provedor": "--provider", "/esforco": "--effort",
            "/fatiar": "--slice"}
_BUDGET_VERBS = frozenset({"prever", "preview", "tokens"})
_ONLY_IN_THE_CONSOLE = frozenset({"/mais", "/contexto", "/config", "/copiar", "/limpar", "/compact", "/context-window", "/sair", "/cache", "/caso", "/daybreak"})


@contextmanager
def active(on: bool = True):
    """Spell the hints of this command for the shell."""
    token = _ACTIVE.set(on)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def shown(text: str) -> str:
    """The text of the interface as it is, or with its commands spelled for the shell while a command of the shell runs."""
    return spelled(text) if _ACTIVE.get() else text


def spelled(text: str) -> str:
    if "/" not in text or "console" in text.casefold():  # it says where to type the command
        return text
    from .commands import COMMANDS, command_name  # lazy: commands is heavier than this module

    def in_shell(match):
        written = match[0]
        name = command_name(written)
        if name not in COMMANDS or name in _ONLY_IN_THE_CONSOLE or _is_a_folder(written):
            return written
        if name in _OPTIONS and not (name == "/orcamento" and (match["next"] or "").strip().casefold() in _BUDGET_VERBS):
            return _OPTIONS[name]
        return f"anaconda {match['name']}"

    return _COMMAND.sub(in_shell, text)


def _is_a_folder(path: str) -> bool:
    """`/repo` can also be the folder that the person has, as in a container."""
    return os.name != "nt" and (path in sys.argv or os.path.exists(path))
