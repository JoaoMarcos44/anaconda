"""A console opened in a subdirectory cannot expose other Ledger reports."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
from unittest.mock import patch

import pytest

from anaconda_harness import providers
from anaconda_harness import cli
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply


def run_cli(*args):
    output, error = io.StringIO(), io.StringIO()
    with redirect_stdout(output), redirect_stderr(error):
        code = cli.main([str(arg) for arg in args])
    return code, output.getvalue(), error.getvalue()


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("console-boundary")
    repo, profile = tmp / "repo", tmp / "profile"
    fixture_repository(repo, {
        "src/a.py": "def check(value):\n    assert value > 0\n    return value\n",
        "other/private.py": "def secret(value):\n    assert value > 0\n    return value\n",
        "pyproject.toml": "[project]\nname = 'synthetic'\n",
    }, "fixture")

    def analyze(scope):
        code, output, error = run_cli("--repo", repo, "--scope", scope, "--authorized", "--analyze", "--ledger-dir", profile)
        assert code == 0, error
        return json.loads(output)

    inside = analyze("src")
    outside = analyze("other")
    answer = {"summary": "Revisão sintética", "limitations": [], "findings": [{
        "path": "src/a.py", "line": 2, "quote": "    assert value > 0", "observation": "Hipótese sintética distinta",
        "recommendation": "Revisar contrato", "references": [],
    }]}
    with patch.object(providers.claude_code, "review", return_value=Reply(json.dumps(answer), None, {"reported_model": "fixture"})):
        code, output, error = run_cli("--repo", repo, "--scope", "src", "--target", "src/a.py",
                                      "--config-path", "pyproject.toml", "--authorized", "--ledger-dir", profile,
                                      "--provider", "claude-code", "--model", "fixture")
    assert code == 0, error
    with_config = json.loads(output)
    assert "pyproject.toml" in with_config["coverage"]["submitted"]
    return repo, profile, inside, outside, with_config


@pytest.mark.parametrize("command", ["relatorio", "findings", "evidencias", "critico", "tokens", "vinculos", "integridade"])
@pytest.mark.parametrize("bad_index", [3, 4])
def test_scoped_console_denies_reports_with_outside_scope_or_config(reports, command, bad_index):
    repo, profile, inside, *rest = reports
    bad = reports[bad_index]
    options = ["--repo", repo / "src", "--ledger-dir", profile]
    assert run_cli(command, inside["audit_id"], *options)[0] == 0
    code, output, error = run_cli(command, bad["audit_id"], *options)
    assert code != 0 and error and not output


def test_history_and_export_filter_wider_reports(reports, tmp_path):
    repo, profile, inside, outside, with_config = reports
    options = ["--repo", repo / "src", "--ledger-dir", profile]
    code, output, error = run_cli("historico", *options)
    assert code == 0, error
    assert inside["audit_id"] in output and outside["audit_id"] not in output and with_config["audit_id"] not in output
    for report in (outside, with_config):
        destination = tmp_path / (report["audit_id"] + ".md")
        code, _, _ = run_cli("exportar", report["audit_id"], destination, *options)
        assert code != 0 and not destination.exists()
    destination = tmp_path / "inside.md"
    assert run_cli("exportar", inside["audit_id"], destination, *options)[0] == 0
    assert destination.exists()


def test_finding_actions_obey_directory_but_explicit_ledger_queries_remain_available(reports):
    repo, profile, inside, outside, with_config = reports
    options = ["--repo", repo / "src", "--ledger-dir", profile]
    assert run_cli("estado", inside["findings"][0]["finding_id"], *options)[0] == 0
    for report in (outside, with_config):
        finding = report["findings"][0]["finding_id"]
        assert run_cli("estado", finding, *options)[0] != 0
        assert run_cli("decidir", finding, "UNDER_REVIEW", "nota sintética", *options)[0] != 0
        code, output, error = run_cli("--status", finding, "--ledger-dir", profile)
        assert code == 0, error
        assert json.loads(output)["state"] == "HYPOTHESIS"
        assert run_cli("--report", report["audit_id"], "--ledger-dir", profile)[0] == 0
        assert run_cli("relatorio", report["audit_id"], "--repo", repo, "--ledger-dir", profile)[0] == 0


def test_shared_finding_history_cannot_expose_a_wider_audit(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/a.py": "def check(value):\n    assert value > 0\n    return value\n",
                              "other/b.py": "value = 1\n"}, "fixture")

    def audit(scope):
        code, output, error = run_cli("--repo", repo, "--scope", scope, "--authorized", "--analyze", "--ledger-dir", profile)
        assert code == 0, error
        return json.loads(output)

    inside, wide = audit("src"), audit(".")
    shared = inside["findings"][0]["finding_id"]
    assert any(row["finding_id"] == shared for row in wide["findings"])
    assert run_cli("--transition", shared, "--to", "UNDER_REVIEW", "--note", "nota de auditoria ampla",
                   "--ledger-dir", profile)[0] == 0
    options = ["--repo", repo / "src", "--ledger-dir", profile]
    assert run_cli("estado", shared, *options)[0] != 0
    code, output, _ = run_cli("relatorio", inside["audit_id"], *options)
    assert code != 0 and "nota de auditoria ampla" not in output


def test_narrowed_report_cannot_expose_history_of_a_root_authorized_case(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/a.py": "value = 1\n", "pyproject.toml": "[project]\nname='synthetic'\n"}, "fixture")
    case_file = tmp_path / "case.json"
    case_file.write_text(json.dumps({"hypothesis": "Hipótese", "contract": "Contrato"}), encoding="utf-8")
    options = ["--repo", repo, "--ledger-dir", profile]
    code, output, error = run_cli("caso-criar", case_file, *options, "--scope", "src", "--authorized")
    assert code == 0, error
    case_id = re.search(r"investigation_[0-9a-f]{32}", output).group()
    for name, configs in (("set", ["pyproject.toml"]), ("clear", [])):
        event = tmp_path / f"{name}.json"
        event.write_text(json.dumps({"request_id": name, "event": {"type": "set", "fields": {
            "configs": configs, "targets": ["src/a.py"]}}}),
                         encoding="utf-8")
        assert run_cli("caso-evento", event, *options, "--case-id", case_id)[0] == 0
    reply = Reply(json.dumps({"summary": "Fixture sintética", "findings": [], "limitations": []}), None,
                  {"reported_model": "fixture"})
    with patch.object(providers.claude_code, "review", return_value=reply):
        code, output, error = run_cli(*options, "--case-id", case_id, "--authorized", "--provider", "claude-code",
                                      "--model", "fixture")
    assert code == 0, error
    report = json.loads(output)
    assert not report["context_selection"]["configs"]
    narrow = ["--repo", repo / "src", "--ledger-dir", profile]
    assert run_cli("relatorio", report["audit_id"], *narrow)[0] != 0
    output_path = tmp_path / "restricted.md"
    assert run_cli("exportar", report["audit_id"], output_path, *narrow)[0] != 0
    assert not output_path.exists()
    assert run_cli("--report", report["audit_id"], "--format", "markdown", "--ledger-dir", profile)[0] == 0


def test_directory_checks_git_path_case_and_scanned_blob_map(tmp_path):
    from anaconda_harness.ledger import save

    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/a.py": "value = 1\n"}, "fixture")
    base = {"repository": str(repo), "commit": "a" * 40, "scope": "src", "model": "fixture", "findings": []}
    wrong_scope = save(profile, {**base, "scope": "SRC", "coverage": {"scanned": []}})
    wrong_blob = save(profile, {**base, "coverage": {"scanned": ["src/a.py"],
                                                       "scanned_git_blobs": {"SRC/other.py": "b" * 40}}})
    for report in (wrong_scope, wrong_blob):
        assert run_cli("relatorio", report["audit_id"], "--repo", repo / "src", "--ledger-dir", profile)[0] != 0
        assert run_cli("relatorio", report["audit_id"], "--repo", repo, "--ledger-dir", profile)[0] == 0
    if os.name == "nt":
        code, output, error = run_cli("--repo", repo, "--scope", "src", "--authorized", "--analyze", "--ledger-dir", profile)
        assert code == 0, error
        report = json.loads(output)
        alias = ["--repo", repo / "SRC", "--ledger-dir", profile]
        for wrong in (wrong_scope, wrong_blob):
            assert run_cli("relatorio", wrong["audit_id"], *alias)[0] != 0
        assert run_cli("relatorio", report["audit_id"], *alias)[0] == 0


def test_current_directory_uses_the_local_spelling_for_analysis_and_saved_reports(tmp_path):
    repo, profile = tmp_path / "Loja Teste", tmp_path / "profile"
    fixture_repository(repo, {"src/Módulo/a.py": "value = 1\n", "other/b.py": "value = 2\n"}, "fixture")
    actual, alias = repo / "src/Módulo", repo / "SRC/módulo"
    for directory in (actual, alias):
        local = ["--repo", directory, "--ledger-dir", profile]
        code, output, error = run_cli("--scope", ".", "--authorized", "--analyze", *local)
        if not directory.is_dir():
            assert code != 0
            continue
        assert code == 0, error
        report = json.loads(output)
        assert report["scope"] == "src/Módulo"
        assert report["coverage"]["scanned"] == ["src/Módulo/a.py"]
        assert run_cli("relatorio", report["audit_id"], *local)[0] == 0
        assert run_cli("relatorio", report["audit_id"], "--repo", repo / "other", "--ledger-dir", profile)[0] != 0


def test_console_refuses_to_link_records_to_an_outside_audit(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/a.py": "value = 1\n", "other/b.py": "assert value > 0\n"}, "fixture")
    code, output, error = run_cli("--repo", repo, "--scope", "other", "--authorized", "--analyze", "--ledger-dir", profile)
    assert code == 0, error
    report = json.loads(output)
    evidence = tmp_path / "evidence.json"
    evidence.write_text(json.dumps({"audit_id": report["audit_id"], "commit": report["commit"], "records": [{
        "id": "outside-record", "finding_id": report["findings"][0]["finding_id"], "kind": "reviewer_note",
        "relation": "supports", "source": "fixture", "text": "registro sintético"}]}), encoding="utf-8")
    commands = io.StringIO(f"/vinculos {report['audit_id']}\n/vincular {evidence}\n/sair\n")
    with patch("sys.stdin", commands):
        assert run_cli("--console", "--repo", repo / "src", "--ledger-dir", profile)[0] == 0
    code, output, error = run_cli("--claims", report["audit_id"], "--ledger-dir", profile)
    assert code == 0, error
    assert not any(node.get("id") == "record:outside-record" for node in json.loads(output)["nodes"])
