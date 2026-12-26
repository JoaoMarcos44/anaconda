"""Recognize a line that is not a question: an answer to nothing, or an ID copied from a list.

Either one used to reach the model as a question. Nothing is sent, and the line says what the text is for.
"""
from __future__ import annotations

import re
import sqlite3

from review_ledger.models import LedgerError

from .commands import SUGGESTION_NAMES, command_name, english_name, meant_command, portuguese_name
from .i18n import language
from .implementation import short_id
from .ledger_patches import matching_patch_ids
from .theme import Line, Note, emit
from .workflow import resolve_finding_id

_ANSWERS = frozenset({"sim", "s", "yes", "y", "não", "nao", "n", "no", "ok", "sí", "oui", "ja"})
_ID = re.compile(r"(?:(patch|audit|finding|attempt|chat)_)?([0-9a-f]{8,64})(?:…|\.{3})?")


def _mistyped(word: str) -> str | None:
    """The command that a lone word almost spells, such as `hisotrico`. A word of another length is a name or a question."""
    if not word.isalpha() or len(word) < 5:
        return None
    near = next((name for name in sorted(SUGGESTION_NAMES) if command_name(name) != "/perguntar" and _one_slip(word.casefold(), name[1:])), None)
    return (portuguese_name if language() == "pt" else english_name)(near) if near else None


def _one_slip(typed: str, name: str) -> bool:
    """Whether one letter is missing, extra, wrong or in the place of its neighbour."""
    if typed == name or abs(len(typed) - len(name)) > 1:
        return False
    start = next((at for at, pair in enumerate(zip(typed, name)) if pair[0] != pair[1]), min(len(typed), len(name)))
    left, right = typed[start:], name[start:]
    return left[1:] == right or left == right[1:] or left[1:] == right[1:] or left[:2] == right[:2][::-1] and left[2:] == right[2:]


def whole_characters(line: str) -> str:
    """The console of Windows can deliver an emoji as two halves. A half without the other becomes `\ufffd`, as in any other program."""
    if line.isascii() or not re.search("[\ud800-\udfff]", line):
        return line
    return line.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _patch(session, digits: str) -> Note | None:
    """Suggest a short ID only when the same command will resolve it unambiguously."""
    ids = matching_patch_ids(session.data_dir, digits[:8])
    matches = [pid for pid in ids if pid.startswith("patch_" + digits)]
    if not matches:
        return None
    if len(matches) > 1:
        return Note(f"ID curto ambíguo ({len(matches)} patches). Use o ID completo.", "warn")
    shown = short_id(matches[0]) if len(ids) == 1 else matches[0]
    return Note(f"{shown} is a patch. Use /patches {shown} to see it, /test {shown} or /apply {shown}.", "info")


def _meaning(session, kind: str | None, digits: str) -> Note | None:
    if kind in {None, "patch"} and (note := _patch(session, digits)):
        return note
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
    if not session.chat.history and (near := _mistyped(text)):
        emit(Note(f"Did you mean {near}? To send the word as a question, use /ask {text}.", "info"), Line("Nothing was sent.", "muted"))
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
