"""Benign price examples exercise dossier provenance, integrity, and associations."""

from copy import deepcopy
import json
import re
from unittest.mock import patch

import pytest

from anaconda_harness.claims import claim_graph
from anaconda_harness.cli import verify
from anaconda_harness.inspection import audit_markdown
from anaconda_harness.ledger import _store, load, save
from anaconda_harness.reporting import _literal


FILES = {
    "src/preco.py": "def preco(pedido):\n    return pedido['preco'] * 2\n",
    "src/taxas.py": "def taxa(valor):\n    return valor * 0.1\n",
}


@pytest.fixture
def audit(tmp_path):
    answer = {"summary": "Revisão de cálculo de preço.", "limitations": ["Sem execução."], "findings": [
        {"path": "src/preco.py", "line": 2, "quote": "return pedido['preco'] * 2",
         "observation": "Conferir o fator aplicado.", "recommendation": "Verificar o contrato.",
         "references": [{"role": "definition", "path": "src/preco.py", "line": 1,
                         "quote": "def preco(pedido):"}]},
        {"path": "src/taxas.py", "line": 2, "quote": "return valor * 0.1",
         "observation": "Conferir a taxa.", "recommendation": "Verificar a taxa."},
    ]}
    verify(answer, FILES)
    report = {**answer, "repository": str(tmp_path / "repo"), "commit": "a" * 40, "scope": "src",
              "model": "fixture-model", "provider": "fixture-provider", "method": "static_inspection",
              "evidence_check": "literal_source_line", "coverage": {"submitted": sorted(FILES)},
              "test_results_sha256": "b" * 64,
              "test_spectrum": {"ranking": [
                  {"path": "src/preco.py", "line": 2, "ef": 2, "nf": 0, "ep": 1, "score": 0.8},
                  {"path": "src/preco.py", "line": 1, "ef": 1, "nf": 0, "ep": 1, "score": 0.5},
              ]}}
    profile = tmp_path / "ledger"
    return profile, save(profile, report)


def import_batch(tmp_path, profile, report, records):
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps({"audit_id": report["audit_id"], "commit": report["commit"],
                                "records": records}), encoding="utf-8")
    return claim_graph(profile, report["audit_id"], path)


def find_record(document, record_id):
    heading = "### Registro " + _literal("record:" + record_id)
    return document.split(heading, 1)[1].split("\n### Registro ", 1)[0]


@pytest.mark.parametrize("additional_references", [True, False])
def test_original_quote_with_apostrophes_survives_markdown(tmp_path, audit, additional_references):
    profile, report = audit
    if not additional_references:
        legacy = deepcopy(report)
        legacy.pop("audit_id")
        legacy.pop("evidence_seal")
        del legacy["findings"][0]["references"]
        report = save(profile, legacy)
    text = audit_markdown(profile, report)
    assert r"return pedido\['preco'\] \* 2" in text
    assert r"&\#x27;" not in text


def test_quotes_with_tabs_have_an_exact_recoverable_json_representation():
    from anaconda_harness.reporting import markdown

    primary = "return pedido['preco']\t* 2"
    additional = "def\tpreco(pedido):"
    answer = {"summary": "Preço.", "limitations": [], "findings": [{
        "path": "src/preco.py", "line": 2, "quote": primary, "observation": "Verificar preço.",
        "recommendation": "Conferir contrato.",
        "references": [{"role": "definition", "path": "src/preco.py", "line": 1, "quote": additional}],
    }]}
    verify(answer, {"src/preco.py": "def\tpreco(pedido):\n    return pedido['preco']\t* 2\n"})
    document = markdown(answer)
    lines = [line for line in document.splitlines() if "Citação literal (JSON): " in line]
    assert len(lines) == 2
    for line, expected in zip(lines, (primary, additional)):
        value = line.split("Citação literal (JSON): ", 1)[1]
        unescaped = re.sub(r"\\([\\`*_{}\[\]()#+.!|~=>:\-])", r"\1", value)
        assert json.loads(unescaped) == expected


def test_imported_coverage_mentions_additional_citations_without_changing_historical_graph(audit):
    from anaconda_harness.integrity import merkle

    profile, report = audit
    graph = claim_graph(profile, report["audit_id"])
    fid = report["findings"][0]["finding_id"]
    source_nodes = {node["id"]: node for node in graph["nodes"] if node["kind"] == "source_quote"}
    coverage_nodes = {node["id"]: node for node in graph["nodes"] if node["kind"] == "imported_test_coverage"}
    covered = [(coverage_nodes[edge["from"]], source_nodes[edge["to"]])
               for edge in graph["edges"] if edge["relation"] == "covers"]
    assert {(item["line"], source["line"]) for item, source in covered} == {(2, 2)}
    first, second = report["findings"]
    first_id, second_id = first["finding_id"], second["finding_id"]
    first_source, ref_source, second_source = "source:" + first_id, "source:" + first_id + ":0", "source:" + second_id
    nodes = [
        {"id": first_id, "kind": "hypothesis", "text": first["observation"], "state": "HYPOTHESIS"},
        {"id": first_source, "kind": "source_quote", "commit": report["commit"], "path": first["path"],
         "line": first["line"], "quote": first["quote"]},
        {"id": ref_source, "kind": "source_quote", "commit": report["commit"], **first["references"][0]},
        {"id": "coverage:" + first_id, "kind": "imported_test_coverage", "commit": report["commit"],
         "source_sha256": report["test_results_sha256"], **report["test_spectrum"]["ranking"][0]},
        {"id": second_id, "kind": "hypothesis", "text": second["observation"], "state": "HYPOTHESIS"},
        {"id": second_source, "kind": "source_quote", "commit": report["commit"], "path": second["path"],
         "line": second["line"], "quote": second["quote"]},
    ]
    edges = [{"from": first_id, "to": first_source, "relation": "cites"},
             {"from": first_id, "to": ref_source, "relation": "cites"},
             {"from": "coverage:" + first_id, "to": first_source, "relation": "covers"},
             {"from": second_id, "to": second_source, "relation": "cites"}]
    legacy_root = merkle([{"kind": "claims-v1", "audit_id": report["audit_id"], "commit": report["commit"]},
                          *nodes, *edges])["root"]
    assert graph["graph_seal"]["root"] == legacy_root
    assert claim_graph(profile, report["audit_id"], expected_root=legacy_root) == graph
    rendered = audit_markdown(profile, report)
    assert "0\\.5" in rendered and "0\\.8" in rendered
    assert _literal(ref_source) in rendered and _literal(first_id) in rendered
    assert "relação calculada pelo caminho e pela linha" in rendered.lower()


def test_additional_coverage_cannot_replace_source_or_audit_provenance(audit):
    profile, report = audit
    raw = deepcopy(report)
    raw.pop("audit_id")
    raw.pop("evidence_seal")
    first, second = [finding["finding_id"] for finding in report["findings"]]
    raw["test_spectrum"]["ranking"][1].update({
        "finding_id": second, "source_id": "source:unrelated", "commit": "e" * 40, "source_sha256": "f" * 64,
    })
    saved = save(profile, raw)
    section = audit_markdown(profile, saved).split("### Cobertura de referências adicionais", 1)[1]
    assert "- Achado associado: " + _literal(first) in section
    assert "- Referência citada: " + _literal("source:" + first + ":0") in section
    assert "- Commit declarado: " + "a" * 40 in section
    assert "- SHA\\-256 da cobertura importada: " + "b" * 64 in section
    assert "source:unrelated" not in section and "e" * 40 not in section and "f" * 64 not in section


@pytest.mark.parametrize("legacy", [False, True])
def test_dossier_rejects_a_report_change_between_the_two_reads(audit, legacy):
    from anaconda_harness.integrity import seal

    profile, report = audit
    if legacy:
        store = _store(profile)
        with store.connect() as conn, store.transaction(conn):
            row = conn.execute("SELECT report_json FROM anaconda_audits WHERE audit_id=?", (report["audit_id"],)).fetchone()
            metadata = json.loads(row[0])
            metadata.pop("evidence_seal")
            conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?",
                         (json.dumps(metadata), report["audit_id"]))
            conn.execute("DELETE FROM anaconda_audit_seals WHERE audit_id=?", (report["audit_id"],))
        report = load(profile, report["audit_id"])
    changed = deepcopy(report)
    changed["summary"] = "Outro resumo de preço."
    if not legacy:
        changed["evidence_seal"] = seal(changed)
    with patch("anaconda_harness.claims.load", return_value=changed), pytest.raises(ValueError, match="diverge"):
        audit_markdown(profile, report)


def test_control_and_before_after_receipt_are_linked_to_correct_finding(tmp_path, audit):
    profile, report = audit
    first, second = [finding["finding_id"] for finding in report["findings"]]
    records = [
        {"id": "alternativa", "finding_id": first, "kind": "alternative", "relation": "alternative_to",
         "source": "contrato", "text": "O preço pode já incluir a taxa."},
        {"id": "controle", "finding_id": first, "kind": "negative_control", "relation": "contradicts",
         "alternative": "alternativa", "source": "revisor", "text": "Controle de preço declarado."},
        {"id": "depois", "finding_id": first, "kind": "post_fix_test", "relation": "supports",
         "source": "revisor", "text": "Comparação declarada.", "tested_commit": "c" * 40,
         "receipt": {"status": "executed", "procedure": "Calcular preço do pedido sintético.",
                     "examined_commit": "c" * 40, "expected": "10", "observed": "10",
                     "comparison": {"case_sha256": "d" * 64,
                                    "before": {"status": "executed", "commit": "a" * 40, "observed": "20"},
                                    "after": {"status": "executed", "commit": "c" * 40, "observed": "10"}}}},
        {"id": "outra", "finding_id": second, "kind": "reviewer_note", "relation": "inconclusive",
         "source": "revisor", "text": "Observação da taxa."},
    ]
    import_batch(tmp_path, profile, report, records)
    document = audit_markdown(profile, report)
    for record_id in ("alternativa", "controle", "depois"):
        section = find_record(document, record_id)
        assert "- Achado associado: " + _literal(first) in section
        assert _literal(second) not in section
    assert "- Achado associado: " + _literal(second) in find_record(document, "outra")
    comparison = find_record(document, "depois")
    assert "Antes" in comparison and "Depois" in comparison and "a" * 40 in comparison
    assert "c" * 40 in comparison and "d" * 64 in comparison


@pytest.mark.parametrize("legacy_defect", ["invalid_reference", "invalid_coverage"])
def test_legacy_graph_failure_rolls_back_new_evidence_batch(tmp_path, audit, legacy_defect):
    profile, report = audit
    fid = report["findings"][0]["finding_id"]
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        row = conn.execute("SELECT report_json FROM anaconda_audits WHERE audit_id=?", (report["audit_id"],)).fetchone()
        metadata = json.loads(row[0])
        metadata.pop("evidence_seal")
        if legacy_defect == "invalid_coverage":
            metadata["test_spectrum"]["ranking"][0]["score"] = float("nan")
        conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?",
                     (json.dumps(metadata), report["audit_id"]))
        conn.execute("DELETE FROM anaconda_audit_seals WHERE audit_id=?", (report["audit_id"],))
        if legacy_defect == "invalid_reference":
            finding = deepcopy(report["findings"][0])
            finding["references"][0]["role"] = "invalid"
            conn.execute("UPDATE anaconda_audit_findings SET finding_json=? WHERE audit_id=? AND finding_id=?",
                         (json.dumps(finding), report["audit_id"], fid))
    legacy = load(profile, report["audit_id"])
    item = {"id": "nao-gravar", "finding_id": fid, "kind": "reviewer_note", "relation": "inconclusive",
            "source": "revisor", "text": "Nota sintética."}
    with pytest.raises(ValueError):
        import_batch(tmp_path, profile, legacy, [item])
    with store.connect() as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='anaconda_claim_records'").fetchone()
        count = conn.execute("SELECT COUNT(*) FROM anaconda_claim_records WHERE audit_id=?", (report["audit_id"],)).fetchone()[0] if exists else 0
    assert count == 0
