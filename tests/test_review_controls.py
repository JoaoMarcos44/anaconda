"""Exercise defensive review decisions on inert labels using the installed harness and Hermes."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import claude_code, cli
from anaconda_harness.claims import claim_graph
from anaconda_harness.experiment_data import ENTRY, case_repository, cases, fixture_repository, labels
from anaconda_harness.inspection import inspect_report
from anaconda_harness.ledger import load, recent_attempts
from anaconda_harness.policy import set_policy
from anaconda_harness.provenance import Reply
from anaconda_harness.reader import read_source
from anaconda_harness.snapshot import inventory


@pytest.fixture
def configs(tmp_path):
    repo = tmp_path / "config-repo"
    fixture_repository(repo, {
        "pyproject.toml": '[project]\nname = "demo"\n', "schema.json": '{"type":"integer"}\n',
        ".github/workflows/tests.yml": "name: ci\n", ".github/workflows/nested/deploy.yml": "name: ignored\n",
        ".github/workflows/.hidden.yml": "name: ignored\n", ".github/actions/action.yml": "name: ignored\n",
        ".private/config.json": "{}\n", "secrets-prod.json": "{}\n",
        "settings.yml": "password: local-fixture-value\n", "app.py": "n = 1\n",
    }, "config controls")
    return repo


def test_config_capture_requires_both_opt_in_and_a_literal_target(configs, tmp_path, capsys):
    profile = tmp_path / "profile"
    for path in ("pyproject.toml", "schema.json", ".github/workflows/tests.yml"):
        assert not inventory(configs, path).entries
        assert list(inventory(configs, path, include_config=True).entries) == [path]
    assert list(inventory(configs, ".", include_config=True).entries) == ["app.py"]
    assert list(inventory(configs, ".github/workflows", include_config=True).entries) == [".github/workflows/tests.yml"]
    for path in (".github/actions/action.yml", ".private/config.json", "secrets-prod.json",
                 ".github/workflows/.hidden.yml", ".github/workflows/nested/deploy.yml"):
        assert not inventory(configs, path, include_config=True).entries
    args = ["--repo", str(configs), "--ledger-dir", str(profile), "--include-config"]
    assert cli.main(["ler", "pyproject.toml", *args]) == 0
    assert "demo" in capsys.readouterr().out
    assert cli.main([*args, "--scope", "settings.yml", "--privacy", "--authorized"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["allowed_to_send"] is False and view["flags"] and "local-fixture-value" not in str(view)
    set_policy(profile, configs, ["."], [".github/workflows"], False)
    with pytest.raises(ValueError):
        read_source(configs, ".", ".github/workflows/tests.yml", profile, include_config=True)


@pytest.mark.parametrize("key", sorted(cases("controls")))
def test_operator_audit_and_critic_on_synthetic_control_families(key, tmp_path, monkeypatch, capsys):
    inputs, oracle = cases("controls"), labels("controls")[key]
    repo, profile = tmp_path / "repo", tmp_path / "ledger"
    commit = case_repository(repo, {key: inputs[key]})
    path, model = key + "/" + ENTRY, "claude-fixture"
    quoted = inputs[key]["files"][ENTRY].splitlines()[1]
    finding = {"path": path, "line": 2, "quote": quoted, "observation": oracle["cause"],
               "recommendation": oracle["recommendation"]}
    answer = {"summary": "Revisão sintética de um rótulo.", "limitations": ["Inspeção textual de um contrato."],
              "findings": [finding] if oracle["variant"] == "defect" else []}
    transport = Mock(return_value=Reply(json.dumps(answer), None, {"reported_model": model}))
    monkeypatch.setattr(claude_code, "complete", transport)
    args = ["--repo", str(repo), "--scope", path, "--ledger-dir", str(profile), "--skill", oracle["skill"],
            "--provider", "claude-code", "--model", model]
    assert cli.main(["auditar", "--authorized", *args]) == 0
    assert transport.call_count == 1 and inputs[key]["function"] in transport.call_args.args[0]
    assert oracle["cause"] not in transport.call_args.args[0]
    row, = recent_attempts(profile)
    report = load(profile, row["audit_id"])
    assert report["commit"] == commit and report["coverage"]["submitted"] == [path]
    assert len(report["findings"]) == int(oracle["variant"] == "defect")
    if not report["findings"]:
        return
    fid = report["findings"][0]["finding_id"]
    fixed_key = "b" + f"{int(key[1:]) + 1:02}"
    tested = fixture_repository(tmp_path / "corrigido", {path: inputs[fixed_key]["files"][ENTRY]}, "fix control")
    records = [
        {"id": "r", "kind": "independent_review", "relation": "supports", "text": oracle["cause"]},
        {"id": "c", "kind": "negative_control", "relation": "inconclusive", "text": "Controle distinto observado."},
        {"id": "f", "kind": "post_fix_test", "relation": "supports", "text": "O revisor registrou a correção.",
         "tested_commit": tested},
    ]
    batch = tmp_path / "observacoes.json"
    batch.write_text(json.dumps({"audit_id": report["audit_id"], "commit": commit, "records": [
        {**r, "finding_id": fid, "source": "revisor-sintetico"} for r in records]}), encoding="utf-8")
    assert cli.main(["--ledger-dir", str(profile), "--claims", row["audit_id"], "--evidence-file", str(batch)]) == 0
    critic = inspect_report(profile, repo, row["audit_id"], "critico")["findings"][0]
    assert critic["independent_reviews"] == [{"relation": "supports", "source": "revisor-sintetico",
                                              "reason": oracle["cause"]}]
    fix, = [r for r in critic["records"] if r["kind"] == "post_fix_test"]
    assert fix["tested_commit"] == tested and critic["state"] == "HYPOTHESIS"
    assert claim_graph(profile, row["audit_id"])["report_integrity"]["status"] == "verified"
    assert cli.main(["critico", row["audit_id"], "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    assert "revisor-sintetico" in capsys.readouterr().out


@pytest.mark.parametrize("filename,source", [
    ("settings.yml", "- password: fixture-private-value\n"),
    ("settings.yml", "env: {PASSWORD: fixture-private-value}\n"),
    ("settings.json", '{"pass\\u0077ord":"fixture-private-value"}'),
    ("settings.toml", '"pass\\u0077ord" = "fixture-private-value"'),
    ("settings.json", '{"broken":'),
    ("settings.json", '{"config":"one","config":"two"}'),
])
def test_configuration_privacy_withholds_literals_and_malformed_structured_files(filename, source):
    from anaconda_harness.privacy import privacy_flags
    flags = privacy_flags({filename: source})
    assert flags and "fixture-private-value" not in str(flags)
    assert not privacy_flags({"settings.yml": "env: {API_KEY: ${{ secrets.KEY }}}\n"})
