"""Repeat the line that did not run when the person types "tente de novo". Without this, the model received these words as a question."""
from __future__ import annotations

from . import lazy_re as re
from .commands import command_name, parse_command

_MAX = 60  # a longer line is a question of its own
_SHOWN = 80
_SETTINGS = {"/skill", "/modelos", "/modelo", "/esforco"}
_AGAIN = re.compile(
    r"(?:tent[ea]r?|repit[ae]|repet[ei]r?|refa[çc]a|refazer|manda|mande|envi[ae]|pergunt[ae])(?: isso| ela)? (?:de novo|novamente|outra vez|mais uma vez)"
    r"|(?:repit[ae]|repet[ei]r?|refa[çc]a|refazer)(?: isso| (?:a |essa |esta |minha )?(?:[úu]ltima )?pergunta)?"
    r"|(?:tent[ea]r?|repit[ae]|repet[ei]r?|envi[ae]|mande|refa[çc]a) (?:a |essa |esta |minha )?(?:[úu]ltima )?pergunta(?: de novo| novamente| outra vez)?"
    r"|de novo|novamente|outra vez|mais uma vez"
    r"|(?:please )?(?:try|ask|send|do)(?: it| that| this)? again|retry(?: it| that)?|once more|again|repeat(?: it| that| the (?:last )?question)?"
    r"|int[ée]nta(?:lo)?(?: de nuevo| otra vez)|int[ée]ntalo|reintentar?|de nuevo|otra vez|repite(?: la pregunta)?")
_COURTESY = re.compile(r"^(?:por favor|please|pode|agora|now|ok|então|entao)[, ]+|[, ]+(?:por favor|please|agora|now)$")


def asked(line: str) -> bool:
    if len(line) > _MAX:
        return False
    text = _COURTESY.sub("", " ".join(line.casefold().split()).strip(" .!?…"))
    return _AGAIN.fullmatch(text) is not None


def is_setting(line: str) -> bool:
    """Distinguish local shortcuts from questions such as 'effort estimates for testing'."""
    parts = line.split(maxsplit=1)
    if not parts or command_name(parts[0]) not in _SETTINGS:
        return False
    return line.startswith("/") or parse_command(line) is not None


def is_login(line: str) -> bool:
    """Recognize the login forms the command parser routes to authentication."""
    parts = line.split(maxsplit=1)
    if not parts or command_name(parts[0]) not in {"/login", "/codex"}:
        return False
    try:
        command = parse_command(line)
    except ValueError:
        # Extra arguments to "codex login" are rejected locally but still belong to the sign-in step.
        return len(parts) == 2 and parts[1].split(maxsplit=1)[0].casefold() == "login"
    return command is not None and command[0] == "/login"


def after_success(line: str, pending: str, command: str | None) -> str:
    """Keep a failed question across commands, including a separate private turn."""
    if not pending or line == pending or command in (None, "/perguntar"):
        return ""
    if command == "/privado" and command_name(pending) == command:
        return ""
    if command in _SETTINGS and is_setting(pending):
        return ""  # A corrected menu choice supersedes the invalid one.
    return pending


def shown(line: str) -> str:
    """The start of the line, for a message."""
    text = " ".join(line.split())
    return text if len(text) <= _SHOWN else text[:_SHOWN - 1].rstrip() + "…"
