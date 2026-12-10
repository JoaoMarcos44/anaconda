"""Persist local Anaconda audits in the native profile-scoped ledger."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import ntpath
import os
import time
from pathlib import Path
from uuid import uuid4

from review_ledger.models import LedgerError
from review_ledger.storage import Store

from .integrity import merkle, seal, verify_seal
from .privacy import display_path
from .provenance import failure_category, identity, require_identity
from .review import ProviderError


def _store(data_dir: Path) -> Store:
    data_dir = Path(data_dir)
    profile_key = hashlib.sha256(str(data_dir.resolve()).encode()).hexdigest()
    return Store(data_dir, profile_key)


def _missing(store) -> bool:
    return not store.path.exists() and not store.path.is_symlink() and not store.data_dir.is_symlink()


def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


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
        if report.get("method") == "static_ast":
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
    return report, prepared


def _legacy_matches(conn, finding_id: str, identity: str, observation: str) -> bool:
    row = conn.execute(
        "SELECT identity_json FROM anaconda_findings WHERE finding_id = ?", (finding_id,)
    ).fetchone()
    if row is None or row[0] != identity:
        return False
    found = False
    for row in conn.execute("SELECT finding_json FROM anaconda_audit_findings WHERE finding_id = ?", (finding_id,)):
        try:
            finding = json.loads(row[0])
        except (TypeError, ValueError):
            return False
        if not isinstance(finding, dict) or finding.get("observation") != observation:
            return False
        found = True
    return found


def _create_tables(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_audits (
        audit_id TEXT PRIMARY KEY,
        report_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_audit_seals (
        audit_id TEXT PRIMARY KEY REFERENCES anaconda_audits(audit_id),
        root TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_attempts (
        attempt_id TEXT PRIMARY KEY,
        selection_id TEXT NOT NULL,
        commit_oid TEXT NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        state TEXT NOT NULL CHECK (state IN ('started','completed','failed','interrupted','refused')),
        audit_id TEXT UNIQUE REFERENCES anaconda_audits(audit_id),
        CHECK ((state = 'started') = (finished_at IS NULL)),
        CHECK ((state = 'completed') = (audit_id IS NOT NULL))
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_provider_receipts (
        receipt_id TEXT PRIMARY KEY,
        audit_attempt_id TEXT UNIQUE REFERENCES anaconda_attempts(attempt_id),
        started_at TEXT NOT NULL,
        data_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS anaconda_receipts_by_start ON anaconda_provider_receipts(started_at)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_findings (
        finding_id TEXT PRIMARY KEY,
        identity_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_audit_findings (
        audit_id TEXT NOT NULL REFERENCES anaconda_audits(audit_id),
        finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
        position INTEGER NOT NULL CHECK (position >= 0),
        finding_json TEXT NOT NULL,
        PRIMARY KEY (audit_id, finding_id),
        UNIQUE (audit_id, position)
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS anaconda_audit_findings_by_finding
        ON anaconda_audit_findings(finding_id)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_coverage (
        repository TEXT NOT NULL,
        path TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY (repository, path)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_git_blobs (
        repository TEXT NOT NULL,
        path TEXT NOT NULL,
        oid TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY (repository, path)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_patches (
        id TEXT PRIMARY KEY,
        criado_em TEXT NOT NULL,
        commit_base TEXT NOT NULL,
        pedido_sha256 TEXT NOT NULL,
        diff_sha256 TEXT,
        arquivos TEXT NOT NULL,
        estado TEXT NOT NULL CHECK (estado IN ('PROPOSTO','VALIDADO','REJEITADO','APLICADO','DESCARTADO')),
        recibo_provedor TEXT,
        desfechos TEXT,
        motivo TEXT,
        transicoes TEXT NOT NULL,
        selo TEXT NOT NULL
    )""")


def _failure_state(exc):
    if isinstance(exc, (KeyboardInterrupt, SystemExit, GeneratorExit)) or (isinstance(exc, ProviderError) and exc.kind == "interrupted"):
        return "interrupted"
    if isinstance(exc, ProviderError) and exc.kind in {
        "authentication_rejected", "access_rejected", "provider_refusal", "permission_denied",
    }:
        return "refused"
    return "failed"


def _failure_metrics(execution, exc, started, state):
    # Only typed adapter measurements may enter the journal. Do not persist raw diagnostics.
    if isinstance(exc, (ProviderError, KeyboardInterrupt)):
        execution.update(getattr(exc, "execution", {}))
        if (usage := getattr(exc, "usage", None)) is not None:
            execution["usage"] = usage
    execution.setdefault("elapsed_ms", round((time.monotonic() - started) * 1000))
    execution.setdefault("reported_model", None)
    execution.setdefault("usage", None)
    execution["outcome"] = exc.kind if isinstance(exc, ProviderError) else state
    execution["category"] = failure_category(execution["outcome"])
    execution["evaluation_status"] = "inconclusive"
    execution["identity_status"] = ("mismatch" if execution["outcome"] == "model_mismatch"
                                    else identity(execution.get("requested_model"), execution["reported_model"]))


def _receipt_seal(receipt_id, data, binding):
    version = data.get("receipt_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Falha de integridade no recibo da execução do provedor.")
    subject = {key: binding.get(key) for key in ("provider", "model", "commit", "selection_id")}
    if version == 2:
        subject.update({key: binding.get(key) for key in ("state", "started_at", "finished_at", "audit_id")})
    contents = {key: value for key, value in data.items() if key != "receipt_seal"}
    return merkle([{"kind": f"provider-receipt-v{version}", "id": receipt_id, **subject}, contents])


def _save_audit_metrics(conn, attempt_id, started_at, execution):
    binding = conn.execute('SELECT provider, model, commit_oid AS "commit", selection_id, '
                           'state, started_at, finished_at, audit_id FROM anaconda_attempts '
                           'WHERE attempt_id=?', (attempt_id,)).fetchone()
    if binding is None or (started_at is not None and binding["started_at"] != started_at):
        raise ValueError("A tentativa não corresponde ao recibo da execução do provedor.")
    data = {"receipt_version": 2}
    if execution is not None:
        data["provider_execution"] = execution
    data["receipt_seal"] = _receipt_seal(attempt_id, data, dict(binding))
    conn.execute("INSERT INTO anaconda_provider_receipts VALUES (?, ?, ?, ?)",
                 (attempt_id, attempt_id, binding["started_at"], _json(data)))


def _finish_open_attempt(store, attempt_id, started_at, execution, started, state, exc, *, unknown_elapsed=False):
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        row = conn.execute("SELECT state FROM anaconda_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is None:
            raise LedgerError("missing_attempt", "Audit attempt is missing")
        if row["state"] != "started":
            return False
        if execution is not None:
            if unknown_elapsed:
                execution.setdefault("elapsed_ms", None)
            _failure_metrics(execution, exc, started, state)
        conn.execute("""UPDATE anaconda_attempts SET state=?, finished_at=?
            WHERE attempt_id=? AND state='started'""",
            (state, datetime.now(timezone.utc).isoformat(), attempt_id))
        _save_audit_metrics(conn, attempt_id, started_at, execution)
        return True


@contextmanager
def conversation_receipt(data_dir, *, provider, model, commit, selection_id):
    """Journal only runtime metadata. A conversation never creates findings or a source audit."""
    store = _store(data_dir)
    receipt_id = "chat_" + uuid4().hex
    started_at = datetime.now(timezone.utc).isoformat()
    record = {"attempt_id": receipt_id, "kind": "conversation", "model": display_path(model), "provider": provider,
              "commit": commit, "selection_id": selection_id, "audit_id": None,
              "started_at": started_at, "finished_at": None, "state": "started"}
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        conn.execute("INSERT INTO anaconda_provider_receipts VALUES (?, NULL, ?, ?)", (receipt_id, started_at, _json(record)))
    execution = {"requested_model": model}
    started = time.monotonic()
    try:
        yield receipt_id, execution
        record["state"] = "completed"
        execution["outcome"] = "completed"
    except (Exception, KeyboardInterrupt) as exc:
        record["state"] = _failure_state(exc)
        _failure_metrics(execution, exc, started, record["state"])
        raise
    finally:
        if record["state"] != "started":
            record.update(provider_execution=execution, finished_at=datetime.now(timezone.utc).isoformat())
            record["receipt_seal"] = _receipt_seal(receipt_id, record, record)
            with store.connect() as conn, store.transaction(conn):
                store._checked_version(conn)
                conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?", (_json(record), receipt_id))


@contextmanager
def audit_attempt(data_dir: Path, *, selection_id: str, commit: str, provider: str, model: str,
                 started_at: str, execution: dict | None = None):
    """Commit intent before provider access; abrupt termination leaves an open attempt."""
    store = _store(data_dir)
    attempt_id = "attempt_" + uuid4().hex
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        conn.execute("""INSERT INTO anaconda_attempts
            (attempt_id, selection_id, commit_oid, provider, model, started_at, state)
            VALUES (?, ?, ?, ?, ?, ?, 'started')""",
            (attempt_id, selection_id, commit, provider, display_path(model), started_at))
    started = time.monotonic()
    try:
        yield attempt_id
    except BaseException as exc:
        state = _failure_state(exc)
        try:
            _finish_open_attempt(store, attempt_id, started_at, execution, started, state, exc,
                                 unknown_elapsed=isinstance(exc, (SystemExit, GeneratorExit)))
        except (OSError, LedgerError) as journal_error:
            raise RuntimeError("O desfecho da tentativa não pôde ser gravado. Consulte --attempts.") from journal_error
        raise
    else:
        error = RuntimeError("Audit attempt ended without a saved report.")
        try:
            unfinished = _finish_open_attempt(store, attempt_id, started_at, execution, started, "failed", error,
                                               unknown_elapsed=True)
        except (OSError, LedgerError) as journal_error:
            raise RuntimeError("O desfecho da tentativa não pôde ser gravado. Consulte --attempts.") from journal_error
        if unfinished:
            raise error


def recent_attempts(data_dir: Path, attempt_id: str = "") -> list[dict]:
    """Read recent attempts or one known ID without initializing an empty profile."""
    store = _store(data_dir)
    if _missing(store):
        return []
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_attempts"):
                return []
            query = """SELECT attempt_id, selection_id, commit_oid AS "commit", provider, model,
                       started_at, finished_at, state, audit_id FROM anaconda_attempts"""
            if attempt_id:
                rows = conn.execute(query + " WHERE attempt_id=?", (attempt_id,))
            else:
                rows = conn.execute(query + " ORDER BY rowid DESC LIMIT 100")
            attempts = [dict(row) for row in rows]
            for attempt in attempts:
                attempt["receipt_integrity"] = {"version": None, "status": "unsealed", "coverage": "none",
                                                "authenticity": "not_established"}
            if _has_table(conn, "anaconda_provider_receipts"):
                sql = "SELECT receipt_id, audit_attempt_id, started_at, data_json FROM anaconda_provider_receipts"
                audits = {row["attempt_id"]: row for row in attempts}
                if attempt_id:
                    receipts = conn.execute(sql + " WHERE receipt_id=? OR audit_attempt_id=?",
                                            (attempt_id, attempt_id)).fetchall()
                else:
                    receipts = conn.execute(sql + " WHERE audit_attempt_id IS NULL "
                                            "ORDER BY started_at DESC, rowid DESC LIMIT 100").fetchall()
                    if audits:
                        placeholders = ",".join("?" for _ in audits)
                        receipts.extend(conn.execute(sql + f" WHERE audit_attempt_id IN ({placeholders}) "
                                                     f"OR receipt_id IN ({placeholders})",
                                                     (*audits, *audits)).fetchall())
                seen = set()
                for receipt in receipts:
                    row = json.loads(receipt["data_json"])
                    key = receipt["receipt_id"]
                    if key in seen:
                        continue
                    seen.add(key)
                    linked = receipt["audit_attempt_id"]
                    binding = (audits.get(linked) or audits.get(key)) if linked is not None else row
                    if (linked is None and key in audits) or (binding is not None and linked is not None
                                                              and (linked != key or binding["attempt_id"] != linked)):
                        raise ValueError("Falha de integridade no recibo da execução do provedor.")
                    if binding is None:
                        continue
                    sealed = ("receipt_version" in row or "receipt_seal" in row
                              or "evaluation_status" in (row.get("provider_execution") or {}))
                    if sealed:
                        if row.get("receipt_seal") != _receipt_seal(key, row, binding):
                            raise ValueError("Falha de integridade no recibo da execução do provedor.")
                        if (receipt["audit_attempt_id"] is not None and row.get("receipt_version", 1) == 2
                                and (receipt["audit_attempt_id"] != key or receipt["started_at"] != binding["started_at"])):
                            raise ValueError("Falha de integridade no recibo da execução do provedor.")
                    if receipt["audit_attempt_id"] is None:
                        attempts.append(row)
                    else:
                        binding.update({name: value for name, value in row.items() if name not in binding})
                        if sealed:
                            version = row.get("receipt_version", 1)
                            binding["receipt_integrity"] = {
                                "version": version, "status": "verified",
                                "coverage": "execution_and_attempt_metadata" if version == 2 else "execution_and_binding",
                                "authenticity": "not_established",
                            }
                attempts.sort(key=lambda row: row["started_at"], reverse=True)
                del attempts[100:]
            return attempts
        finally:
            conn.rollback()


def save(data_dir: Path, report: dict, *, attempt_id: str | None = None) -> dict:
    """Record one audit while sharing stable evidence identities across runs."""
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
    if isinstance(digests, dict):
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
        _create_tables(conn)
        conn.execute("INSERT INTO anaconda_audits VALUES (?, ?)", (audit_id, metadata_json))
        conn.executemany("""INSERT INTO anaconda_coverage VALUES (?, ?, ?)
            ON CONFLICT(repository, path) DO UPDATE SET digest = excluded.digest""", coverage_rows)
        conn.executemany("""INSERT INTO anaconda_git_blobs VALUES (?, ?, ?, ?)
            ON CONFLICT(repository, path) DO UPDATE SET oid = excluded.oid, digest = excluded.digest""",
            blob_rows)
        for position, (finding_id, identity, legacy_id, legacy_identity, observation, finding_json) in enumerate(findings):
            existing = conn.execute(
                "SELECT 1 FROM anaconda_findings WHERE finding_id = ?", (finding_id,)
            ).fetchone()
            if existing is None and legacy_id and _legacy_matches(conn, legacy_id, legacy_identity, observation):
                finding_id, identity = legacy_id, legacy_identity
                finding = json.loads(finding_json)
                finding["finding_id"] = finding_id
                finding_json = _json(finding)
            inserted = conn.execute(
                "INSERT INTO anaconda_findings VALUES (?, ?) ON CONFLICT(finding_id) DO NOTHING",
                (finding_id, identity),
            )
            if not inserted.rowcount:
                existing = conn.execute(
                    "SELECT identity_json FROM anaconda_findings WHERE finding_id = ?", (finding_id,)
                ).fetchone()
                if existing[0] != identity:
                    raise ValueError("finding identity conflict")
            conn.execute("INSERT INTO anaconda_audit_findings VALUES (?, ?, ?, ?)",
                         (audit_id, finding_id, position, finding_json))
            stored_findings.append(finding_json)
        report = {**metadata, "audit_id": audit_id, "findings": [json.loads(row) for row in stored_findings]}
        metadata["evidence_seal"] = report["evidence_seal"] = seal(report)
        conn.execute("UPDATE anaconda_audits SET report_json = ? WHERE audit_id = ?", (_json(metadata), audit_id))
        conn.execute("INSERT INTO anaconda_audit_seals VALUES (?, ?)", (audit_id, report["evidence_seal"]["root"]))
        if attempt_id is not None:
            updated = conn.execute("""UPDATE anaconda_attempts SET state='completed', finished_at=?, audit_id=?
                WHERE attempt_id=? AND selection_id=? AND commit_oid=? AND state='started'""",
                (metadata["finished_at"], audit_id, attempt_id, metadata["selection_id"], metadata["commit"]))
            if updated.rowcount != 1:
                raise ValueError("A tentativa não corresponde à auditoria em andamento.")
            _save_audit_metrics(conn, attempt_id, metadata.get("started_at"), metadata.get("provider_execution"))
    return report


def _verified_report(conn, audit_id, metadata):
    """Assemble and verify a report against the same SQLite read transaction."""
    report = {**metadata, "audit_id": audit_id, "findings": [json.loads(item[0]) for item in conn.execute(
        "SELECT finding_json FROM anaconda_audit_findings WHERE audit_id = ? ORDER BY position", (audit_id,),
    )]}
    anchor = None
    if _has_table(conn, "anaconda_audit_seals"):
        anchor = conn.execute("SELECT root FROM anaconda_audit_seals WHERE audit_id=?", (audit_id,)).fetchone()
    if anchor is not None and report.get("evidence_seal") is None:
        raise ValueError("Selo de integridade ausente.")
    verify_seal(report, anchor[0] if anchor is not None else None)
    return report


def load(data_dir: Path, audit_id: str) -> dict:
    """Load the exact contents recorded for one local audit."""
    if not isinstance(audit_id, str) or not audit_id.strip():
        raise ValueError("audit ID must be a nonempty string")
    store = _store(data_dir)
    if _missing(store):
        raise ValueError(f"unknown audit ID: {audit_id}")
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            tables = _has_table(conn, "anaconda_audits")
            row = conn.execute(
                "SELECT report_json FROM anaconda_audits WHERE audit_id = ?", (audit_id,)
            ).fetchone() if tables else None
            if row is None:
                raise ValueError(f"unknown audit ID: {audit_id}")
            return _verified_report(conn, audit_id, json.loads(row[0]))
        finally:
            conn.rollback()


_TRANSICOES_PATCH = {"PROPOSTO": {"VALIDADO", "REJEITADO", "DESCARTADO"},
                     "VALIDADO": {"APLICADO", "DESCARTADO"}}
_COLUNAS_JSON_PATCH = ("arquivos", "recibo_provedor", "desfechos", "transicoes", "selo")
_FALHA_SELO_PATCH = "Falha de integridade no registro do patch."


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hex(valor, nome: str, tamanhos=(64,)) -> str:
    if not isinstance(valor, str) or len(valor) not in tamanhos or any(c not in "0123456789abcdef" for c in valor):
        raise ValueError(f"{nome} deve ser hexadecimal minúsculo de {'/'.join(map(str, tamanhos))} caracteres.")
    return valor


def _arquivos_patch(arquivos) -> list[str]:
    if not isinstance(arquivos, (list, tuple)):
        raise ValueError("arquivos deve ser uma lista de caminhos relativos.")
    for caminho in arquivos:
        if (not isinstance(caminho, str) or not caminho.strip() or "\\" in caminho or "\x00" in caminho
                or caminho.startswith("/") or ntpath.splitdrive(caminho)[0]
                or any(parte in {"", ".", ".."} for parte in caminho.split("/"))):
            raise ValueError("arquivos deve conter caminhos Git relativos sem travessia.")
    return list(arquivos)


def _json_opcional(valor, nome: str):
    if valor is None:
        return None
    try:
        return json.loads(_json(valor))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{nome} deve conter valores compatíveis com JSON.") from exc


def _patch_seal(registro: dict) -> dict:
    cabecalho = {k: v for k, v in registro.items() if k not in {"selo", "transicoes"}}
    return merkle([{"kind": "anaconda-patch-v1", **cabecalho}, *registro["transicoes"]])


def verificar_patch(registro: dict) -> dict:
    """Recalcula o selo Merkle do registro; diverge → ValueError."""
    selo = registro.get("selo")
    try:
        esperado = _patch_seal(registro)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(_FALHA_SELO_PATCH) from exc
    if (not isinstance(selo, dict) or not isinstance(selo.get("root"), str) or selo != esperado
            or not hmac.compare_digest(selo["root"], esperado["root"])):
        raise ValueError(_FALHA_SELO_PATCH)
    return {"status": "verified", **esperado}


def _registro_patch(row) -> dict:
    registro = dict(row)
    try:
        for coluna in _COLUNAS_JSON_PATCH:
            if registro[coluna] is not None:
                registro[coluna] = json.loads(registro[coluna])
    except ValueError as exc:
        raise ValueError(_FALHA_SELO_PATCH) from exc
    verificar_patch(registro)
    return registro


def _gravar_patch(conn, registro: dict, *, novo: bool) -> dict:
    registro = {**registro, "selo": None}
    registro["selo"] = _patch_seal(registro)
    valores = {k: (_json(v) if k in _COLUNAS_JSON_PATCH and v is not None else v) for k, v in registro.items()}
    if novo:
        colunas = ",".join(valores)
        conn.execute(f"INSERT INTO anaconda_patches ({colunas}) VALUES ({','.join('?' for _ in valores)})",
                     tuple(valores.values()))
    else:
        campos = [k for k in valores if k != "id"]
        conn.execute(f"UPDATE anaconda_patches SET {','.join(f'{k}=?' for k in campos)} WHERE id=?",
                     (*(valores[k] for k in campos), registro["id"]))
    return registro


def registrar_patch(data_dir: Path, *, commit_base: str, pedido_sha256: str, diff_sha256: str | None = None,
                    arquivos=()) -> str:
    """Grava a intenção (PROPOSTO) antes de qualquer ação e devolve o ID do patch."""
    criado_em = _agora()
    registro = {
        "id": "patch_" + uuid4().hex, "criado_em": criado_em,
        "commit_base": _hex(commit_base, "commit_base", (40, 64)),
        "pedido_sha256": _hex(pedido_sha256, "pedido_sha256"),
        "diff_sha256": None if diff_sha256 is None else _hex(diff_sha256, "diff_sha256"),
        "arquivos": _arquivos_patch(arquivos), "estado": "PROPOSTO",
        "recibo_provedor": None, "desfechos": None, "motivo": None,
        "transicoes": [{"estado": "PROPOSTO", "em": criado_em}],
    }
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        _gravar_patch(conn, registro, novo=True)
    return registro["id"]


def vincular_proposta(data_dir: Path, patch_id: str, *, diff_sha256: str, arquivos,
                      recibo_provedor, desfechos) -> dict:
    """Vincula uma resposta imutável ao estado PROPOSTO, antes de qualquer execução do candidato."""
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        row = conn.execute("SELECT * FROM anaconda_patches WHERE id=?", (patch_id,)).fetchone()
        if row is None:
            raise ValueError(f"Patch desconhecido: {patch_id}")
        atual = _registro_patch(row)
        if atual["estado"] != "PROPOSTO":
            raise ValueError(f"Só patches PROPOSTO podem receber a resposta; este está {atual['estado']}.")
        if atual["diff_sha256"] is not None or atual["desfechos"] is not None:
            raise ValueError("A resposta do patch PROPOSTO já foi registrada e não pode ser trocada.")
        novo = {
            **atual,
            "diff_sha256": _hex(diff_sha256, "diff_sha256"),
            "arquivos": _arquivos_patch(arquivos),
            "recibo_provedor": _json_opcional(recibo_provedor, "recibo_provedor"),
            "desfechos": _json_opcional(desfechos, "desfechos"),
        }
        return _gravar_patch(conn, novo, novo=False)


def _transicao(atual: dict, estado: str, *, diff_sha256=None, arquivos=None, recibo_provedor=None,
               desfechos=None, motivo=None) -> dict:
    if estado not in _TRANSICOES_PATCH.get(atual["estado"], set()):
        raise ValueError(f"Transição de patch inválida: {atual['estado']} → {estado}.")
    if motivo is not None and not isinstance(motivo, str):
        raise ValueError("motivo deve ser texto.")
    novo = dict(atual)
    if diff_sha256 is not None:
        if atual["diff_sha256"] not in (None, diff_sha256):
            raise ValueError("O diff do patch já foi registrado e não pode ser trocado.")
        novo["diff_sha256"] = _hex(diff_sha256, "diff_sha256")
    if arquivos is not None:
        novo["arquivos"] = _arquivos_patch(arquivos)
    for campo, valor in (("recibo_provedor", recibo_provedor), ("desfechos", desfechos)):
        if valor is not None:
            novo[campo] = _json_opcional(valor, campo)
    if motivo is not None:
        novo["motivo"] = motivo
    novo["estado"] = estado
    novo["transicoes"] = [*atual["transicoes"], {"estado": estado, "em": _agora()}]
    return novo


def transicionar_patch(data_dir: Path, patch_id: str, estado: str, *, somente_de: str | None = None,
                       **campos) -> dict | None:
    """Aplica uma transição válida, grava data/hora e recalcula o selo; inválida → ValueError."""
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        row = conn.execute("SELECT * FROM anaconda_patches WHERE id=?", (patch_id,)).fetchone()
        if row is None:
            raise ValueError(f"Patch desconhecido: {patch_id}")
        atual = _registro_patch(row)
        if somente_de is not None and atual["estado"] != somente_de:
            return None
        return _gravar_patch(conn, _transicao(atual, estado, **campos), novo=False)


@contextmanager
def patch_attempt(data_dir: Path, *, commit_base: str, pedido_sha256: str, diff_sha256: str | None = None,
                  arquivos=()):
    """Intenção gravada antes do corpo; queda abrupta deixa o patch PROPOSTO no ledger."""
    patch_id = registrar_patch(data_dir, commit_base=commit_base, pedido_sha256=pedido_sha256,
                               diff_sha256=diff_sha256, arquivos=arquivos)
    try:
        yield patch_id
    except BaseException as exc:
        transicionar_patch(data_dir, patch_id, "REJEITADO", somente_de="PROPOSTO",
                           motivo=f"erro: {type(exc).__name__}")
        raise
    if transicionar_patch(data_dir, patch_id, "REJEITADO", somente_de="PROPOSTO",
                          motivo="tentativa encerrada sem desfecho") is not None:
        raise RuntimeError("Tentativa de patch encerrada sem desfecho.")


_ORIGENS_CLASSE = ("lente", "humano")


def _create_class_table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_finding_classes (
        finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
        scheme TEXT NOT NULL CHECK (scheme IN ('cwe','capec','vrt')),
        class_id TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('lente','humano')),
        criado_em TEXT NOT NULL,
        PRIMARY KEY (finding_id, scheme, class_id)
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS anaconda_finding_classes_by_class
        ON anaconda_finding_classes(scheme, class_id)""")


def _finding_known(conn, finding_id: str) -> bool:
    return _has_table(conn, "anaconda_findings") and conn.execute(
        "SELECT 1 FROM anaconda_findings WHERE finding_id = ?", (finding_id,)).fetchone() is not None


def classificar_achado(data_dir: Path, finding_id: str, scheme: str, class_id: str, origin: str) -> dict:
    """Label a saved finding with a catalog class; repeating an existing label keeps the first record."""
    from .classes import normalizar
    if origin not in _ORIGENS_CLASSE:
        raise ValueError("A origem da classe deve ser lente ou humano.")
    scheme, class_id = normalizar(class_id, scheme)
    if not isinstance(finding_id, str) or not finding_id.startswith("finding_"):
        raise ValueError(f"Achado desconhecido: {str(finding_id)[:80]}")
    store = _store(data_dir)
    if _missing(store):
        raise ValueError(f"Achado desconhecido: {finding_id[:80]}")
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        if not _finding_known(conn, finding_id):
            raise ValueError(f"Achado desconhecido: {finding_id[:80]}")
        _create_class_table(conn)
        conn.execute("INSERT OR IGNORE INTO anaconda_finding_classes VALUES (?, ?, ?, ?, ?)",
                     (finding_id, scheme, class_id, origin, _agora()))
        row = conn.execute("""SELECT finding_id, scheme, class_id, origin, criado_em FROM anaconda_finding_classes
            WHERE finding_id = ? AND scheme = ? AND class_id = ?""", (finding_id, scheme, class_id)).fetchone()
    return dict(zip(("finding_id", "scheme", "class_id", "origin", "criado_em"), row))


def _ler_classes(data_dir: Path, sql: str, parametros: tuple) -> list[tuple]:
    store = _store(data_dir)
    if _missing(store):
        return []
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_finding_classes"):
                return []
            return [tuple(row) for row in conn.execute(sql, parametros)]
        finally:
            conn.rollback()


def classes_do_achado(data_dir: Path, finding_id: str) -> list[dict]:
    """Classes of one finding ordered by scheme and id, without initializing an empty profile."""
    linhas = _ler_classes(data_dir, """SELECT finding_id, scheme, class_id, origin, criado_em
        FROM anaconda_finding_classes WHERE finding_id = ? ORDER BY scheme, class_id""", (finding_id,))
    return [dict(zip(("finding_id", "scheme", "class_id", "origin", "criado_em"), row)) for row in linhas]


def classes_por_achado(data_dir: Path, finding_ids) -> dict[str, list[dict]]:
    """Map each labeled finding among finding_ids to its classes; unlabeled findings are absent."""
    resultado = {}
    for finding_id in dict.fromkeys(finding_ids):
        classes = classes_do_achado(data_dir, finding_id)
        if classes:
            resultado[finding_id] = classes
    return resultado


def achados_da_classe(data_dir: Path, scheme: str, class_id: str) -> list[str]:
    """Finding ids labeled with one catalog class."""
    from .classes import normalizar
    scheme, class_id = normalizar(class_id, scheme)
    return [row[0] for row in _ler_classes(data_dir, """SELECT finding_id FROM anaconda_finding_classes
        WHERE scheme = ? AND class_id = ? ORDER BY finding_id""", (scheme, class_id))]


def _ler_patches(data_dir: Path, sql: str, parametros: tuple) -> list[dict] | None:
    store = _store(data_dir)
    if _missing(store):
        return None
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_patches"):
                return None
            return [_registro_patch(row) for row in conn.execute(sql, parametros)]
        finally:
            conn.rollback()


def patch_record(data_dir: Path, patch_id: str) -> dict:
    """Consulta um patch pelo ID, verificando o selo."""
    registros = _ler_patches(data_dir, "SELECT * FROM anaconda_patches WHERE id=?", (patch_id,))
    if not registros:
        raise ValueError(f"Patch desconhecido: {patch_id}")
    return registros[0]


def patches(data_dir: Path, limite: int = 100) -> list[dict]:
    """Lista patches do mais recente ao mais antigo sem inicializar perfil vazio."""
    if type(limite) is not int or limite < 1:
        raise ValueError("limite deve ser inteiro positivo.")
    return _ler_patches(data_dir, "SELECT * FROM anaconda_patches ORDER BY rowid DESC LIMIT ?", (limite,)) or []
