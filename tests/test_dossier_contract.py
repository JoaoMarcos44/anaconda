"""Structured audit findings remain compatible with older reports."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import claude_code, cli, codex
from anaconda_harness.provenance import Reply
from anaconda_harness.review import INSTRUCTIONS


SOURCE = "def process(value):\n    return value\n"


@pytest.fixture
def answer():
    return {"summary": "Revisão sintética", "limitations": [], "findings": [{
        "path": "src/a.py", "line": 2, "quote": "return value", "observation": "Hipótese sintética.",
        "recommendation": "Revisar o contrato.", "references": [],
        "cause": "A entrada pode não ser validada.", "impact": "Um resultado indevido pode ocorrer.",
        "preconditions": ["A entrada é externa.", "A chamada usa este caminho."],
    }]}


def test_strict_provider_schema_and_prompt_describe_dossier_fields():
    schema = json.loads(Path(codex.SCHEMA).read_text(encoding="utf-8"))
    finding = schema["properties"]["findings"]["items"]
    assert set(finding["required"]) == set(finding["properties"])
    assert {"cause", "impact", "preconditions"} <= set(finding["required"])
    for name in ("cause", "impact"):
        assert set(finding["properties"][name]["type"]) == {"string", "null"}
    assert finding["properties"]["preconditions"] == {"type": "array", "items": {"type": "string"}}
    assert claude_code.SCHEMA == codex.SCHEMA
    assert all(word in INSTRUCTIONS for word in ("cause", "impact", "preconditions", "null"))
    assert '"preconditions"' in claude_code.audit_prompt({"src/a.py": SOURCE})


def test_dossier_fields_allow_null_and_old_responses(answer):
    files = {"src/a.py": SOURCE}
    cli.verify(answer, files)
    answer["findings"][0].update(cause=None, impact=None, preconditions=[])
    cli.verify(answer, files)
    for name in ("cause", "impact", "preconditions", "references"):
        del answer["findings"][0][name]
    cli.verify(answer, files)


@pytest.mark.parametrize("field,value", [
    ("cause", True), ("cause", " "), ("cause", "x" * 4001), ("cause", "a\0b"),
    ("impact", []), ("impact", ""), ("impact", "x" * 4001),
    ("preconditions", None), ("preconditions", "condition"), ("preconditions", ["ok"] * 9),
    ("preconditions", [None]), ("preconditions", [" "]), ("preconditions", ["x" * 2001]),
    ("preconditions", ["a\0b"]),
])
def test_invalid_dossier_fields_are_rejected(answer, field, value):
    answer["findings"][0][field] = value
    with pytest.raises(ValueError):
        cli.verify(answer, {"src/a.py": SOURCE})


def test_cli_roundtrip_renders_escaped_cause_impact_and_preconditions(tmp_path, monkeypatch, capsys, answer):
    repo = tmp_path / "repo"
    repo.mkdir()
    src = repo / "src" / "a.py"
    src.parent.mkdir()
    src.write_text(SOURCE, encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=", "commit", "-qm", "fixture")
    payload = '<script>bad</script>\n## FORGED\n[click](https://bad.example)'
    answer["findings"][0].update(cause=payload, impact=payload, preconditions=[payload])
    monkeypatch.setattr(repository_actions.claude_code, "review", lambda files, model, **kw:
                        Reply(json.dumps(answer), None, {"reported_model": model}))
    profile = tmp_path / "ledger"
    reports = []
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--provider", "claude-code", "--model", "fixture-model"]
    assert cli.main(args, on_json=reports.append) == 0, capsys.readouterr().err
    report = reports[0]
    assert report["findings"][0]["preconditions"] == [payload]
    recalled = []
    assert cli.main(["--report", report["audit_id"], "--ledger-dir", str(profile)], on_json=recalled.append) == 0
    assert recalled[0] == report
    assert cli.main(["--report", report["audit_id"], "--ledger-dir", str(profile), "--format", "markdown"]) == 0
    document = capsys.readouterr().out
    assert "Causa declarada" in document and "Impacto declarado" in document and "Condições prévias" in document
    assert document.count("&lt;script&gt;") >= 3
    assert "<script>" not in document and "\n## FORGED" not in document
    assert "https://bad.example" not in document


def test_null_fields_do_not_add_claimed_dossier_details(answer):
    finding = answer["findings"][0]
    finding.update(cause=None, impact=None, preconditions=[])
    from anaconda_harness.reporting import markdown
    report = {**deepcopy(answer), "method": "static_inspection"}
    document = markdown(report)
    assert "Causa declarada" not in document and "Impacto declarado" not in document
    assert "Condições prévias" not in document
