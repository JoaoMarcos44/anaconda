"""Local audit inspection and no-overwrite Markdown export."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json

import pytest

from anaconda_harness.ledger import save
from anaconda_harness.inspection import audit_markdown
from anaconda_harness.workflow import transition


@pytest.fixture
def report(tmp_path):
    return {
        "repository": str(tmp_path / "repository"),
        "commit": "a" * 40,
        "scope": "src",
        "model": "synthetic-model",
        "provider": "synthetic-provider",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "evidence_check": "literal_source_line",
        "summary": "Inspeção sintética.",
        "limitations": ["O comportamento não foi executado."],
        "coverage": {"submitted": ["src/example.py"], "skipped": {"binary": 1}},
        "findings": [{
            "path": "src/example.py", "line": 4, "quote": "return item['id']",
            "observation": "A chave pode estar ausente.", "recommendation": "Validar a entrada.",
        }],
    }


def test_history_filters_repository_and_orders_latest_without_creating_store(tmp_path, report):
    from anaconda_harness.inspection import history

    data_dir = tmp_path / "ledger"
    assert history(data_dir, report["repository"]) == []
    assert not data_dir.exists()
    first = save(data_dir, report)
    other = deepcopy(report)
    other["repository"] = str(tmp_path / "other")
    save(data_dir, other)
    newer = deepcopy(report)
    newer["commit"] = "b" * 40
    second = save(data_dir, newer)

    rows = history(data_dir, tmp_path / "repository" / ".." / "repository")
    assert [row["audit_id"] for row in rows] == [second["audit_id"], first["audit_id"]]
    assert rows[0]["commit"] == "b" * 40
    assert rows[0]["finding_count"] == 1
    assert "findings" not in rows[0] and "summary" not in rows[0]
    assert history(data_dir, report["repository"], limit=1) == rows[:1]
    for limit in (0, -1, True, "2"):
        with pytest.raises(ValueError):
            history(data_dir, report["repository"], limit=limit)
    json.dumps(rows, allow_nan=False)


def test_findings_evidence_and_critical_view_show_recorded_manual_state(tmp_path, report):
    from anaconda_harness.inspection import inspect_report

    data_dir = tmp_path / "ledger"
    saved = save(data_dir, report)
    finding = saved["findings"][0]
    finding_id = finding["finding_id"]
    for target in ("UNDER_REVIEW", "SUPPORTED", "HUMAN_VERIFIED"):
        transition(data_dir, finding_id, target, "Declaração humana sintética")

    findings = inspect_report(data_dir, report["repository"], saved["audit_id"], "findings")
    assert findings["findings"] == [{"finding_id": finding_id,
                                    "hypothesis": finding["observation"], "state": "HUMAN_VERIFIED"}]
    evidence = inspect_report(data_dir, report["repository"], saved["audit_id"], "evidencias")
    assert evidence["evidencias"] == [{"finding_id": finding_id, "path": finding["path"],
                                        "line": finding["line"], "quote": finding["quote"]}]
    critic = inspect_report(data_dir, report["repository"], saved["audit_id"], "critico")
    assert critic["evidence_check"]["method"] == "literal_source_line"
    assert critic["evidence_check"]["recorded"] is True
    assert critic["limitations"] == report["limitations"]
    assert critic["limitations_recorded"] is True
    assert critic["findings"][0]["state"] == "HUMAN_VERIFIED"
    assert critic["findings"][0]["questions"]
    assert "declara" in critic["notice"].casefold()
    for item in (findings, evidence, critic):
        assert item["audit_id"] == saved["audit_id"]
        json.dumps(item, allow_nan=False)


def test_tokens_only_report_provider_values_and_explicit_absences(tmp_path, report):
    from anaconda_harness.inspection import inspect_report

    data_dir = tmp_path / "ledger"
    report["provider_usage"] = {"input_tokens": 101, "cached_input_tokens": 0, "output_tokens": 12}
    saved = save(data_dir, report)
    tokens = inspect_report(data_dir, report["repository"], saved["audit_id"], "tokens")
    assert tokens["available"] is True
    assert tokens["provider_usage"] == report["provider_usage"]

    report["provider_usage"] = {"input_tokens": True, "cached_input_tokens": -1}
    without_usage = save(data_dir, report)
    tokens = inspect_report(data_dir, report["repository"], without_usage["audit_id"], "tokens")
    assert tokens["available"] is False
    assert tokens["provider_usage"] == {"input_tokens": None, "cached_input_tokens": None,
                                         "output_tokens": None}
    assert "indispon" in tokens["notice"].casefold()
    json.dumps(tokens, allow_nan=False)


def test_legacy_critical_view_does_not_claim_literal_verification(tmp_path, report):
    from anaconda_harness.inspection import inspect_report

    report.pop("evidence_check")
    saved = save(tmp_path / "ledger", report)
    critic = inspect_report(tmp_path / "ledger", report["repository"], saved["audit_id"], "critico")
    assert critic["evidence_check"]["recorded"] is False
    assert critic["evidence_check"]["method"] is None
    assert "não há registro" in critic["evidence_check"]["notice"].casefold()


def test_inspection_and_export_refuse_audit_from_another_repository(tmp_path, report):
    from anaconda_harness.inspection import export_report, inspect_report

    data_dir = tmp_path / "ledger"
    saved = save(data_dir, report)
    wrong = tmp_path / "other"
    for kind in ("findings", "evidencias", "tokens", "critico"):
        with pytest.raises(ValueError, match="reposit"):
            inspect_report(data_dir, wrong, saved["audit_id"], kind)
    target = tmp_path / "report.md"
    with pytest.raises(ValueError, match="reposit"):
        export_report(data_dir, wrong, saved["audit_id"], target)
    assert not target.exists()
    with pytest.raises(ValueError):
        inspect_report(data_dir, report["repository"], saved["audit_id"], "unsupported")


def test_export_is_complete_and_refuses_overwrite(tmp_path, report):
    from anaconda_harness.inspection import export_report

    data_dir = tmp_path / "ledger"
    saved = save(data_dir, report)
    target = tmp_path / "report.md"
    result = export_report(data_dir, report["repository"], saved["audit_id"], target)
    assert result["audit_id"] == saved["audit_id"]
    assert result["path"] == str(target.resolve())
    assert target.read_text(encoding="utf-8") == audit_markdown(data_dir, saved)
    with pytest.raises(FileExistsError):
        export_report(data_dir, report["repository"], saved["audit_id"], target)
    assert target.read_text(encoding="utf-8") == audit_markdown(data_dir, saved)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ledger", "report.md"]


def test_failed_export_leaves_no_partial_or_temporary_file(tmp_path, report, monkeypatch):
    from anaconda_harness import inspection

    data_dir = tmp_path / "ledger"
    saved = save(data_dir, report)
    target = tmp_path / "report.md"

    def fail_link(*args, **kwargs):
        raise OSError("synthetic publish failure")

    monkeypatch.setattr(inspection.os, "link", fail_link)
    with pytest.raises(OSError, match="synthetic publish failure"):
        inspection.export_report(data_dir, report["repository"], saved["audit_id"], target)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ledger"]


def test_concurrent_exports_do_not_overwrite_one_another(tmp_path, report):
    from anaconda_harness.inspection import export_report

    data_dir = tmp_path / "ledger"
    saved = save(data_dir, report)
    target = tmp_path / "report.md"

    def attempt(_):
        try:
            return export_report(data_dir, report["repository"], saved["audit_id"], target)
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sum(result is not None for result in results) == 1
    assert target.read_text(encoding="utf-8") == audit_markdown(data_dir, saved)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ledger", "report.md"]
