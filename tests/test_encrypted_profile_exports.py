"""Read the selected SQLCipher history through CLI output and callbacks, with one prompt per command."""
from contextlib import closing
import json
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest
from review_ledger.models import LedgerError
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import cli, encrypted_profile, ledger, policy, private_prompt
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def project(tmp_path):
    repo, profile = tmp_path / "loja", tmp_path / "Histórico de março #3"
    commit = fixture_repository(repo, {
        "src/preços.py": "# Cálculo\ndef arredondar(valores=[]):\n    return [round(v) for v in valores]\n",
        "src/arquivo.py": "def arredondar(valores): return valores\n",
    }, "Loja")
    policy.set_policy(profile, repo, ["src"], ["src/arquivo.py"], False)
    report = ledger.save(profile, {
        "repository": str(repo), "commit": commit, "scope": "src", "provider": "local",
        "model": "fixture", "method": "static_ast", "rule_ids": ["ANA101"],
        "summary": "Conferência de arredondamento", "coverage": {"scanned": ["src/preços.py"]},
        "findings": [{"rule_id": "ANA101", "severity": "MEDIUM", "path": "src/preços.py", "line": 2,
                      "column": 1, "quote": "def arredondar(valores=[]):",
                      "observation": "Arredondamento com lista inicial",
                      "recommendation": "Conferir o contrato para listas vazias"}],
    })
    return profile, report


@pytest.fixture
def invoke(project, monkeypatch, capsys):
    profile, report = project
    password = "Frase fictícia " + uuid4().hex
    hidden = Mock(return_value=password)
    monkeypatch.setattr(private_prompt, "read_hidden", hidden)
    encrypted_profile.protect(profile, password)
    database = profile / "review-ledger.sqlite3"
    assert encrypted_profile.protected(profile)
    with closing(driver.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.set_key(password.encode())
        assert db.execute("SELECT audit_id FROM anaconda_audits").fetchall() == [(report["audit_id"],)]

    def run(*args, on_json=None, write=False, error=None):
        before = database.read_bytes()
        hidden.reset_mock()
        code = cli.main(["--ledger-dir", str(profile), *args], on_json=on_json)
        out, err = capsys.readouterr()
        assert password not in out + err
        if error is None:
            assert code == 0 and not err
        else:
            assert code == 1 and error in err
        hidden.assert_called_once()
        assert hidden.call_args.kwargs["stream"] is sys.stderr
        with pytest.raises(LedgerError) as blocked:
            ledger.load(profile, report["audit_id"])
        assert blocked.value.code == "profile_locked"
        after = database.read_bytes()
        if write:
            assert after != before
        else:
            assert after == before
        assert not after.startswith(b"SQLite format 3\0")
        assert report["audit_id"].encode() not in after and password.encode() not in after
        return out

    return run


def test_compact_search_and_callback_obey_saved_exclusions(project, invoke):
    _, report = project
    args = ["--repo", report["repository"], "--scope", "src", "--authorized", "--search", "arredondar",
            "--format", "compact"]
    text = invoke(*args)
    result = json.loads(text)
    assert text.count("\n") == 1 and "arquivo.py" not in text and "valores" not in text
    assert result["view"] == "anaconda-search-locations-v1" and result["commit"] == report["commit"]
    assert result["paths"] == ["src/preços.py"]
    assert result["results"] == [{"at": [0, 2], "exact_match": True}]
    assert result["coverage"]["skipped"]["policy"] == 1
    captured = []
    assert invoke(*args, on_json=captured.append) == ""
    assert captured == [result]


def test_report_callback_releases_the_profile_even_when_the_reader_stops(project, invoke):
    _, report = project
    args = ["--report", report["audit_id"], "--format", "json"]
    captured = []

    def stop(value):
        captured.append(value)
        raise ValueError("Leitura interrompida")

    assert invoke(*args, on_json=stop, error="Leitura interrompida") == ""
    assert captured == [report]
    assert invoke(*args, on_json=captured.append) == ""
    assert captured == [report, report]
    assert json.loads(invoke(*args)) == report


def test_sarif_identifies_the_saved_observation_and_source(project, invoke):
    _, report = project
    finding, = report["findings"]
    sarif = json.loads(invoke("--report", report["audit_id"], "--format", "sarif"))
    assert sarif["version"] == "2.1.0"
    run, = sarif["runs"]
    assert run["properties"] == {"auditId": report["audit_id"], "commit": report["commit"],
                                 "evidenceRoot": report["evidence_seal"]["root"]}
    assert run["columnKind"] == "unicodeCodePoints"
    result, = run["results"]
    assert result["ruleId"] == "ANA101" and result["level"] == "warning"
    assert result["message"]["text"] == finding["observation"]
    assert result["partialFingerprints"]["anacondaFinding/v1"] == finding["finding_id"]
    assert result["locations"] == [{"physicalLocation": {"artifactLocation": {"uri": "src/pre%C3%A7os.py"},
                                                        "region": {"startLine": 2, "startColumn": 1}}}]


def test_imported_claim_is_available_in_later_queries_and_markdown(project, invoke, tmp_path):
    profile, report = project
    finding, = report["findings"]
    note = {"id": "rounding", "kind": "reviewer_note", "source": "revisor local",
            "finding_id": finding["finding_id"], "relation": "supports", "text": "Revisar arredondamento em lote"}
    batch = tmp_path / "registro de março.json"
    batch.write_text(json.dumps({"audit_id": report["audit_id"], "commit": report["commit"], "records": [note]}),
                     encoding="utf-8")
    args = ["--claims", report["audit_id"]]
    graph = json.loads(invoke(*args, "--evidence-file", str(batch), write=True))
    batch.unlink()
    assert graph["report_integrity"]["root"] == report["evidence_seal"]["root"]
    assert {"from": "record:rounding", "to": finding["finding_id"], "relation": "supports"} in graph["edges"]
    stored, = [node for node in graph["nodes"] if node["id"] == "record:rounding"]
    assert stored["source"] == note["source"] and stored["text"] == note["text"]
    assert note["text"].encode() not in (profile / "review-ledger.sqlite3").read_bytes()
    root = graph["graph_seal"]["root"]
    assert json.loads(invoke(*args, "--expected-root", root)) == graph
    document = invoke("--report", report["audit_id"], "--format", "markdown").replace("\\_", "_")
    assert document.startswith("# ANACONDA")
    for value in (report["audit_id"], report["commit"], report["evidence_seal"]["root"], report["summary"],
                  finding["finding_id"], finding["observation"], finding["recommendation"], note["text"], root):
        assert value in document
