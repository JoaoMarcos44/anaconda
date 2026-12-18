import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "anaconda_harness" / "catalog-v1.json"
SOURCE_MD = Path.home() / "Downloads" / "lista_integral_cwe_capec_vrt.md"
BUCKETS = {"estatico", "config", "dinamico", "nao_aplicavel", "organizacional"}


def _constructor():
    spec = importlib.util.spec_from_file_location("build_catalog", ROOT / "tools" / "build_catalog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def catalog():
    return json.loads(CATALOG.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def by_id(catalog):
    return {entry["id"]: entry for entry in catalog["entradas"]}


def test_source_versions_and_hash(catalog):
    assert catalog["versao"] == 1
    sources = catalog["fontes"]
    assert (sources["cwe"], sources["capec"], sources["vrt"]) == ("5.0", "3.9", "1.19")
    assert len(sources["md_sha256"]) == 64


def test_counts_by_source_and_unique_ids(catalog):
    entries = catalog["entradas"]
    assert Counter(e["fonte"] for e in entries) == {"cwe": 984, "capec": 615, "vrt": 581}
    assert len({e["id"] for e in entries}) == len(entries)


def test_valid_fields_and_buckets(catalog):
    for entry in catalog["entradas"]:
        assert entry["bucket"] in BUCKETS
        assert entry["nome"]
        assert isinstance(entry["familia"], str)
        if entry["bucket"] in {"nao_aplicavel", "organizacional"}:
            assert entry["familia"] == ""


def test_vrt_organizational_nodes(catalog):
    organizational = [e for e in catalog["entradas"] if e["bucket"] == "organizacional"]
    assert len(organizational) == 144
    assert {e["fonte"] for e in organizational} == {"vrt"}


def test_portuguese_title_only_for_cwe(by_id):
    assert by_id["CWE-89"]["titulo_pt"]
    assert by_id["CAPEC-66"]["titulo_pt"] is None


@pytest.mark.parametrize(("ident", "family"), [
    ("CWE-89", "injecao"), ("CWE-79", "xss"), ("CWE-22", "caminho"), ("CWE-502", "desserializacao"),
    ("CWE-918", "ssrf_xxe_redirect"), ("CWE-611", "ssrf_xxe_redirect"), ("CWE-798", "segredos"),
    ("CAPEC-66", "injecao"), ("CWE-120", "memoria"),
])
def test_representative_families(by_id, ident, family):
    assert by_id[ident]["familia"] == family


@pytest.mark.parametrize(("ident", "bucket"), [
    ("CWE-89", "estatico"), ("CWE-798", "config"), ("CWE-1104", "config"), ("CWE-1191", "nao_aplicavel"),
    ("CWE-22", "estatico"), ("CWE-502", "estatico"),
])
def test_representative_buckets(by_id, ident, bucket):
    assert by_id[ident]["bucket"] == bucket


def test_deprecated_entries_remain_out_of_scope(catalog):
    for entry in catalog["entradas"]:
        if entry["status"] in {"Deprecated", "Obsolete"}:
            assert entry["bucket"] == "nao_aplicavel"


def test_compact_sorted_json():
    text = CATALOG.read_text(encoding="utf-8")
    assert "\n" not in text.strip()
    assert "https://" not in text
    data = json.loads(text)
    keys = [(e["fonte"], e["id"]) for e in data["entradas"]]
    assert keys == sorted(keys, key=_constructor().sort_key)


def test_deterministic_triage_of_synthetic_name():
    module = _constructor()
    assert module.triage("cwe", "Improper Neutralization of Input in a SQL Command", "Base", "Draft") == ("estatico", "injecao")
    assert module.triage("cwe", "Use of Hard-coded Password", "Base", "Draft") == ("config", "segredos")
    assert module.triage("cwe", "Qualquer Coisa", "Base", "Deprecated") == ("nao_aplicavel", "")


def test_dynamic_object_attributes_classified_as_deserialization(by_id):
    module = _constructor()
    name = "Improperly Controlled Modification of Dynamically-Determined Object Attributes"
    assert module.family_of(name) == "desserializacao"
    assert by_id["CWE-915"]["familia"] == "desserializacao"
    assert module.family_of(by_id["CWE-1321"]["nome"]) == "injecao"
    assert by_id["CWE-1321"]["familia"] == "injecao"


@pytest.mark.skipif(not SOURCE_MD.exists(), reason="fonte .md ausente (CI)")
def test_regeneration_matches_checked_in_catalog():
    module = _constructor()
    assert module.generate_json(SOURCE_MD) == CATALOG.read_text(encoding="utf-8")
