"""Exercise the normal review, selection confirmation and export with a two-module case."""
import json

import pytest

from anaconda_harness import claude_code, cli
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "checkout"
    fixture_repository(repo, {
        "src/total.py": "from .desconto import aplicar\n\ndef total(valor):\n    return aplicar(valor)\n",
        "src/desconto.py": "def aplicar(valor):\n    return valor - 1\n",
        "settings.toml": "desconto = 2\n",
    }, "dois modulos e uma configuracao")
    return repo, tmp_path / "perfil"


def test_composed_review_uses_the_confirmed_sources_and_records_their_ids(project, capsys, monkeypatch):
    repo, profile = project
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--provider", "claude-code", "--target", "src/total.py", "--config-path", "settings.toml"]
    assert cli.main([*args, "--privacy"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert set(preview["selected"]) == {"src/total.py", "src/desconto.py", "settings.toml"}
    assert preview["allowed_to_send"]
    seen = []

    def review(files, model, **kwargs):
        seen.append(list(files))
        finding = {"path": "src/total.py", "line": 4, "quote": "return aplicar(valor)",
                   "observation": "O valor recebido segue para o desconto fixo.",
                   "recommendation": "Conferir o desconto contratado.",
                   "references": [{"role": "definition", "path": "src/desconto.py", "line": 2,
                                   "quote": "return valor - 1"},
                                  {"role": "context", "path": "settings.toml", "line": 1,
                                   "quote": "desconto = 2"}]}
        answer = json.dumps({"summary": "Revisão sintética.", "findings": [finding], "limitations": []})
        return Reply(answer, None, {"reported_model": model})

    monkeypatch.setattr(claude_code, "review", review)
    assert cli.main([*args, "--expect-selection", preview["selection_id"]]) == 0
    report = json.loads(capsys.readouterr().out)
    assert seen == [preview["selected"]]
    assert set(report["coverage"]["git_blobs"]) == set(preview["selected"])
    assert report["context_selection"]["configs"] == ["settings.toml"]
    assert cli.main(["--report", report["audit_id"], "--ledger-dir", str(profile), "--format", "markdown"]) == 0
    rendered = capsys.readouterr().out
    assert "desconto" in rendered and "settings" in rendered and report["evidence_seal"]["root"] in rendered
    assert cli.main(["--repo", str(repo), "--authorized", "--ledger-dir", str(profile),
                     "--compare", report["audit_id"]]) == 0
    comparison = json.loads(capsys.readouterr().out)
    assert "settings.toml" in json.dumps(comparison) and "out_of_coverage" not in json.dumps(comparison["findings"])


def test_transport_capabilities_are_visible_when_the_operator_selects_a_provider(project, capsys):
    repo, profile = project
    for provider in ("codex", "claude-code"):
        assert cli.main(["provedor", provider, "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
        message = capsys.readouterr().out.casefold()
        assert "auditoria formal" in message and "conversa" in message


def test_case_paths_keep_the_original_authorized_directory(project, capsys):
    from anaconda_harness import investigations

    repo, profile = project
    case = investigations.create(profile, repo / "src", "src", authorized=True,
                                 hypothesis="Conferir total", contract="Aplicar desconto")
    options = ["--repo", str(repo), "--authorized", "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main([*options, "--privacy", "--target", "src/total.py", "--config-path", "settings.toml"]) == 1
    assert "diretório" in capsys.readouterr().err


def test_case_blocks_a_prompt_that_exceeds_its_remaining_source_budget(project, capsys, monkeypatch):
    from anaconda_harness import investigations

    repo, profile = project
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="Conferir total",
                                 contract="Aplicar desconto", budgets={"source_bytes": 1})
    options = ["--repo", str(repo), "--authorized", "--ledger-dir", str(profile), "--case-id", case["id"],
               "--provider", "claude-code", "--target", "src/total.py"]
    monkeypatch.setattr(claude_code, "review", lambda *a, **kw: pytest.fail("budget exceeded before sending"))
    assert cli.main([*options, "--privacy"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["allowed_to_send"] and preview["exhausted_budgets"] == ["source_bytes"]
    assert cli.main([*options, "--expect-selection", preview["selection_id"]]) == 1
    assert not investigations.get(profile, case["id"])["attempts"]


def test_linking_a_wider_audit_respects_the_case_directory(project, capsys, monkeypatch):
    from anaconda_harness import investigations

    repo, profile = project
    case = investigations.create(profile, repo / "src", "src", authorized=True,
                                 hypothesis="Conferir total", contract="Aplicar desconto")
    def review(files, model, **kwargs):
        return Reply(json.dumps({"summary": "Revisão local.", "findings": [], "limitations": []}),
                     None, {"reported_model": model})
    monkeypatch.setattr(claude_code, "review", review)
    assert cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
                     "--config-path", "settings.toml", "--provider", "claude-code"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "settings.toml" in report["coverage"]["submitted"]
    with pytest.raises(ValueError, match="diretório"):
        investigations.link_audit(profile, repo, case["id"], report["audit_id"], request_id="ampla")


def test_missing_dependency_stays_visible_in_the_export(project, capsys, monkeypatch):
    repo, profile = project
    args = ["--repo", str(repo), "--scope", "src/total.py", "--authorized", "--ledger-dir", str(profile),
            "--provider", "claude-code", "--target", "src/total.py"]
    assert cli.main([*args, "--plan"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["selection_status"] == "partial" and plan["context_selection"]["omissions"]

    def review(files, model, **kwargs):
        return Reply(json.dumps({"summary": "Revisão parcial.", "findings": [], "limitations": []}),
                     None, {"reported_model": model})

    monkeypatch.setattr(claude_code, "review", review)
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert cli.main(["--report", report["audit_id"], "--ledger-dir", str(profile), "--format", "markdown"]) == 0
    dossier = capsys.readouterr().out.replace("\\_", "_").casefold()
    assert "seleção parcial" in dossier and "unresolved_or_outside_scope" in dossier
