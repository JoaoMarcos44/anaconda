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
        status = "unavailable" if provider == "codex" else "available"
        assert f"formal review: {status}" in message and "chat: available" in message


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


def test_local_analysis_with_a_selected_case_is_recoverable_and_obeys_its_budget(project, capsys, tmp_path):
    from anaconda_harness import investigations
    from anaconda_harness.integrity import verify_seal

    repo, profile = project
    path = "src/desconto.py"
    byte_count = len((repo / path).read_text(encoding="utf-8").encode("utf-8"))
    case = investigations.create(profile, repo / "src", "src", authorized=True,
                                 hypothesis="Conferir o desconto", contract="Preservar a taxa",
                                 budgets={"analyzed_bytes": byte_count, "total_tokens": 100, "prompt_bytes": 20_000})
    options = ["--repo", str(repo), "--case-id", case["id"], "--authorized", "--ledger-dir", str(profile)]
    assert cli.main(["analisar", path, *options]) == 0, capsys.readouterr().err
    state = investigations.resume(profile, repo / "src", case["id"])
    audit, = state["audits"]
    assert audit["scope"] == path and audit["coverage"]["scanned"] == [path]
    capsys.readouterr()
    assert cli.main(["--report", audit["audit_id"], "--ledger-dir", str(profile)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["investigation_id"] == case["id"] and verify_seal(report)["status"] == "verified"
    assert state["budget_status"]["analyzed_bytes"]["remaining"] == 0
    assert state["budget_status"]["total_tokens"]["remaining"] == 100 and not state["attempts"]
    assert cli.main(["--privacy", "--provider", "claude-code", *options]) == 0
    assert json.loads(capsys.readouterr().out)["allowed_to_send"]
    assert cli.main(["--analyze", *options]) == 1
    assert "analyzed_bytes" in capsys.readouterr().err
    assert len(investigations.get(profile, case["id"])["audits"]) == 1
    dossier = tmp_path / "local.md"
    assert cli.main(["caso-exportar", str(dossier), *options]) == 0
    assert audit["audit_id"] in dossier.read_text(encoding="utf-8").replace("\\_", "_")


def test_case_local_analysis_checks_status_scope_and_prioritizes_recorded_python_targets(project, capsys):
    from anaconda_harness import investigations

    repo, profile = project
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="Conferir o total",
                                 contract="Aplicar o desconto")
    path = "src/total.py"
    investigations.update(profile, repo, case["id"], {"type": "set", "fields": {"targets": [path]}},
                          request_id="alvo")
    options = ["--repo", str(repo), "--case-id", case["id"], "--authorized", "--ledger-dir", str(profile)]
    assert cli.main(["--analyze", "--scope", ".", *options]) == 1
    assert not investigations.get(profile, case["id"])["audits"]
    capsys.readouterr()
    budget = len((repo / path).read_text(encoding="utf-8").encode("utf-8"))
    assert cli.main(["--analyze", "--review-bytes", str(budget), *options]) == 0, capsys.readouterr().err
    report = json.loads(capsys.readouterr().out)
    assert report["coverage"]["scanned"] == [path] and report["selection_status"] == "partial"
    investigations.update(profile, repo, case["id"], {"type": "pause", "stop_reason": "Aguardar revisão",
                                                       "next_action": "Reler o total"}, request_id="pausa")
    assert cli.main(["analisar", *options]) == 1
    assert len(investigations.get(profile, case["id"])["audits"]) == 1


def test_case_recovers_report_if_process_stops_between_save_and_link(project, tmp_path, capsys, monkeypatch):
    from anaconda_harness import investigations

    repo, profile = project
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="Conferir um desconto",
                                 contract="Manter o total", budgets={"analyzed_bytes": 512})
    options = ["--repo", str(repo), "--case-id", case["id"], "--ledger-dir", str(profile), "--authorized"]
    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt
        patch.setattr(investigations, "link_audit", interrupt)
        assert cli.main(["--analyze", *options]) == 130
    state = investigations.resume(profile, repo, case["id"])
    audit_id, = state["unlinked_audits"]
    assert not state["audits"]
    assert state["budget_status"]["analyzed_bytes"]["known"] > 0
    dossier = tmp_path / "interrompido.md"
    assert cli.main(["caso-exportar", str(dossier), *options]) == 0, capsys.readouterr().err
    content = dossier.read_text(encoding="utf-8")
    assert "vínculo pendente" in content and "## Escopo e cobertura" in content
    assert cli.main(["caso-retomar", *options]) == 0
    restored = investigations.resume(profile, repo, case["id"])
    assert [audit["audit_id"] for audit in restored["audits"]] == [audit_id]
    assert not restored["unlinked_audits"] and restored["budget_status"] == state["budget_status"]


def test_case_export_requires_reciprocal_association_before_including_a_provider_receipt(project, tmp_path):
    from anaconda_harness import investigations
    from anaconda_harness.ledger import audit_attempt, save

    repo, profile = project
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="Conferir total", contract="c")
    with pytest.raises(RuntimeError, match="fixture"):
        with audit_attempt(profile, selection_id="separate", commit=case["commit"], provider="fixture",
                           model="modeloDeOutroCaso", started_at=case["created_at"], execution={}) as foreign_id:
            raise RuntimeError("fixture")
    save(profile, {"repository": str(repo), "scope": "src", "commit": case["commit"], "policy": case["policy"],
                   "model": "local", "findings": [], "investigation_id": case["id"], "attempt_id": foreign_id})
    destination = tmp_path / "caso.md"
    assert cli.main(["caso-exportar", str(destination), "--repo", str(repo), "--case-id", case["id"],
                     "--ledger-dir", str(profile)]) == 0
    content = destination.read_text(encoding="utf-8")
    assert "modeloDeOutroCaso" not in content and "sem vínculo comprovado" in content
