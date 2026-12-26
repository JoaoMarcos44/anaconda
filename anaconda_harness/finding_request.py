"""A question or a patch request about a finding: "explique o achado f1e19223", "corrija f1e19223" or "corrija os achados".

The model did not see the saved report, so the ID alone would mean nothing to it. The text of the finding goes with the request, with
the line where its quote is in the current commit.
"""
from __future__ import annotations

import sqlite3

from review_ledger.models import LedgerError

from . import lazy_re as re
from . import engineering_context, patch_kind, report_ui, scope_lookup, snapshot
from .inspection import repository_report, require_finding_directory
from .patch_follow_up import _ORDER, Continued
from .patching import Limits, _protected
from .policy import policy_for
from .question_changes import asked_changes
from .question_usage import _folded
from .slicing import physical_lines
from .workflow import finding_detail, resolve_finding_id

_ID = re.compile(r"(?<![\w/.\\-])(?:finding_)?(?=[0-9a-f]*[0-9])([0-9a-f]{8,64})(?:…|\.{3})?(?![\w/\\-]|\.\w)")
_NAMES = r"(?:achados?|hipotes[ei]s?|findings?|hypothes[ei]s)"
_EVERY = re.compile(rf"\b(?:os|as|estes|esses|essas|estas|the|these|all)\s+(?:(?:os|as|the|these)\s+)?{_NAMES}\b(?!\s+(?:d[aeo]|of)\s)")
_ORDINALS = {"primeir": 0, "first": 0, "1": 0, "segund": 1, "second": 1, "2": 1, "terceir": 2, "third": 2, "3": 2, "quart": 3, "fourth": 3, "4": 3, "quint": 4, "fifth": 4, "5": 4, "ultim": -1, "last": -1}
_NUMBERED = re.compile(rf"\b(primeir|segund|terceir|quart|quint|ultim)[oa]\s+{_NAMES}\b|\b(first|second|third|fourth|fifth|last)\s+{_NAMES}\b|\b(?:achado|finding|hipotese)\s+(?:numero\s+|number\s+|#)?([1-5])\b")
_LONGEST = 2_000
_MOST = 5
_TEXT = 1_000  # characters of each part of a finding


def cited(session, text: str) -> list[dict]:
    """The saved findings of this repository whose IDs the text writes."""
    if len(text) > _LONGEST or asked_changes(text) is not None:
        return []
    found: dict[str, dict] = {}
    for digits in dict.fromkeys(match[1] for match in _ID.finditer(text)):
        try:
            root = snapshot.repository_root(session.repo)
            finding_id = resolve_finding_id(session.data_dir, digits, repository=root)
            require_finding_directory(session.data_dir, root, finding_id, directory=session.repo)
            detail = finding_detail(session.data_dir, finding_id)
        except (ValueError, LedgerError, OSError, sqlite3.Error):
            continue  # a commit, or any other number
        if detail and isinstance(detail.get("path"), str):
            found[finding_id] = {**detail, "finding_id": finding_id}
    return list(found.values())[:_MOST]


def _of_the_last_report(session, text: str) -> list[dict]:
    """The findings that "o primeiro achado" or "os achados" names, in the order that the screens list them."""
    folded = _folded(text[:_LONGEST])
    numbers, every = list(_NUMBERED.finditer(folded)), _EVERY.search(folded)
    if not session.audit_id or not (numbers or every):
        return []
    try:
        report = repository_report(session.data_dir, snapshot.repository_root(session.repo), session.audit_id, directory=session.repo)
    except (ValueError, LedgerError, OSError, sqlite3.Error):
        return []
    listed = report_ui.ordered(report["findings"])
    if not numbers:
        return listed
    places = [_ORDINALS[match[1] or match[2] or match[3]] for match in numbers]
    return [listed[place] for place in dict.fromkeys(places) if -len(listed) <= place < len(listed)]


def _line(index, finding: dict) -> int:
    """Where the quote is in this commit, or 0 when the file no longer has it once."""
    path, quote = finding["path"], str(finding.get("quote") or "").strip()
    text = snapshot.read_inventory(index, [path]).files.get(path) if path in index.entries else (
        scope_lookup.oversized_texts(index, path=path).get(path) if path in index.oversized else None)
    if text is None or not quote:
        return 0
    lines, line = [line.strip() for line in physical_lines(text)], finding.get("line")
    if isinstance(line, int) and 0 < line <= len(lines) and lines[line - 1] == quote:
        return line
    return lines.index(quote) + 1 if lines.count(quote) == 1 else 0


def _described(finding: dict, line: int) -> str:
    """The finding in one paragraph. It is a hypothesis of another review, and the model may refute it."""
    place = f"{finding['path']}:{line}-{line}" if line else f"{finding['path']} (the quoted line changed since the review)"
    parts = [f"Finding {report_ui.short_id(finding['finding_id'])} at {place}: {finding.get('observation') or ''}"]
    for name, key in (("Recommendation", "recommendation"), ("Cause", "cause"), ("Impact", "impact")):
        if isinstance(value := finding.get(key), str) and value.strip():
            parts.append(f"{name}: {value}")
    if isinstance(conditions := finding.get("preconditions"), list) and conditions:
        parts.append("Preconditions: " + "; ".join(map(str, conditions)))
    return " ".join(" ".join(part[:_TEXT].split()) for part in parts)


def _index(session):
    return snapshot.inventory(session.repo, session.scope, permits=policy_for(session.data_dir, session.repo).includes, include_config=session.include_config)


def question(session, text: str) -> str:
    """The question with what the report says about the findings that it cites, or the same text."""
    if not (findings := cited(session, text) or _of_the_last_report(session, text)[:_MOST]):
        return text
    try:
        index = _index(session)
        lines = [_line(index, finding) for finding in findings]
    except (OSError, ValueError):
        return text
    return "\n".join([text, "", *map(_described, findings, lines)])


def order(session, index, text: str) -> Continued | None:
    """A patch request for the findings that the text cites, or for all of the last report."""
    if _ORDER.match(_folded(text[:_LONGEST])) is None:
        return None
    findings = cited(session, text) or _of_the_last_report(session, text)
    paths: dict[str, None] = {}
    chosen = []
    for finding in findings:
        path = finding["path"]
        if (path in index.entries or path in snapshot.large_files(index)) and not engineering_context.is_test_path(path) and not _protected(path) and (path in paths or len(paths) < Limits().max_files - 1):
            paths[path] = None
            chosen.append(finding)
    if not chosen:
        return None
    said = "\n".join(_described(finding, _line(index, finding)) for finding in chosen[:4 * _MOST])
    label = ", ".join(f"{report_ui.short_id(finding['finding_id'])} ({finding['path']})" for finding in chosen[:_MOST])
    label += f" (+{len(chosen) - _MOST})" if len(chosen) > _MOST else ""
    return Continued(f"{text}\n\nThe request is about these findings of a static review. They are hypotheses and may be wrong:\n{said}", tuple(paths), (), label, 0,
                     patch_kind.of(text, tuple(paths)), tuple(finding["finding_id"] for finding in chosen))


def mentions(text: str) -> bool:
    """Whether the text can cite a finding. Only then the saved history is read."""
    return len(text) <= _LONGEST and (_ID.search(text) is not None or any(pattern.search(_folded(text)) for pattern in (_NUMBERED, _EVERY)))
