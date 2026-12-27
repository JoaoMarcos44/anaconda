"""Class labels (CWE/CAPEC/VRT) attached to saved findings, catalog resolution and report display."""
from __future__ import annotations

from contextlib import closing
import re
import sqlite3

import pytest

from anaconda_harness import classes, lenses, reporting
from anaconda_harness.ledger import (findings_for_class, finding_classes, classes_by_finding, classify_finding,
                                     load, save)


@pytest.fixture
def saved(tmp_path):
    repo = tmp_path / "repositorio"
    repo.mkdir()
    report = save(tmp_path / "perfil", {
        "repository": str(repo), "commit": "b" * 40, "scope": ".", "model": "modelo-sintetico",
        "findings": [{"path": "src/a.py", "line": 3, "quote": "valor = entrada()", "observation": "Hipótese.",
                      "recommendation": "Conferir."}],
    })
    return tmp_path / "perfil", report


def _tables(data_dir):
    with closing(sqlite3.connect(data_dir / "review-ledger.sqlite3")) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_classify_saved_finding_and_query_both_directions(saved):
    data_dir, report = saved
    finding_id = report["findings"][0]["finding_id"]
    record = classify_finding(data_dir, finding_id, "cwe", "89", "humano")
    assert (record["scheme"], record["class_id"], record["origin"]) == ("cwe", "CWE-89", "humano")
    classify_finding(data_dir, finding_id, "capec", "capec-66", "lente")
    classify_finding(data_dir, finding_id, "cwe", "CWE-89", "humano")
    labels = [(c["scheme"], c["class_id"], c["origin"]) for c in finding_classes(data_dir, finding_id)]
    assert labels == [("capec", "CAPEC-66", "lente"), ("cwe", "CWE-89", "humano")]
    assert findings_for_class(data_dir, "cwe", "CWE-89") == [finding_id]
    assert findings_for_class(data_dir, "cwe", "CWE-79") == []
    assert set(classes_by_finding(data_dir, [finding_id, "finding_" + "0" * 64])) == {finding_id}
    assert load(data_dir, report["audit_id"]) == report


@pytest.mark.parametrize("scheme, class_id, origin", [
    ("cwe", "CWE-999999", "humano"), ("capec", "CWE-89", "humano"), ("cwe", "CWE-89", "modelo"),
    ("owasp", "A01", "humano"), ("vrt", "categoria.inexistente", "humano"),
])
def test_reject_unknown_class_scheme_or_origin(saved, scheme, class_id, origin):
    data_dir, report = saved
    with pytest.raises(ValueError):
        classify_finding(data_dir, report["findings"][0]["finding_id"], scheme, class_id, origin)


def test_reject_unknown_finding_without_creating_profile(tmp_path):
    with pytest.raises(ValueError, match="Achado"):
        classify_finding(tmp_path / "vazio", "finding_" + "1" * 64, "cwe", "CWE-89", "humano")
    assert not (tmp_path / "vazio").exists()


def test_reads_create_neither_profile_nor_table(saved, tmp_path):
    assert finding_classes(tmp_path / "nada", "finding_x") == []
    assert findings_for_class(tmp_path / "nada", "cwe", "CWE-89") == []
    assert not (tmp_path / "nada").exists()
    data_dir, report = saved
    before = _tables(data_dir)
    assert "anaconda_finding_classes" not in before
    assert finding_classes(data_dir, report["findings"][0]["finding_id"]) == []
    assert _tables(data_dir) == before


def test_vrt_accepts_dotted_id(saved):
    data_dir, report = saved
    record = classify_finding(data_dir, report["findings"][0]["finding_id"], "vrt",
                                  "active_directory.configuration_weaknesses", "humano")
    assert record["class_id"] == "active_directory.configuration_weaknesses"


def test_resolve_cwe_family_capec_and_class_without_lens():
    assert classes.resolver("CWE-89").lens.id == "injecao"
    assert classes.resolver("cwe-20").lens.id == "injecao"
    assert classes.resolver("CAPEC-66").lens.id == "injecao"
    assert classes.resolver("caminho").lens.id == "caminho"
    without_lens = classes.resolver("CWE-79")
    assert without_lens.lens is None and without_lens.entry["bucket"] == "estatico"
    assert classes.resolver("xss").lens is None and classes.resolver("xss").family == "xss"
    human = classes.resolver("CWE-208")
    assert human.lens is None and human.human
    with pytest.raises(ValueError):
        classes.resolver("CWE-999999")


def test_catalog_family_matches_lens_declaring_cwe():
    entries = classes._entries()
    divergent = [(lens.id, f"CWE-{c}", entries[f"CWE-{c}"]["familia"])
                   for lens in lenses.load() for c in lens.cwes
                   if f"CWE-{c}" in entries and entries[f"CWE-{c}"]["familia"] != lens.id]
    assert divergent == []
    resolution = classes.resolver("CWE-915")
    assert (resolution.lens.id, resolution.family) == ("desserializacao", "desserializacao")


def test_coverage_counts_only_static_and_config():
    lines = {line["familia"]: line for line in classes.coverage()}
    assert "" not in lines
    injection, xss = lines["injecao"], lines["xss"]
    assert 0 < injection["com_lente"] <= injection["total"]
    assert xss["com_lente"] == 0 and xss["total"] > 0
    assert injection["lente"] == "injecao" and xss["lente"] is None


def test_report_lists_classes_per_finding(saved):
    data_dir, report = saved
    finding_id = report["findings"][0]["finding_id"]
    classify_finding(data_dir, finding_id, "cwe", "CWE-89", "humano")
    text = reporting.markdown(report, classes=classes_by_finding(data_dir, [finding_id]))
    assert "Classes de falha" in text and re.search(r"CWE\\?-89 \(humano\)", text)
    assert "Classes de falha" not in reporting.markdown(report)
    assert reporting.classes_section(report, {}) == []
