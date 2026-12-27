"""Persist local Anaconda audits in the native profile-scoped ledger."""
from __future__ import annotations

import hashlib
import json
import ntpath
import os
from pathlib import Path
from uuid import uuid4

from review_ledger.models import LedgerError as LedgerError
from review_ledger.storage import Store as Store

from . import encrypted_fields
from .integrity import BROKEN_EVIDENCE, LOCAL_METHODS, seal, verify_seal
from .ledger_attempts import (
    _save_audit_metrics,
    audit_attempt as audit_attempt,
    conversation_receipt as conversation_receipt,
    recent_attempts as recent_attempts,
)
from .ledger_classes import (
    classes_by_finding as classes_by_finding,
    classify_finding as classify_finding,
    finding_classes as finding_classes,
    findings_for_class as findings_for_class,
)
from .ledger_patches import (
    patch_attempt as patch_attempt,
    patch_record as patch_record,
    patches as patches,
    record_patch as record_patch,
    transition_patch as transition_patch,
    verify_patch as verify_patch,
)
from .ledger_privacy import check_report
from .ledger_store import _audit_metadata, _create_tables, _has_table, _json, _missing, _object, _store
from .privacy import display_path
from .prompt_privacy import SensitivePrompt
from .provenance import require_identity
from .reporting import visit_report_paths
from .review import ProviderError


def _check_locations(report: dict) -> None:
    """Do not retain recognized secrets as path values or as keys of coverage maps."""
    checked = set()

    def check(path):
        if isinstance(path, str) and path not in checked:
            if display_path(path) != path:
                raise SensitivePrompt()
            checked.add(path)

    check(report.get("repository"))
    # A plan also lists unselected files and local imports. Both keys and values can be paths.
    pending = [report.get("planning"), report.get("policy")]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        else:
            check(item)
    visit_report_paths(report, check)


def _prepare(report: dict) -> tuple[dict, list[tuple[str, str, str, str, str, str]]]:
    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    try:
        report = json.loads(_json(report))
    except (TypeError, ValueError) as exc:
        raise ValueError("report must contain JSON-compatible values") from exc

    for key in ("repository", "commit", "scope", "model", "findings"):
        if key not in report:
            raise ValueError(f"report is missing {key}")
    repository = report["repository"]
    if not isinstance(repository, str) or not repository.strip():
        raise ValueError("repository must be a local path")
    repository = str(Path(repository).resolve())
    report["repository"] = repository
    report.pop("audit_id", None)
    check_report(report)
    findings = report.pop("findings")
    if not isinstance(findings, list):
        raise ValueError("findings must be a list")

    prepared = []
    seen = {}
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError("each finding must be an object")
        if not isinstance(finding.get("path"), str) or not finding["path"].strip():
            raise ValueError("finding path must be a nonempty string")
        if type(finding.get("line")) is not int or finding["line"] < 1:
            raise ValueError("finding line must be a positive integer")
        for key in ("quote", "observation", "recommendation"):
            if not isinstance(finding.get(key), str):
                raise ValueError(f"finding {key} must be a string")
        finding.pop("finding_id", None)
        path = finding["path"]
        if ("\\" in path or "\x00" in path or path.startswith("/") or ntpath.splitdrive(path)[0]
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise ValueError("finding path must be a relative Git path without traversal")
        references = finding.get("references", [])
        if not isinstance(references, list) or len(references) > 8:
            raise ValueError("invalid finding references")
        seen_references = {(path, finding["line"], finding["quote"])}
        for reference in references:
            if (not isinstance(reference, dict) or set(reference) != {"role", "path", "line", "quote"}
                    or reference["role"] not in ("source", "sink", "guard", "call", "definition", "context")):
                raise ValueError("invalid finding reference")
            ref_path, ref_line, ref_quote = reference["path"], reference["line"], reference["quote"]
            if (not isinstance(ref_path, str) or not ref_path.strip() or len(ref_path) > 2048
                    or "\\" in ref_path or "\x00" in ref_path or ref_path.startswith("/")
                    or ntpath.splitdrive(ref_path)[0] or any(part in {"", ".", ".."} for part in ref_path.split("/"))
                    or type(ref_line) is not int or ref_line < 1 or not isinstance(ref_quote, str)
                    or not ref_quote.strip() or len(ref_quote) > 2000 or "\x00" in ref_quote
                    or len(ref_quote.splitlines()) != 1 or "\n" in ref_quote or "\r" in ref_quote):
                raise ValueError("invalid finding reference")
            location = (ref_path, ref_line, ref_quote)
            if location in seen_references:
                raise ValueError("duplicate finding reference")
            seen_references.add(location)
        evidence = [os.path.normcase(repository), path, finding["line"], finding["quote"]]
        legacy_identity = _json(evidence)
        legacy_id = "finding_" + hashlib.sha256(legacy_identity.encode("utf-8")).hexdigest()
        identity_parts = [*evidence, finding["observation"]]
        if report.get("method") in LOCAL_METHODS:
            if not isinstance(finding.get("rule_id"), str) or type(finding.get("column")) is not int or finding["column"] < 1:
                raise ValueError("Achado AST requer regra e coluna válidas.")
            identity_parts.extend([finding["rule_id"], finding["column"]])
            legacy_id = ""
        if references:
            identity_parts.append(["references-v1", sorted(
                [[ref["role"], ref["path"], ref["line"], ref["quote"]] for ref in references])])
            legacy_id = ""
        identity = _json(identity_parts)
        finding_id = "finding_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        if finding_id in seen:
            if seen[finding_id] != finding:
                raise ValueError("conflicting duplicate finding")
            continue
        seen[finding_id] = dict(finding)
        finding["finding_id"] = finding_id
        prepared.append((finding_id, identity, legacy_id, legacy_identity,
                         finding["observation"], _json(finding)))
    _check_locations({**report, "findings": findings})
    return report, prepared


def _legacy_matches(conn, finding_id: str, identity: str, observation: str) -> bool:
    row = conn.execute(
        "SELECT identity_json FROM anaconda_findings WHERE finding_id = ?", (finding_id,)
    ).fetchone()
    if row is None or encrypted_fields.unseal(conn, "anaconda_findings.identity_json", (finding_id,), row[0]) != identity:
        return False
    found = False
    rows = conn.execute("SELECT audit_id, finding_json FROM anaconda_audit_findings WHERE finding_id = ?", (finding_id,))
    for audit_id, value in rows:
        raw = encrypted_fields.unseal(conn, "anaconda_audit_findings.finding_json", (audit_id, finding_id), value)
        try:
            finding = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            return False
        if not isinstance(finding, dict) or finding.get("observation") != observation:
            return False
        found = True
    return found


def save(data_dir: Path, report: dict, *, attempt_id: str | None = None) -> dict:
    """Record one audit while sharing stable evidence identities across runs."""
    from .policy import require_current_project

    metadata, findings = _prepare(report)
    execution = metadata.get("provider_execution")
    if isinstance(execution, dict) and execution.get("invocation_id"):
        require_identity(metadata["model"], execution)
        if execution.get("client") != metadata.get("provider") or execution.get("requested_model") != metadata["model"]:
            raise ProviderError("integrity_mismatch", "O recibo não corresponde ao destino da auditoria.")
    metadata.pop("evidence_seal", None)
    if attempt_id is not None:
        metadata["attempt_id"] = attempt_id
    metadata_json = _json(metadata)
    coverage = metadata.get("coverage")
    digests = coverage.get("digests") if isinstance(coverage, dict) else None
    git_blobs = coverage.get("git_blobs") if isinstance(coverage, dict) else None
    coverage_rows = []
    blob_rows = []
    if isinstance(digests, dict) and not metadata.get("source_excerpt"):  # never mark an entire file reviewed from one part
        for path, digest in digests.items():
            if (isinstance(path, str) and path and isinstance(digest, str) and len(digest) == 64
                    and all(char in "0123456789abcdefABCDEF" for char in digest)):
                repository = os.path.normcase(metadata["repository"])
                digest = digest.lower()
                coverage_rows.append((repository, path, digest))
                oid = git_blobs.get(path) if isinstance(git_blobs, dict) else None
                if (isinstance(oid, str) and len(oid) in (40, 64)
                        and all(char in "0123456789abcdef" for char in oid)):
                    blob_rows.append((repository, path, oid, digest))
    audit_id = "audit_" + uuid4().hex
    store = _store(data_dir)
    stored_findings = []
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        require_current_project(conn, metadata["repository"])
        _create_tables(conn)
        payload = encrypted_fields.seal(conn, "anaconda_audits.report_json", (audit_id,), metadata_json)
        conn.execute("INSERT INTO anaconda_audits VALUES (?, ?)", (audit_id, payload))
        conn.executemany("""INSERT INTO anaconda_coverage VALUES (?, ?, ?)
            ON CONFLICT(repository, path) DO UPDATE SET digest = excluded.digest""", coverage_rows)
        conn.executemany("""INSERT INTO anaconda_git_blobs VALUES (?, ?, ?, ?)
            ON CONFLICT(repository, path) DO UPDATE SET oid = excluded.oid, digest = excluded.digest""",
            blob_rows)
        for position, (finding_id, identity_json, legacy_id, legacy_identity, observation, finding_json) in enumerate(findings):
            existing = conn.execute(
                "SELECT 1 FROM anaconda_findings WHERE finding_id = ?", (finding_id,)
            ).fetchone()
            if existing is None and legacy_id and _legacy_matches(conn, legacy_id, legacy_identity, observation):
                finding_id, identity_json = legacy_id, legacy_identity
                finding = json.loads(finding_json)
                finding["finding_id"] = finding_id
                finding_json = _json(finding)
            identity = encrypted_fields.seal(conn, "anaconda_findings.identity_json", (finding_id,), identity_json)
            inserted = conn.execute(
                "INSERT INTO anaconda_findings VALUES (?, ?) ON CONFLICT(finding_id) DO NOTHING",
                (finding_id, identity),
            )
            if not inserted.rowcount:
                existing = conn.execute(
                    "SELECT identity_json FROM anaconda_findings WHERE finding_id = ?", (finding_id,)
                ).fetchone()
                raw = encrypted_fields.unseal(conn, "anaconda_findings.identity_json", (finding_id,), existing[0])
                if raw != identity_json:
                    raise ValueError("finding identity conflict")
            payload = encrypted_fields.seal(conn, "anaconda_audit_findings.finding_json",
                                            (audit_id, finding_id), finding_json)
            conn.execute("INSERT INTO anaconda_audit_findings VALUES (?, ?, ?, ?)",
                         (audit_id, finding_id, position, payload))
            stored_findings.append(finding_json)
        report = {**metadata, "audit_id": audit_id, "findings": [json.loads(row) for row in stored_findings]}
        metadata["evidence_seal"] = report["evidence_seal"] = seal(report)
        payload = encrypted_fields.seal(conn, "anaconda_audits.report_json", (audit_id,), _json(metadata))
        conn.execute("UPDATE anaconda_audits SET report_json = ? WHERE audit_id = ?", (payload, audit_id))
        conn.execute("INSERT INTO anaconda_audit_seals VALUES (?, ?)", (audit_id, report["evidence_seal"]["root"]))
        if attempt_id is not None:
            # A report can omit the provider, but a stated destination must match the open attempt.
            updated = conn.execute("""UPDATE anaconda_attempts SET state='completed', finished_at=?, audit_id=?
                WHERE attempt_id=? AND selection_id=? AND commit_oid=? AND model=?
                  AND provider=COALESCE(?, provider) AND state='started'""",
                (metadata["finished_at"], audit_id, attempt_id, metadata["selection_id"], metadata["commit"],
                 metadata["model"], metadata.get("provider")))
            if updated.rowcount != 1:
                raise ValueError("A tentativa não corresponde à auditoria em andamento.")
            _save_audit_metrics(conn, attempt_id, metadata.get("started_at"), metadata.get("provider_execution"))
    return report


def _verified_report(conn, audit_id, metadata):
    """Assemble and verify a report against the same SQLite read transaction."""
    rows = conn.execute("SELECT finding_id, finding_json FROM anaconda_audit_findings "
                        "WHERE audit_id = ? ORDER BY position", (audit_id,))
    findings = []
    for finding_id, value in rows:
        raw = encrypted_fields.unseal(conn, "anaconda_audit_findings.finding_json", (audit_id, finding_id), value)
        findings.append(_object(raw, BROKEN_EVIDENCE))
    report = {**metadata, "audit_id": audit_id, "findings": findings}
    anchor = None
    if _has_table(conn, "anaconda_audit_seals"):
        anchor = conn.execute("SELECT root FROM anaconda_audit_seals WHERE audit_id=?", (audit_id,)).fetchone()
    if anchor is not None and report.get("evidence_seal") is None:
        raise ValueError("Selo de integridade ausente.")
    verify_seal(report, anchor[0] if anchor is not None else None)
    _check_locations(report)
    check_report(report)
    return report


def load(data_dir: Path, audit_id: str) -> dict:
    """Load the exact contents recorded for one local audit."""
    if not isinstance(audit_id, str) or not audit_id.strip():
        raise ValueError("audit ID must be a nonempty string")
    store = _store(data_dir)
    if _missing(store):
        raise ValueError(f"ID de análise não encontrado: {audit_id}.")
    with store.read_only() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            tables = _has_table(conn, "anaconda_audits")
            row = conn.execute(
                "SELECT report_json FROM anaconda_audits WHERE audit_id = ?", (audit_id,)
            ).fetchone() if tables else None
            if row is None:
                raise ValueError(f"ID de análise não encontrado: {audit_id}.")
            raw = encrypted_fields.unseal(conn, "anaconda_audits.report_json", (audit_id,), row[0])
            return _verified_report(conn, audit_id, _audit_metadata(raw))
        finally:
            conn.rollback()
