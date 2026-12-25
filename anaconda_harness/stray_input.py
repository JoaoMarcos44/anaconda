"""Recognize a line that is not a question: an answer to nothing, or an ID copied from a list.

Either one used to reach the model as a question. Nothing is sent, and the line says what the text is for.
"""
from __future__ import annotations

import re
import sqlite3

from review_ledger.models import LedgerError

from .commands import meant_command
from .implementation import short_id
from .ledger_patches import patches
from .theme import Line, Note, emit
from .workflow import resolve_finding_id

_ANSWERS = frozenset({"sim", "s", "yes", "y", "não", "nao", "n", "no", "ok", "sí", "oui", "ja"})
_ID = re.compile(r"(?:(patch|audit|finding|attempt|chat)_)?([0-9a-f]{8,64})(?:…|\.{3})?")


def whole_characters(line: str) -> str:
    """The console of Windows can deliver an emoji as two halves. A half without the other becomes `\ufffd`, as in any other program."""
    if line.isascii() or not re.search("[\ud800-\udfff]", line):
        return line
    return line.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _patch(session, digits: str) -> str:
    """The short ID of the only patch that starts with these digits."""
    found = {short_id(record["id"]) for record in patches(session.data_dir, 1000) if record["id"].startswith(f"patch_{digits}")}
    return found.pop() if len(found) == 1 else ""


def _meaning(session, kind: str | None, digits: str) -> Note | None:
    if kind in {None, "patch"} and (short := _patch(session, digits)):
        return Note(f"{short} is a patch. Use /patches {short} to see it, /test {short} or /apply {short}.", "info")
    if kind in {None, "finding"}:
        try:
            if resolve_finding_id(session.data_dir, digits).startswith("finding_"):
                return Note(f"{digits[:8]} is a finding. Use /status {digits[:8]} to see it.", "info")
        except (ValueError, LedgerError):
            pass
    if kind == "audit":
        return Note(f"This is the ID of an analysis. Use /report audit_{digits} to open it.", "info")
    if kind in {"attempt", "chat"}:
        return Note(f"This is the ID of an attempt. Use /attempts {kind}_{digits} to see its receipt.", "info")
    return None


def explained(session, line: str) -> bool:
    """Whether the line was only explained, because it asks nothing."""
    text = line.strip()
    if text.casefold().rstrip(".!") in _ANSWERS and not session.chat.history:
        emit(Note("No confirmation is pending.", "info"), Line("Nothing was sent.", "muted"))
        return True
    if not session.chat.history and (meant := meant_command(text)):
        emit(Note(f"Use {meant} for that. To send the word as a question, use /ask {text}.", "info"), Line("Nothing was sent.", "muted"))
        return True
    match = _ID.fullmatch(text)
    if match is None:
        return False
    try:
        note = _meaning(session, match[1], match[2])
    except (ValueError, LedgerError, OSError, sqlite3.Error):  # A damaged history does not block a question.
        return False
    if note is None:
        return False
    emit(note, Line("Nothing was sent.", "muted"))
    return True
