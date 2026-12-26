"""The patches that were requested for a finding. "corrija f1e19223" leaves the ID of the finding in the record of its patch.

So the screen of the finding tells what was done about it, and an applied patch tells which decision to record.
"""
from __future__ import annotations

import sqlite3

from review_ledger.models import LedgerError

from . import implementation, report_ui
from .i18n import tr
from .ledger_patches import finding_links
from .theme import Field, Line, Note
from .workflow import status

_REPAIRS = 5  # a repair of a repair of ... a patch for the finding
_SHOWN = 3
# The state that an applied patch leads to. From the others, only the person knows.
_NEXT = {"HYPOTHESIS": "UNDER_REVIEW", "REPORTED": "PATCHED", "HUMAN_VERIFIED": "PATCHED"}
LABELS = {"VALIDADO": "VALIDATED", "APLICADO": "APPLIED", "REJEITADO": "REJECTED", "DESCARTADO": "DISCARDED"}  # as /patches shows them


def _records(data_dir) -> dict[str, dict]:
    """Patches with finding or repair links, newest first. Damage hides the links, not the finding."""
    try:
        return {record["id"]: record for record in finding_links(data_dir)}
    except (ValueError, LedgerError, OSError, sqlite3.Error):
        return {}


def _findings(record: dict | None, records: dict[str, dict]) -> tuple[str, ...]:
    """The findings that a patch is for. A repair is for those of the patch that it repairs."""
    for _ in range(_REPAIRS):
        outcomes = (record or {}).get("desfechos") or {}
        if isinstance(found := outcomes.get("achados"), list):
            return tuple(finding for finding in found if isinstance(finding, str))
        if (record := records.get(str(outcomes.get("corrige")))) is None:
            break
    return ()


def _of(data_dir, finding_id: str) -> list[dict]:
    records = _records(data_dir)
    return [record for record in records.values() if record["estado"] in LABELS and finding_id in _findings(record, records)]


def fields(data_dir, finding_id: str, when) -> list[Field]:
    """One line for each patch of the finding, for its screen."""
    return [Field("" if number else "Patches", f"{implementation.short_id(record['id'])}  {tr(LABELS[record['estado']])}  {when(record['criado_em'])}")
            for number, record in enumerate(_of(data_dir, finding_id)[:_SHOWN])]


def earlier(data_dir, finding_ids, commit: str) -> list[Note]:
    """What "corrija ID" says when a patch of this commit for the same finding is ready or applied."""
    notes = []
    records = _records(data_dir) if finding_ids else {}
    for finding_id in finding_ids[:_SHOWN]:
        ready = next((r for r in records.values() if r["commit_base"] == commit and r["estado"] in ("VALIDADO", "APLICADO")
                      and finding_id in _findings(r, records)), None)
        if ready is not None:
            finding, patch = report_ui.short_id(finding_id), implementation.command_id(data_dir, ready["id"])
            notes.append(Note(f"Patch {patch} for finding {finding} was already applied on this commit. Check git diff before you request another one.", "warn") if ready["estado"] == "APLICADO"
                         else Note(f"Patch {patch} for finding {finding} is waiting for your review. Use /apply {patch} to see it.", "warn"))
    return notes


def to_record(data_dir, patch_id: str, repository) -> list[Line]:
    """The decision that an applied patch lets the person record."""
    records, lines = _records(data_dir), []
    for finding_id in _findings(records.get(patch_id), records)[:_SHOWN]:
        try:
            target = _NEXT.get(status(data_dir, finding_id, repository=repository)["state"])
        except (ValueError, LedgerError, OSError, sqlite3.Error):
            continue
        if target:
            short = report_ui.short_id(finding_id)
            lines.append(Line(f"To record it in the finding: /decide {short} {report_ui.state_word(target)} fixed by patch {implementation.short_id(patch_id)}", "muted"))
    return lines
