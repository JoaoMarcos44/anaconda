"""Indexed prior coverage and a manual lifecycle for recorded local findings."""
from __future__ import annotations

from itertools import islice
import json
import os
from pathlib import Path
import re

from review_ledger.storage import now

from .ledger import _has_table, _missing, _store


_NEXT = {
    "HYPOTHESIS": {"UNDER_REVIEW"},
    "UNDER_REVIEW": {"SUPPORTED", "REJECTED"},
    "SUPPORTED": {"HUMAN_VERIFIED", "UNDER_REVIEW"},
    "HUMAN_VERIFIED": {"REPORTED", "PATCHED"},
    "REPORTED": {"PATCHED"},
    "REJECTED": {"UNDER_REVIEW"},
    "PATCHED": {"UNDER_REVIEW"},
}


def prior_coverage(data_dir: Path, repository: str, paths=None) -> dict[str, str]:
    """Return the most recently recorded digest for each requested Git path."""
    if not isinstance(repository, str) or not repository.strip():
        raise ValueError("repository must be a local path")
    repository = os.path.normcase(str(Path(repository).resolve()))
    if isinstance(paths, (str, bytes)):
        raise ValueError("paths must be a collection of strings")
    if paths is not None:
        try:
            paths = iter(paths)
        except TypeError as exc:
            raise ValueError("paths must be a collection of strings") from exc

    store = _store(data_dir)
    if _missing(store):
        return {}
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_coverage"):
                return {}
            if paths is None:
                rows = conn.execute(
                    "SELECT path, digest FROM anaconda_coverage WHERE repository = ?", (repository,)
                )
                return {row[0]: row[1] for row in rows}
            result = {}
            while chunk := tuple(islice(paths, 32)):
                if any(not isinstance(path, str) for path in chunk):
                    raise ValueError("paths must be a collection of strings")
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT path, digest FROM anaconda_coverage WHERE repository = ? AND path IN ({placeholders})",
                    (repository, *chunk),
                )
                result.update((row[0], row[1]) for row in rows)
            return result
        finally:
            conn.rollback()


def prior_git_blobs(data_dir: Path, repository: str, paths) -> dict[str, str | None]:
    """Return submitted paths and their Git OIDs when the coverage still matches."""
    if not isinstance(repository, str) or not repository.strip():
        raise ValueError("repository must be a local path")
    repository = os.path.normcase(str(Path(repository).resolve()))
    if isinstance(paths, (str, bytes)):
        raise ValueError("paths must be a collection of strings")
    try:
        paths = iter(paths)
    except TypeError as exc:
        raise ValueError("paths must be a collection of strings") from exc

    store = _store(data_dir)
    if _missing(store):
        return {}
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_coverage"):
                return {}
            has_blobs = _has_table(conn, "anaconda_git_blobs")
            select = ("SELECT c.path, b.oid FROM anaconda_coverage c "
                      "LEFT JOIN anaconda_git_blobs b ON b.repository = c.repository "
                      "AND b.path = c.path AND b.digest = c.digest " if has_blobs else
                      "SELECT c.path, NULL FROM anaconda_coverage c ")
            result = {}
            while chunk := tuple(islice(paths, 32)):
                if any(not isinstance(path, str) for path in chunk):
                    raise ValueError("paths must be a collection of strings")
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    select + f"WHERE c.repository = ? AND c.path IN ({placeholders})",
                    (repository, *chunk),
                )
                result.update((row[0], row[1]) for row in rows)
            return result
        finally:
            conn.rollback()


def _validate_finding(finding_id: str) -> None:
    if not isinstance(finding_id, str) or not finding_id.strip():
        raise ValueError("finding ID must be a nonempty string")


def _require_finding(conn, finding_id: str, repository: Path | None = None) -> None:
    row = None
    if _has_table(conn, "anaconda_findings"):
        row = conn.execute("SELECT identity_json FROM anaconda_findings WHERE finding_id = ?", (finding_id,)).fetchone()
    if row is None:
        raise ValueError(f"ID do achado não encontrado: {finding_id}.")
    if repository is not None:
        try:
            identity = json.loads(row[0])
        except (ValueError, TypeError, RecursionError):
            identity = None
        if not isinstance(identity, list) or not identity:
            raise ValueError("Identidade de achado inválida no Ledger.")
        if identity[0] != os.path.normcase(str(repository.resolve())):
            raise ValueError("O achado pertence a outro repositório.")


def _status(conn, finding_id: str, through: int | None = None, *, repository: Path | None = None) -> dict:
    _require_finding(conn, finding_id, repository)
    history = []
    if _has_table(conn, "anaconda_finding_events"):
        query = "SELECT from_state, to_state, note, timestamp FROM anaconda_finding_events WHERE finding_id = ?"
        params = (finding_id,)
        if through is not None:
            query += " AND sequence <= ?"
            params += (through,)
        for row in conn.execute(query + " ORDER BY sequence", params):
            if row[0] not in _NEXT or row[1] not in _NEXT:
                raise ValueError("Falha de integridade no histórico do achado.")
            history.append({"from": row[0], "to": row[1], "note": row[2], "timestamp": row[3]})
    return {"finding_id": finding_id, "state": history[-1]["to"] if history else "HYPOTHESIS",
            "history": history}


_SHORT_FINDING = re.compile(r"(?:finding_)?([0-9a-f]{8,64})", re.IGNORECASE)


def _finding_candidates(data_dir: Path, prefix: str, repository: Path | None) -> list[str]:
    """Full IDs starting with ``finding_<prefix>`` in this repository (hex only: safe in LIKE)."""
    store = _store(data_dir)
    if _missing(store):
        return []
    key = os.path.normcase(str(repository.resolve())) if repository is not None else None
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_findings"):
                return []
            rows = conn.execute("SELECT finding_id, identity_json FROM anaconda_findings WHERE finding_id LIKE ? "
                                "ORDER BY finding_id", (f"finding_{prefix}%",)).fetchall()
        finally:
            conn.rollback()
    found = []
    for finding_id, identity in rows:
        try:
            owner = json.loads(identity)[0]
        except (ValueError, TypeError, IndexError, KeyError, RecursionError):
            continue
        if key is None or owner == key:
            found.append(finding_id)
    return found


def resolve_finding_id(data_dir: Path, text: str, *, repository: Path | None = None) -> str:
    """A unique prefix of 8+ hex digits, with or without ``finding_``, becomes the full ID; anything else is returned."""
    match = _SHORT_FINDING.fullmatch(text.strip()) if isinstance(text, str) else None
    if match is None:
        return text
    prefix = match.group(1).lower()
    if len(prefix) == 64:  # a full ID: no lookup, so the usual errors (e.g. another repository) still apply
        return "finding_" + prefix
    candidates = _finding_candidates(data_dir, prefix, repository)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(f"ID do achado não encontrado: {text.strip()}.")
    shown = ", ".join(candidate[len("finding_"):][:12] for candidate in candidates[:5])
    more = f" e mais {len(candidates) - 5}" if len(candidates) > 5 else ""
    raise ValueError(f"ID curto ambíguo: {prefix} corresponde a {len(candidates)} achados ({shown}{more}). "
                     "Use mais dígitos.")


def finding_detail(data_dir: Path, finding_id: str) -> dict | None:
    """The finding as last recorded in an audit (path, line, rule...), for display only."""
    store = _store(data_dir)
    if _missing(store):
        return None
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_audit_findings"):
                return None
            row = conn.execute("SELECT finding_json FROM anaconda_audit_findings WHERE finding_id = ? "
                               "ORDER BY rowid DESC LIMIT 1", (finding_id,)).fetchone()
        finally:
            conn.rollback()
    try:
        detail = json.loads(row[0]) if row else None
    except (ValueError, TypeError, RecursionError):
        return None
    return detail if isinstance(detail, dict) else None


def next_states(state: str) -> list[str]:
    return sorted(_NEXT[state])


def audit_decisions(data_dir: Path, report: dict) -> dict[str, dict]:
    """Read all manual decisions at one point in time without altering the original audit."""
    if not report["findings"]:
        return {}
    store = _store(data_dir)
    if _missing(store):
        raise ValueError("O perfil que contém as decisões está indisponível.")
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            return {finding["finding_id"]: _status(conn, finding["finding_id"]) for finding in report["findings"]}
        finally:
            conn.rollback()


def status(data_dir: Path, finding_id: str, *, repository: Path | None = None) -> dict:
    """Return the current manual state and ordered transition history."""
    _validate_finding(finding_id)
    store = _store(data_dir)
    if _missing(store):
        raise ValueError(f"ID do achado não encontrado: {finding_id}.")
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            return _status(conn, finding_id, repository=repository)
        finally:
            conn.rollback()


def transition(data_dir: Path, finding_id: str, target: str, note: str, *, repository: Path | None = None) -> dict:
    """Record an allowed manual transition with its note and UTC timestamp."""
    _validate_finding(finding_id)
    if not isinstance(target, str) or target not in _NEXT:
        raise ValueError("invalid target state")
    if not isinstance(note, str) or not note.strip():
        raise ValueError("transition note is required")
    store = _store(data_dir)
    if _missing(store):
        raise ValueError(f"ID do achado não encontrado: {finding_id}.")
    with store.connect() as conn:
        with store.transaction(conn):
            store._checked_version(conn)
            _require_finding(conn, finding_id, repository)
            conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_finding_events (
                sequence INTEGER PRIMARY KEY,
                finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
                from_state TEXT NOT NULL,
                to_state TEXT NOT NULL,
                note TEXT NOT NULL,
                timestamp TEXT NOT NULL
            )""")
            conn.execute("""CREATE INDEX IF NOT EXISTS anaconda_finding_events_by_finding
                ON anaconda_finding_events(finding_id, sequence)""")
            previous = conn.execute("""SELECT to_state FROM anaconda_finding_events
                WHERE finding_id = ? ORDER BY sequence DESC LIMIT 1""", (finding_id,)).fetchone()
            current = previous[0] if previous else "HYPOTHESIS"
            if target not in _NEXT.get(current, set()):
                raise ValueError(f"transition from {current} to {target} is not allowed")
            sequence = conn.execute("""INSERT INTO anaconda_finding_events
                (finding_id, from_state, to_state, note, timestamp) VALUES (?, ?, ?, ?, ?)""",
                (finding_id, current, target, note, now())).lastrowid
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            return _status(conn, finding_id, through=sequence)
        finally:
            conn.rollback()
