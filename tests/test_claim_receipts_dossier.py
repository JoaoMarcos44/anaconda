"""Synthetic receipts, evidence graph, and shareable offline dossiers."""

import builtins
from copy import deepcopy
import json
import os
from unittest.mock import patch

import pytest

from anaconda_harness.claims import claim_graph
from anaconda_harness.inspection import inspect_report
from anaconda_harness.ledger import save
from anaconda_harness.workflow import transition


@pytest.fixture
def audit(tmp_path):
    report = {
        "repository": str(tmp_path / "repo"), "commit": "a" * 40, "scope": "src",
        "model": "synthetic-model", "provider": "synthetic-provider",
        "started_at": "2026-01-01T00:00:00Z", "finished_at": "2026-01-01T00:01:00Z",
        "evidence_check": "literal_source_line", "summary": "Auditoria sintética",
        "coverage": {"submitted": ["src/example.py"], "skipped": {}},
        "limitations": ["Somente revisão estática."],
        "findings": [{"path": "src/example.py", "line": 2, "quote": "return value",
                      "observation": "A hipótese sintética.", "recommendation": "Revisar contrato.",
                      "cause": "Causa declarada.", "impact": "Impacto declarado."}],
    }
    profile = tmp_path / "ledger"
    return profile, save(profile, report)


def batch(tmp_path, report, records):
    path = tmp_path / "records.json"
    path.write_text(json.dumps({"audit_id": report["audit_id"], "commit": report["commit"],
                                "records": records}), encoding="utf-8")
    return path


def record(report):
    return {"id": "experiment", "finding_id": report["findings"][0]["finding_id"],
            "kind": "test_observation", "relation": "supports", "source": "revisor-sintetico",
            "text": "Resultado declarado pelo revisor.", "receipt": {
                "status": "executed", "procedure": "Executar teste sintético.",
                "preconditions": ["Ambiente de teste autorizado."], "examined_commit": "a" * 40,
                "expected": "Saída 1.", "observed": "Saída 1.",
                "artifacts": [{"reference": "https://example.invalid/resultado", "sha256": "b" * 64}],
                "negative_control": {"status": "executed", "procedure": "Executar controle sintético.",
                                     "examined_commit": "a" * 40, "expected": "Saída 0.", "observed": "Saída 0."},
                "comparison": {"case_sha256": "c" * 64,
                               "before": {"status": "executed", "commit": "a" * 40, "observed": "Saída 1."},
                               "after": {"status": "executed", "commit": "d" * 40, "observed": "Saída 0."}},
            }}


def test_receipt_is_persisted_sealed_and_remains_imported(tmp_path, audit):
    profile, report = audit
    item = record(report)
    path = batch(tmp_path, report, [item])
    with patch("socket.socket", side_effect=AssertionError("network forbidden")), \
         patch("subprocess.Popen", side_effect=AssertionError("process forbidden")):
        graph = claim_graph(profile, report["audit_id"], path)
        assert claim_graph(profile, report["audit_id"], path) == graph
        assert claim_graph(profile, report["audit_id"], expected_root=graph["graph_seal"]["root"]) == graph
    imported = next(node for node in graph["nodes"] if node["id"] == "record:experiment")
    assert imported["receipt"] == item["receipt"]
    assert graph["report_integrity"]["status"] == "verified"
    assert inspect_report(profile, report["repository"], report["audit_id"], "critico")["findings"][0]["records"][0]["receipt"] == item["receipt"]


def test_external_graph_root_detects_changed_receipt_content(tmp_path, audit):
    from anaconda_harness.ledger import _json, _store

    profile, report = audit
    item = record(report)
    graph = claim_graph(profile, report["audit_id"], batch(tmp_path, report, [item]))
    item["receipt"]["artifacts"][0]["sha256"] = "f" * 64
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_claim_records SET record_json=? WHERE audit_id=? AND record_key=?",
                     (_json(item), report["audit_id"], item["id"]))
    changed = claim_graph(profile, report["audit_id"])
    assert changed["graph_seal"]["root"] != graph["graph_seal"]["root"]
    assert changed["report_integrity"]["status"] == "verified"
    with pytest.raises(ValueError, match="raiz externa"):
        claim_graph(profile, report["audit_id"], expected_root=graph["graph_seal"]["root"])


@pytest.mark.parametrize("mutation", [
    "status", "missing_procedure", "missing_commit", "missing_expected", "missing_observed", "bad_commit",
    "bad_artifact_hash", "missing_artifact_reference", "bad_preconditions", "control_incomplete",
    "inconclusive_without_reason", "not_run_without_reason", "comparison_case_hash", "comparison_incomplete",
    "unknown_receipt_field", "unknown_artifact_field", "control_bad_commit", "not_run_with_observed",
    "post_fix_commit_conflict",
])
def test_invalid_receipts_fail_atomically_without_exposing_values(tmp_path, audit, mutation):
    profile, report = audit
    good = record(report)
    receipt = good["receipt"]
    if mutation == "status":
        receipt["status"] = "verified"
    elif mutation.startswith("missing_"):
        if mutation == "missing_artifact_reference":
            del receipt["artifacts"][0]["reference"]
        else:
            del receipt[{"missing_procedure": "procedure", "missing_commit": "examined_commit",
                         "missing_expected": "expected", "missing_observed": "observed"}[mutation]]
    elif mutation == "bad_commit":
        receipt["examined_commit"] = "a" * 39
    elif mutation == "bad_artifact_hash":
        receipt["artifacts"][0]["sha256"] = "bad"
    elif mutation == "bad_preconditions":
        receipt["preconditions"] = "not a list"
    elif mutation == "control_incomplete":
        del receipt["negative_control"]["observed"]
    elif mutation in {"inconclusive_without_reason", "not_run_without_reason"}:
        receipt["status"] = mutation.split("_without")[0]
    elif mutation == "comparison_case_hash":
        receipt["comparison"]["case_sha256"] = "bad"
    elif mutation == "comparison_incomplete":
        del receipt["comparison"]["after"]["commit"]
    elif mutation == "unknown_receipt_field":
        receipt["unknown"] = "must fail"
    elif mutation == "control_bad_commit":
        receipt["negative_control"]["examined_commit"] = "not-a-commit"
    elif mutation == "not_run_with_observed":
        receipt["status"] = "not_run"
        receipt["reason"] = "Não executado."
    elif mutation == "post_fix_commit_conflict":
        good["kind"] = "post_fix_test"
        good["tested_commit"] = "b" * 40
    else:
        receipt["artifacts"][0]["unknown"] = "must fail"
    original = claim_graph(profile, report["audit_id"])
    with pytest.raises(ValueError):
        claim_graph(profile, report["audit_id"], batch(tmp_path, report, [good]))
    assert claim_graph(profile, report["audit_id"]) == original


@pytest.mark.parametrize("status", ["not_run", "inconclusive"])
def test_unexecuted_receipt_requires_and_preserves_reason(tmp_path, audit, status):
    profile, report = audit
    item = record(report)
    item["receipt"] = {"status": status, "reason": "Não foi possível concluir."}
    graph = claim_graph(profile, report["audit_id"], batch(tmp_path, report, [item]))
    node = next(node for node in graph["nodes"] if node["id"] == "record:experiment")
    assert node["receipt"] == item["receipt"]


def test_legacy_records_remain_unchanged_and_no_execution_is_inferred(tmp_path, audit):
    profile, report = audit
    item = record(report)
    del item["receipt"]
    graph = claim_graph(profile, report["audit_id"], batch(tmp_path, report, [item]))
    node = next(node for node in graph["nodes"] if node["id"] == "record:experiment")
    assert "receipt" not in node
    assert claim_graph(profile, report["audit_id"], expected_root=graph["graph_seal"]["root"]) == graph


def test_historical_graph_root_retains_legacy_leaves(tmp_path, audit):
    from anaconda_harness.integrity import merkle

    profile, report = audit
    finding = report["findings"][0]
    fid = finding["finding_id"]
    nodes = [
        {"id": fid, "kind": "hypothesis", "text": finding["observation"], "state": "HYPOTHESIS"},
        {"id": "source:" + fid, "kind": "source_quote", "commit": report["commit"], "path": finding["path"],
         "line": finding["line"], "quote": finding["quote"]},
    ]
    edges = [{"from": fid, "to": "source:" + fid, "relation": "cites"}]
    historic = merkle([{"kind": "claims-v1", "audit_id": report["audit_id"], "commit": report["commit"]},
                       *nodes, *edges])
    graph = claim_graph(profile, report["audit_id"], expected_root=historic["root"])
    assert graph["graph_seal"] == historic
    from anaconda_harness.inspection import audit_markdown
    assert historic["root"] in audit_markdown(profile, report)


def test_import_and_dossier_never_open_declared_artifact(tmp_path, audit):
    from anaconda_harness.inspection import audit_markdown

    profile, report = audit
    item = record(report)
    reference = str(tmp_path / "artifact-never-opened.bin")
    item["receipt"]["artifacts"] = [{"reference": reference, "sha256": "e" * 64}]
    path = batch(tmp_path, report, [item])
    real_open, real_os_open = builtins.open, os.open

    def guarded_open(file, *args, **kwargs):
        if os.fspath(file) == reference:
            raise AssertionError("artifact must not be opened")
        return real_open(file, *args, **kwargs)

    def guarded_os_open(file, *args, **kwargs):
        if os.fspath(file) == reference:
            raise AssertionError("artifact must not be opened")
        return real_os_open(file, *args, **kwargs)

    with patch("builtins.open", side_effect=guarded_open), patch("os.open", side_effect=guarded_os_open), \
         patch("socket.socket", side_effect=AssertionError("network forbidden")), \
         patch("subprocess.Popen", side_effect=AssertionError("process forbidden")):
        claim_graph(profile, report["audit_id"], path)
        rendered = audit_markdown(profile, report)
    assert "e" * 64 in rendered


def test_sensitive_looking_nested_receipt_is_rejected_without_echo(tmp_path, audit):
    profile, report = audit
    item = record(report)
    marker = "fixture-sensitive-value"
    item["receipt"]["observed"] = "password = '" + marker + "'"
    with pytest.raises(ValueError) as exc:
        claim_graph(profile, report["audit_id"], batch(tmp_path, report, [item]))
    assert marker not in str(exc.value)


def test_dossier_uses_real_graph_decisions_and_safe_inert_text(tmp_path, audit):
    from anaconda_harness.inspection import audit_markdown, export_report

    profile, report = audit
    fid = report["findings"][0]["finding_id"]
    transition(profile, fid, "UNDER_REVIEW", "Análise humana sintética.")
    first = record(report)
    first["text"] = '<img src=x>\n## FORGED\n[click](https://example.invalid/)'
    alternative = {"id": "alt", "finding_id": fid, "kind": "alternative", "relation": "alternative_to",
                   "source": "contrato", "text": "Explicação alternativa."}
    review = {"id": "review", "finding_id": fid, "kind": "independent_review", "relation": "supports",
              "source": "outro-revisor", "text": "Parecer sintético."}
    graph = claim_graph(profile, report["audit_id"], batch(tmp_path, report, [first, alternative, review]))
    investigation = {"id": "case-synthetic", "hypothesis": "Investigação local", "controls": ["controle X"]}
    with patch("socket.socket", side_effect=AssertionError("network forbidden")), \
         patch("subprocess.Popen", side_effect=AssertionError("process forbidden")):
        content = audit_markdown(profile, report, investigation=investigation)
    for value in (graph["graph_seal"]["root"], report["evidence_seal"]["root"], "executed", "Saída 1",
                  "Causa declarada", "Impacto declarado", "Parecer sintético", "Explicação alternativa",
                  "Análise humana sintética", "Investigação local", "controle X", "c" * 64, "d" * 40):
        assert value in content
    assert "importad" in content.lower() and "não" in content.lower()
    assert "<img" not in content and "&lt;img" in content
    assert "\n## FORGED" not in content and "[click](https://example.invalid/)" not in content
    target = tmp_path / "audit.md"
    export_report(profile, report["repository"], report["audit_id"], target)
    written = target.read_text(encoding="utf-8")
    assert graph["graph_seal"]["root"] in written and "Parecer sintético" in written


def test_nested_receipt_and_investigation_markup_are_inert(tmp_path, audit):
    from anaconda_harness.inspection import audit_markdown

    profile, report = audit
    item = record(report)
    payload = '<script>alert(1)</script>\n## FORGED\n[click](https://example.invalid/)'
    item["receipt"]["procedure"] = payload
    item["receipt"]["preconditions"] = [payload]
    item["receipt"]["negative_control"]["observed"] = payload
    item["receipt"]["comparison"]["after"]["observed"] = payload
    claim_graph(profile, report["audit_id"], batch(tmp_path, report, [item]))
    content = audit_markdown(profile, report, investigation={"hypothesis": payload})
    assert "<script>" not in content and "&lt;script&gt;" in content
    assert "\n## FORGED" not in content and "[click](https://example.invalid/)" not in content
    assert "não verifica os artefatos" in content
    assert "não confirma a origem ou a veracidade" in content
    assert r"SHA\-256 do caso declarado" in content


def test_dossier_exposes_imported_coverage_with_declared_provenance(tmp_path, audit):
    from anaconda_harness.inspection import audit_markdown

    profile, report = audit
    raw = deepcopy(report)
    raw.pop("audit_id")
    raw.pop("evidence_seal")
    raw["test_results_sha256"] = "f" * 64
    raw["test_spectrum"] = {"ranking": [{"path": "src/example.py", "line": 2,
                                          "ef": 2, "nf": 0, "ep": 1, "score": 0.8}]}
    saved = save(profile, raw)
    graph = claim_graph(profile, saved["audit_id"])
    assert any(node["kind"] == "imported_test_coverage" for node in graph["nodes"])
    rendered = audit_markdown(profile, saved)
    assert "Coberturas de teste importadas" in rendered
    assert "f" * 64 in rendered and "0\\.8" in rendered
    assert "não comprovam a hipótese" in rendered


def test_legacy_critical_report_does_not_claim_missing_markdown_verification(tmp_path, audit):
    from anaconda_harness.inspection import audit_markdown

    profile, report = audit
    original = deepcopy(report)
    original.pop("audit_id")
    original.pop("evidence_seal")
    original.pop("evidence_check")
    saved = save(profile, original)
    critic = inspect_report(profile, saved["repository"], saved["audit_id"], "critico")
    assert critic["evidence_check"]["recorded"] is False
    rendered = audit_markdown(profile, saved).lower()
    assert "não há registro" in rendered
    assert "apenas a correspondência literal com a fonte foi verificada" not in rendered


def test_standalone_investigation_markdown_and_atomic_writer(tmp_path):
    from anaconda_harness.inspection import write_markdown
    from anaconda_harness.reporting import investigation_markdown

    state = {"id": "case", "hypothesis": "<img src=x>", "controls": ["controle inerte"],
             "next_action": "revisar", "audits": []}
    rendered = investigation_markdown(state)
    assert "&lt;img" in rendered and "<img" not in rendered
    assert "controle inerte" in rendered and "não" in rendered.lower()
    path = tmp_path / "case.md"
    assert write_markdown(rendered, path) == str(path.resolve())
    with pytest.raises(FileExistsError):
        write_markdown("outro", path)
    assert path.read_text(encoding="utf-8") == rendered


def test_additional_source_references_are_in_graph_without_duplicating_primary(tmp_path):
    from anaconda_harness.inspection import audit_markdown
    from anaconda_harness.reporting import _literal

    profile = tmp_path / "ledger"
    report = save(profile, {
        "repository": str(tmp_path / "repo"), "commit": "a" * 40, "scope": "src", "model": "fixture",
        "findings": [{"path": "src/a.py", "line": 1, "quote": "source()", "observation": "Fluxo suspeito",
                      "recommendation": "Revisar fluxo", "references": [
                          {"role": "sink", "path": "src/b.py", "line": 2, "quote": "sink(value)"},
                          {"role": "guard", "path": "src/c.py", "line": 3, "quote": "if valid:"},
                      ]}],
    })
    graph = claim_graph(profile, report["audit_id"])
    quotes = [node for node in graph["nodes"] if node["kind"] == "source_quote"]
    assert len(quotes) == 3
    assert {(node.get("role"), node["path"], node["line"]) for node in quotes} == {
        (None, "src/a.py", 1), ("sink", "src/b.py", 2), ("guard", "src/c.py", 3),
    }
    assert sum(edge["relation"] == "cites" for edge in graph["edges"]) == 3
    rendered = audit_markdown(profile, report)
    assert rendered.count(_literal("source()")) == 1
    assert rendered.count(_literal("sink(value)")) == 1
    assert graph["graph_seal"]["root"] in rendered
