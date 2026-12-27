"""Typed local evidence links for the existing audit, finding and decision identities."""
import ntpath
import re
from pathlib import Path

from . import encrypted_fields, ledger_schema
from .bounded_io import private_file_errors
from .integrity import merkle, verify_seal
from .ledger import _json, _store, load
from .local_tools import _read_json
from .ledger_privacy import check_payload
from .ledger_store import _object
from .prompt_privacy import SensitivePrompt, sensitive
from .provenance import evidence_reference
from .workflow import _has_table, _status


_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_STATUSES = {"executed", "inconclusive", "not_run"}
_ROLES = {"source", "sink", "guard", "call", "definition", "context"}


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 2000


def _receipt_fields(value, *, side=False):
    required = {"status"}
    allowed = {"status", "reason", "observed", "commit"} if side else {
        "status", "reason", "procedure", "preconditions", "examined_commit", "expected", "observed",
    }
    if not side:
        allowed |= {"artifacts", "negative_control", "comparison"}
    if not isinstance(value, dict) or not required <= value.keys() <= allowed:
        raise ValueError("Campos inválidos no recibo importado.")
    status = value["status"]
    if not isinstance(status, str) or status not in _STATUSES:
        raise ValueError("Estado inválido no recibo importado.")
    for key in (allowed - {"status", "preconditions", "artifacts", "negative_control", "comparison"}):
        if key in value and not _text(value[key]):
            raise ValueError("Texto inválido no recibo importado.")
    revision = "commit" if side else "examined_commit"
    if revision in value and not _COMMIT.fullmatch(value[revision]):
        raise ValueError("O commit declarado precisa ser um SHA Git completo.")
    if status == "executed":
        needed = {"commit", "observed"} if side else {"procedure", "examined_commit", "expected", "observed"}
        if not needed <= value.keys():
            raise ValueError("Execução declarada exige procedimento, revisão e resultados registrados.")
    elif not _text(value.get("reason")):
        raise ValueError("Recibo não executado ou inconclusivo exige motivo.")
    if status == "not_run" and "observed" in value:
        raise ValueError("Um recibo não executado não pode declarar resultado observado.")
    if "preconditions" in value:
        conditions = value["preconditions"]
        if not isinstance(conditions, list) or len(conditions) > 100 or any(not _text(v) for v in conditions):
            raise ValueError("Pré-condições inválidas no recibo importado.")


def _checked_receipt(value):
    _receipt_fields(value)
    artifacts = value.get("artifacts", [])
    if not isinstance(artifacts, list) or len(artifacts) > 100:
        raise ValueError("Artefatos inválidos no recibo importado.")
    for artifact in artifacts:
        if (not isinstance(artifact, dict) or set(artifact) != {"reference", "sha256"}
                or not _text(artifact["reference"]) or not isinstance(artifact["sha256"], str)
                or not _SHA256.fullmatch(artifact["sha256"])):
            raise ValueError("Artefato declarado exige referência e SHA-256.")
    if "negative_control" in value:
        control = value["negative_control"]
        _receipt_fields(control)
        if any(key in control for key in ("artifacts", "negative_control", "comparison")):
            raise ValueError("Controle negativo não aceita recibos aninhados.")
    if "comparison" in value:
        comparison = value["comparison"]
        if (not isinstance(comparison, dict) or set(comparison) != {"case_sha256", "before", "after"}
                or not isinstance(comparison["case_sha256"], str)
                or not _SHA256.fullmatch(comparison["case_sha256"])):
            raise ValueError("Comparação exige SHA-256 do caso e os dois lados.")
        _receipt_fields(comparison["before"], side=True)
        _receipt_fields(comparison["after"], side=True)


def _checked(item, findings):
    required = {"id", "finding_id", "kind", "relation", "source", "text"}
    if not isinstance(item, dict) or not required <= item.keys() <= required | {"alternative", "tested_commit", "receipt"}:
        raise ValueError("Campos inválidos no vínculo de evidência.")
    if any(not _text(v) for key, v in item.items() if key != "receipt"):
        raise ValueError("Os campos do vínculo precisam de texto não vazio de até 2000 caracteres.")
    if "receipt" in item:
        _checked_receipt(item["receipt"])
    if item["finding_id"] not in findings:
        raise ValueError("O achado não pertence a esta auditoria.")
    if item["kind"] == "post_fix_test":
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", item.get("tested_commit", "")):
            raise ValueError("Uma observação pós-correção exige o commit completo em tested_commit.")
    elif "tested_commit" in item:
        raise ValueError("O campo tested_commit exige uma observação pós-correção.")
    if (item.get("tested_commit") and item.get("receipt", {}).get("examined_commit")
            and item["tested_commit"] != item["receipt"]["examined_commit"]):
        raise ValueError("O commit pós-correção diverge do recibo importado.")
    if item["kind"] == "alternative":
        if item["relation"] != "alternative_to" or "alternative" in item:
            raise ValueError("Uma explicação alternativa deve apontar ao achado.")
    elif (item["kind"] not in {"test_observation", "negative_control", "reviewer_note", "independent_review", "post_fix_test"}
          or item["relation"] not in {"supports", "contradicts", "inconclusive"}):
        raise ValueError("Tipo ou relação de evidência desconhecido.")
    try:
        check_payload(item)
    except SensitivePrompt:
        raise ValueError("Vínculo bloqueado pela verificação de privacidade.") from None
    return item


@private_file_errors()
def claim_graph(profile, audit_id, evidence_file=None, *, repository=None, expected_root=None, _expected_report=None):
    if expected_root is not None and evidence_file is not None:
        raise ValueError("Confira a raiz externa em uma consulta separada da inclusão de evidência.")
    report = load(profile, audit_id)
    if _expected_report is not None and report != _expected_report:
        raise ValueError("A auditoria do grafo diverge do relatório selecionado.")
    if repository is not None and repository.resolve() != Path(report["repository"]):
        raise ValueError("A auditoria pertence a outro repositório.")
    findings = {f["finding_id"]: f for f in report["findings"]}
    pending = []
    if evidence_file is not None:
        try:
            data = _read_json(evidence_file)
        except ValueError as error:
            # The strict JSON reader may quote an operator-supplied duplicate key.
            if sensitive(str(error)):
                raise ValueError("Dados do dossiê precisam ser JSON válido.") from None
            raise
        if (not isinstance(data, dict) or data.get("audit_id") != audit_id or data.get("commit") != report["commit"]
                or not isinstance(data.get("records"), list)):
            raise ValueError("O lote de evidências exige o mesmo audit_id e commit e uma lista records.")
        pending = [_checked(item, findings) for item in data["records"]]
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        if pending:
            ledger_schema.migrate(conn, "claims")
        records = {}
        if _has_table(conn, "anaconda_claim_records"):
            rows = conn.execute("SELECT record_key, record_json FROM anaconda_claim_records WHERE audit_id=?", (audit_id,))
            for key, value in rows:
                raw = encrypted_fields.unseal(conn, "anaconda_claim_records.record_json", (audit_id, key), value)
                item = _object(raw, "Campos inválidos no vínculo de evidência.")
                if item.get("id") != key:
                    raise ValueError("Campos inválidos no vínculo de evidência.")
                records[key] = _checked(item, findings)
        for item in pending:
            key = item["id"]
            if key in records and records[key] != item:
                raise ValueError("ID de evidência já possui outro conteúdo.")
            records[key] = item
        for item in pending:
            if "alternative" in item:
                target = records.get(item["alternative"], {})
                if target.get("kind") != "alternative" or target.get("finding_id") != item["finding_id"]:
                    raise ValueError("Explicação alternativa inexistente para este achado.")
        decisions = {fid: _status(conn, fid) for fid in findings}
        graph = _build_graph(report, audit_id, findings, records, decisions, expected_root)
        for item in pending:
            key = item["id"]
            payload = encrypted_fields.seal(conn, "anaconda_claim_records.record_json", (audit_id, key), _json(item))
            conn.execute("INSERT INTO anaconda_claim_records VALUES (?,?,?) ON CONFLICT DO NOTHING",
                         (audit_id, key, payload))
        return graph


def _build_graph(report, audit_id, findings, records, decisions, expected_root):
    nodes, edges = [], []
    spectrum = (report.get("test_spectrum") or {}).get("ranking", ())
    locations = {(r["path"], r["line"]): r for r in spectrum}
    for fid, finding in findings.items():
        source = "source:" + fid
        nodes.extend([{"id": fid, "kind": "hypothesis", "text": finding["observation"], "state": decisions[fid]["state"]},
                      {"id": source, "kind": "source_quote", "commit": report["commit"], "path": finding["path"],
                       "line": finding["line"], "quote": finding["quote"]}])
        edges.append({"from": fid, "to": source, "relation": "cites"})
        references = finding.get("references", [])
        if not isinstance(references, list) or len(references) > 8:
            raise ValueError("Referências complementares inválidas.")
        for index, reference in enumerate(references):
            if (not isinstance(reference, dict) or set(reference) != {"role", "path", "line", "quote"}
                    or not isinstance(reference["role"], str) or reference["role"] not in _ROLES
                    or not isinstance(reference["path"], str) or not reference["path"].strip()
                    or len(reference["path"]) > 2048
                    or "\\" in reference["path"] or "\x00" in reference["path"]
                    or reference["path"].startswith("/") or ntpath.splitdrive(reference["path"])[0]
                    or any(part in {"", ".", ".."} for part in reference["path"].split("/"))
                    or type(reference["line"]) is not int or reference["line"] < 1
                    or not _text(reference["quote"]) or len(reference["quote"].splitlines()) != 1
                    or "\r" in reference["quote"] or "\n" in reference["quote"] or "\x00" in reference["quote"]):
                raise ValueError("Referência complementar inválida.")
            key = f"source:{fid}:{index}"
            nodes.append({"id": key, "kind": "source_quote", "commit": report["commit"], **reference})
            edges.append({"from": fid, "to": key, "relation": "cites"})
        observation = locations.get((finding["path"], finding["line"]))
        if observation is not None:
            key = "coverage:" + fid
            nodes.append({"id": key, "kind": "imported_test_coverage", "commit": report["commit"],
                          "source_sha256": report["test_results_sha256"], **observation})
            edges.append({"from": key, "to": source, "relation": "covers"})
        for i, event in enumerate(decisions[fid]["history"]):
            key = f"decision:{fid}:{i}"
            nodes.append({"id": key, "kind": "human_decision", **event})
            edges.append({"from": key, "to": fid, "relation": "assesses"})
    for key, item in sorted(records.items()):
        node = "record:" + key
        nodes.append({"id": node, "kind": item["kind"], "source": item["source"], "text": item["text"]})
        if "tested_commit" in item:
            nodes[-1]["tested_commit"] = item["tested_commit"]
        if "receipt" in item:
            nodes[-1]["receipt"] = item["receipt"]
        target = "record:" + item["alternative"] if "alternative" in item else item["finding_id"]
        edges.append({"from": node, "to": target, "relation": item["relation"]})
    provenance = evidence_reference(report)
    if provenance is not None:
        for node in nodes:
            node["audit_id"] = audit_id
        nodes.append({"id": "execution:" + audit_id, "kind": "review_execution", **provenance})
        for node in nodes:
            if node["kind"] == "source_quote":
                edges.append({"from": node["id"], "to": "execution:" + audit_id, "relation": "observed_in"})
    graph_seal = merkle([{"kind": "claims-v1", "audit_id": audit_id, "commit": report["commit"]}, *nodes, *edges])
    if expected_root is not None and expected_root != graph_seal["root"]:
        raise ValueError("O grafo de evidências difere da raiz externa.")
    return {"graph_seal": graph_seal, "audit_id": audit_id, "commit": report["commit"], "report_integrity": verify_seal(report),
            "nodes": nodes, "edges": edges}
