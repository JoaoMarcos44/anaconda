"""Typed local evidence links for the existing audit, finding and decision identities."""
import json
import re
from pathlib import Path

from .integrity import merkle, verify_seal
from .ledger import _json, _store, load
from .local_tools import _read_json
from .privacy import privacy_flags
from .provenance import evidence_reference
from .workflow import _has_table, _status


def _checked(item, findings):
    required = {"id", "finding_id", "kind", "relation", "source", "text"}
    if not isinstance(item, dict) or not required <= item.keys() <= required | {"alternative", "tested_commit"}:
        raise ValueError("Campos inválidos no vínculo de evidência.")
    if any(not isinstance(v, str) or not v.strip() or len(v) > 2000 for v in item.values()):
        raise ValueError("Os campos do vínculo precisam de texto não vazio de até 2000 caracteres.")
    if item["finding_id"] not in findings:
        raise ValueError("O achado não pertence a esta auditoria.")
    if item["kind"] == "post_fix_test":
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", item.get("tested_commit", "")):
            raise ValueError("Uma observação pós-correção exige o commit completo em tested_commit.")
    elif "tested_commit" in item:
        raise ValueError("O campo tested_commit exige uma observação pós-correção.")
    if item["kind"] == "alternative":
        if item["relation"] != "alternative_to" or "alternative" in item:
            raise ValueError("Uma explicação alternativa deve apontar ao achado.")
    elif (item["kind"] not in {"test_observation", "negative_control", "reviewer_note", "independent_review", "post_fix_test"}
          or item["relation"] not in {"supports", "contradicts", "inconclusive"}):
        raise ValueError("Tipo ou relação de evidência desconhecido.")
    if privacy_flags(item):
        raise ValueError("Vínculo bloqueado pela verificação de privacidade.")
    return item


def claim_graph(profile, audit_id, evidence_file=None, *, repository=None, expected_root=None):
    if expected_root is not None and evidence_file is not None:
        raise ValueError("Confira a raiz externa em uma consulta separada da inclusão de evidência.")
    report = load(profile, audit_id)
    if repository is not None and repository.resolve() != Path(report["repository"]):
        raise ValueError("A auditoria pertence a outro repositório.")
    findings = {f["finding_id"]: f for f in report["findings"]}
    pending = []
    if evidence_file is not None:
        data = _read_json(evidence_file)
        if (not isinstance(data, dict) or data.get("audit_id") != audit_id or data.get("commit") != report["commit"]
                or not isinstance(data.get("records"), list)):
            raise ValueError("O lote de evidências exige o mesmo audit_id e commit e uma lista records.")
        pending = [_checked(item, findings) for item in data["records"]]
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        if pending:
            conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_claim_records (
                audit_id TEXT NOT NULL REFERENCES anaconda_audits(audit_id), record_key TEXT NOT NULL,
                record_json TEXT NOT NULL, PRIMARY KEY(audit_id, record_key))""")
        records = {}
        if _has_table(conn, "anaconda_claim_records"):
            for key, raw in conn.execute("SELECT record_key, record_json FROM anaconda_claim_records WHERE audit_id=?",
                                        (audit_id,)):
                records[key] = json.loads(raw)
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
            conn.execute("INSERT INTO anaconda_claim_records VALUES (?,?,?) ON CONFLICT DO NOTHING",
                         (audit_id, item["id"], _json(item)))
        decisions = {fid: _status(conn, fid) for fid in findings}
    nodes, edges = [], []
    spectrum = (report.get("test_spectrum") or {}).get("ranking", ())
    locations = {(r["path"], r["line"]): r for r in spectrum}
    for fid, finding in findings.items():
        source = "source:" + fid
        nodes.extend([{"id": fid, "kind": "hypothesis", "text": finding["observation"], "state": decisions[fid]["state"]},
                      {"id": source, "kind": "source_quote", "commit": report["commit"], "path": finding["path"],
                       "line": finding["line"], "quote": finding["quote"]}])
        edges.append({"from": fid, "to": source, "relation": "cites"})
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
