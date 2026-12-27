"""Local RSI commands must work without starting a provider or applying a patch."""
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, i18n, ledger, profile_cli, rsi, rsi_cli
from anaconda_harness.provenance import Reply
from tests.test_rsi import ab, args_cycle, call, environment, git
from tests.test_rsi_focus import planning


@pytest.mark.parametrize("seal,verify", [("seal", "verify"), ("selar", "verificar")])
def test_prepare_and_check_a_dataset_without_a_profile(tmp_path, monkeypatch, capsys, seal, verify):
    dev = tmp_path / "São João #1"
    dev.mkdir()
    sample = dev / "private-case.txt"
    sample.write_bytes(b"not in the output")
    monkeypatch.setattr(profile_cli, "unlocked", Mock(side_effect=AssertionError("unexpected profile")))
    args = ["--dev-set", str(dev), "--format", "json"]
    assert cli.main(["rsi", seal, *args]) == 0
    manifest = dev / rsi.MANIFEST
    original = manifest.read_bytes()
    digest = sha256(original).hexdigest()
    assert json.loads(capsys.readouterr().out) == {"status": "sealed", "manifest_sha256": digest}
    assert cli.main(["rsi", verify, *args]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "verified", "manifest_sha256": digest}
    sample.write_bytes(b"updated")
    for command in (verify, seal):
        assert cli.main(["rsi", command, *args]) == 1
        output = capsys.readouterr()
        assert json.loads(output.out)["status"] == "invalid"
        assert not output.err and sample.name not in output.out
        assert manifest.read_bytes() == original
    assert cli.main(["rsi", seal, *args, "--substituir"]) == 0
    different = json.loads(capsys.readouterr().out)["manifest_sha256"]
    assert different != digest and different == rsi.verify_seal(dev)


@pytest.mark.parametrize("action", ["seal", "verify"])
def test_dataset_command_checks_overlap_before_writing(planning, capsys, action):
    repo, profile, prepare, _ = planning
    (repo / "file").write_bytes(b"sample")
    assert rsi.main_cli([action, "--repo", str(repo), "--dev-set", str(repo)]) == 1
    assert "separado" in capsys.readouterr().err
    assert not (repo / rsi.MANIFEST).exists() and not profile.exists()
    prepare.assert_not_called()


@pytest.mark.parametrize("language", ["en", "pt"])
def test_machine_preview_pins_the_dataset_and_reports_affordable_cycles(planning, capsys, language):
    repo, profile, prepare, plan = planning
    dev = repo.parent / "dataset"
    dev.mkdir()
    case = dev / "anonymous.py"
    case.write_bytes(b"x = 1")
    rsi.seal_dataset(dev)
    digest = rsi.verify_seal(dev)
    args = ["rsi", "cycle", "--preview", "--authorized", "--format", "json", "--repo", str(repo),
            "--ledger-dir", str(profile), "--scope", "pkg", "--dev-set", str(dev), "--manifest-sha256", digest,
            "--max-tokens", "250", "--max-output", "2", "--usd-per-mtok", "1000", "--max-cost", "0.25"]
    with i18n.using(language):
        assert cli.main(args) == 0
        output = capsys.readouterr()
        assert not output.err and plan.prompt not in output.out and case.name not in output.out
        data = json.loads(output.out)
        assert data["status"] == "preview" and data["commit"] == plan.commit
        assert data["manifest_sha256"] == digest and data["allow_send"] is False
        assert data["targets"] == list(plan.targets) and data["neighbors"] == list(plan.neighbors)
        assert data["reservation"] == {"tokens": 125, "input_tokens": 123, "max_output_tokens": 2, "cost_usd": 0.125}
        assert data["projection"] == {"cycles": 2, "tokens": 250, "cost_usd": 0.25,
                                      "limits": ["max_tokens_previsto", "max_custo_previsto"]}
        case.write_bytes(b"x = 2")
        rsi.seal_dataset(dev)
        assert cli.main(args) == 1
        assert json.loads(capsys.readouterr().out)["status"] == "invalid"
    assert prepare.call_count == 1 and not profile.exists()
    rsi.execute_cycle.assert_not_called()
    rsi.implementation.send.assert_not_called()


def test_an_unaffordable_first_request_stops_before_confirmation_or_measurement(planning, capsys):
    repo, profile, _, _ = planning
    dev = repo.parent / "dev"
    dev.mkdir()
    (dev / "data").write_bytes(b"trial")
    rsi.seal_dataset(dev)
    args = ["cycle", "--authorized", "--repo", str(repo), "--scope", "pkg", "--dev-set", str(dev),
            "--ledger-dir", str(profile), "--max-tokens", "124", "--max-output", "2"]
    assert rsi.main_cli(args) == 0
    output = capsys.readouterr().out
    assert "No proposal fits" in output and "max_tokens_previsto" in output
    assert not profile.exists()
    rsi.execute_cycle.assert_not_called()
    rsi.implementation.send.assert_not_called()
    rsi.record.assert_not_called()


@pytest.mark.parametrize("flags", [["--format", "json"], ["--preview", "--manifest-sha256", "a" * 64]])
def test_invalid_cycle_options_stop_before_unlocking(tmp_path, monkeypatch, flags):
    monkeypatch.setattr(profile_cli, "unlocked", Mock(side_effect=AssertionError("unexpected profile")))
    assert rsi.main_cli(["cycle", "--repo", str(tmp_path), "--scope", ".", *flags]) == 2


def test_status_selects_one_run_but_verifies_every_entry_once(tmp_path, monkeypatch, capsys):
    args = ["rsi", "status", "--ledger-dir", str(tmp_path), "--format", "json"]
    rsi.record(tmp_path, "inicio", {"orcamento": rsi.Budget(20, 100, 1, 30).to_record()})
    rsi.record(tmp_path, "base", {"commit": "a" * 40, "suite": ["hidden-suite"]})
    for i in range(12):
        rsi.record(tmp_path, "ciclo", {"patch_id": f"patch_{i:032x}", "estado": "REJEITADO", "tokens": 3,
                                      "motivos": ["hidden-motive"]})
    checkpoint = rsi.record(tmp_path, "abortado", {"ciclos": 12, "tokens": 41, "custo_usd": 0.17,
                                                   "erro": "ValueError"})
    rsi.record(tmp_path, "inicio", {})
    tip = rsi.record(tmp_path, "base", {"commit": "b" * 40})
    opened = Mock(wraps=rsi.journal_stream)
    monkeypatch.setattr(rsi, "journal_stream", opened)
    assert cli.main([*args, "--run", "0", "--limit", "2", "--checkpoint", f"14:{checkpoint}"]) == 0
    output = capsys.readouterr()
    assert not output.err and "hidden" not in output.out and opened.call_count == 1
    data = json.loads(output.out)
    assert data["last_sha256"] == tip and data["total"] == 17
    run = data["run"]
    assert run["start_seq"] == 0 and run["commit"] == "a" * 40 and run["state"] == "aborted"
    assert run["cycles"] == run["rejected"] == 12 and run["tokens"] == 41 and run["cost_usd"] == 0.17
    assert [row["seq"] for row in run["recent"]] == [12, 13]
    assert cli.main([*args, "--execucao", "ultima"]) == 0
    latest = json.loads(capsys.readouterr().out)["run"]
    assert latest["state"] == "incomplete" and latest["tokens"] is None and latest["recent"] == []
    assert latest["start_seq"] == 15 and latest["commit"] == "b" * 40
    assert cli.main([*args, "--run", "1"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "not_found"
    assert cli.main([*args, "--limit", "1"]) == 0
    assert len(json.loads(capsys.readouterr().out)["recent"]) == 1
    path = rsi.journal_path(tmp_path)
    path.write_bytes(path.read_bytes().replace(tip.encode(), b"0" * 64))
    assert cli.main([*args, "--run", "0", "--checkpoint", f"14:{checkpoint}"]) == 1
    failed = json.loads(capsys.readouterr().out)
    assert failed["status"] == "invalid" and "run" not in failed and "recent" not in failed


def test_checkpoint_detects_a_missing_tail_or_another_digest(tmp_path, capsys):
    args = ["status", "--ledger-dir", str(tmp_path), "--format", "json"]
    rsi.record(tmp_path, "inicio", {})
    path = rsi.journal_path(tmp_path)
    prefix = path.read_bytes()
    last = rsi.record(tmp_path, "fim", {"ciclos": 0})
    path.write_bytes(prefix)
    for seq in (0, 1):
        assert rsi.main_cli([*args, "--checkpoint", f"{seq}:{last}"]) == 1
        failure = json.loads(capsys.readouterr().out)
        assert failure["status"] == "checkpoint_mismatch" and "recent" not in failure
    assert path.read_bytes() == prefix


@pytest.mark.parametrize("option,value", [
    ("--limit", "0"), ("--limite", "101"), ("--limit", "NaN"), ("--run", "-1"),
    ("--execucao", "last"), ("--checkpoint", "0:" + "x" * 64), ("--checkpoint", "1"),
    ("--checkpoint", ":" + "a" * 64), ("--manifest-sha256", "a" * 63),
])
def test_invalid_selectors_are_rejected_before_unlock(monkeypatch, option, value):
    monkeypatch.setattr(profile_cli, "unlocked", Mock(side_effect=AssertionError("unexpected profile")))
    with pytest.raises(SystemExit) as error:
        rsi.main_cli(["cycle" if option == "--manifest-sha256" else "status", option, value])
    assert error.value.code == 2


def test_pinned_execution_checks_the_hash_before_confirmation_and_still_requires_it(planning, monkeypatch, capsys):
    repo, profile, prepare, _ = planning
    dev = repo.parent / "dev"
    dev.mkdir()
    (dev / "sample").write_bytes(b"sample")
    rsi.seal_dataset(dev)
    digest = rsi.verify_seal(dev)
    confirm = Mock(return_value="")
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", confirm)
    args = ["cycle", "--authorized", "--repo", str(repo), "--scope", "pkg", "--dev-set", str(dev),
            "--ledger-dir", str(profile), "--manifest-sha256"]
    assert rsi.main_cli([*args, "0" * 64]) == 1
    assert capsys.readouterr().err
    prepare.assert_not_called()
    confirm.assert_not_called()
    assert rsi.main_cli([*args, digest.upper()]) == 1
    assert digest in capsys.readouterr().out
    confirm.assert_called_once()
    rsi.implementation.send.assert_not_called()
    rsi.execute_cycle.assert_not_called()
    assert not profile.exists()


def test_preview_redacts_sensitive_paths_and_separates_existing_tests(planning, capsys):
    repo, profile, _, plan = planning
    plan.targets = ("pkg/worker.py", "tests/test_worker.py")
    plan.neighbors = ("pkg/person@example.org.py",)
    assert rsi.main_cli(["cycle", "--preview", "--format", "json", "--repo", str(repo),
                         "--scope", ".", "--ledger-dir", str(profile)]) == 0
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["targets"] == ["pkg/worker.py"] and data["tests"] == ["tests/test_worker.py"]
    assert "person@example.org" not in output and data["neighbors"] == ["[caminho oculto]"]
    assert not profile.exists()


@pytest.mark.parametrize("mode", ["verify", "preview", "authorized"])
def test_all_dataset_entry_points_reject_a_junction_root(planning, monkeypatch, capsys, mode):
    repo, profile, prepare, _ = planning
    dev = repo.parent / "dev"
    dev.mkdir()
    (dev / "sample").write_bytes(b"data")
    rsi.seal_dataset(dev)
    is_junction = Path.is_junction
    monkeypatch.setattr(Path, "is_junction", lambda path: path == dev or is_junction(path))
    options = ["verify"] if mode == "verify" else [
        "cycle", "--" + mode, "--scope", ".", "--ledger-dir", str(profile),
    ]
    assert rsi.main_cli([*options, "--repo", str(repo), "--dev-set", str(dev)]) == 1
    assert "junções" in capsys.readouterr().err
    prepare.assert_not_called()
    rsi.implementation.send.assert_not_called()
    assert not profile.exists()


def test_empty_run_query_and_checkpoint_are_read_only(tmp_path, capsys):
    profile = tmp_path / "new"
    args = ["status", "--ledger-dir", str(profile), "--run", "latest", "--format", "json"]
    assert rsi.main_cli(args) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "not_found"
    assert rsi.main_cli([*args, "--checkpoint", "0:" + "0" * 64]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "checkpoint_mismatch"
    assert not profile.exists()


def test_default_status_output_keeps_json_strict_for_old_untyped_fields(tmp_path, capsys):
    rsi.record(tmp_path, "ciclo", {"estado": float("nan"), "patch_id": {"unexpected": "hidden"}})
    assert rsi.main_cli(["status", "--ledger-dir", str(tmp_path), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out, parse_constant=pytest.fail)
    assert data["recent"] == [{"seq": 0, "tipo": "ciclo", "patch_id": "", "detalhe": ""}]


@pytest.mark.parametrize("language", ["pt", "en"])
def test_text_summary_distinguishes_missing_entries_from_truncation(tmp_path, capsys, language):
    args = ["status", "--ledger-dir", str(tmp_path), "--run", "latest", "--limit", "1"]
    rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "abortado", {"erro": "OSError", "ciclos": 1, "tokens": 45})
    with i18n.using(language):
        assert rsi.main_cli(args) == 0
        text = capsys.readouterr().out
        assert "45 tokens" in text and "OSError" in text
        assert "--limit" not in text
        assert ("Registros de ciclo no diário" if language == "pt" else "Cycle entries in the journal") in text
        rsi.record(tmp_path, "inicio", {})
        rsi.record(tmp_path, "ciclo", {"estado": "REJEITADO", "tokens": 9})
        tip = rsi.record(tmp_path, "ciclo", {"estado": "VALIDADO", "tokens": 3, "custo_usd": 0.01,
                                             "patch_id": "patch_" + "a" * 32})
        assert rsi.main_cli([*args, "--checkpoint", "4:" + tip.upper()]) == 0
        text = capsys.readouterr().out
        assert "3 tokens" in text and "9 tokens" not in text and "--checkpoint 4:" + tip in text
        assert "/patches patch_" + "a" * 32 in text
        if language == "pt":
            assert "US$ 0,01" in text and "consumo final é desconhecido" in text and "--limite" in text
        else:
            assert "USD 0.01" in text and "Final usage is unknown" in text and "--limit" in text


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("validated", [True, False])
def test_text_report_only_suggests_inspection_of_validated_candidates(capsys, language, validated):
    base = rsi.Metrics(4, 0.8, 0.75, 1000, 0, 5)
    rejected = rsi.CycleResult("patch_" + "a" * 32, "REJEITADO", (rsi.SUITE_FAILED,), None)
    accepted = rsi.CycleResult("patch_" + "b" * 32, "VALIDADO", (), rsi.Metrics(5, 1, 0.8, 800, 0, 5))
    cycles = (rejected, accepted) if validated else (rejected,)
    with i18n.using(language):
        rsi_cli.show_report(rsi.Report(base, cycles, "max_ciclos", 123, 0.021))
    text = capsys.readouterr().out
    assert "123 tokens" in text and "4/5" in text and "max_ciclos" in text
    assert ("/patches " + accepted.patch_id in text) == validated
    assert ("/patches " + rejected.patch_id) not in text
    assert ("5/5" in text) == validated
    if language == "pt":
        assert "Métricas da base" in text and "precisão 0,75" in text and "US$ 0,021" in text
        assert ("Nenhum patch foi validado" in text) == (not validated)
    else:
        assert "Baseline metrics" in text and "precision 0.75" in text and "USD 0.021" in text
        assert ("No patch was validated" in text) == (not validated)


@pytest.mark.parametrize("language", ["pt", "en"])
def test_history_only_compares_a_candidate_with_the_same_baseline(tmp_path, capsys, language):
    base = rsi.Metrics(4, 0.8, 0.75, 1000, 0, 5).to_record()
    improved = rsi.Metrics(5, 1, 0.8, 800, 0, 5).to_record()
    rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "base", {"metricas": base})
    for recorded in [base, {**base, "bytes": 20}]:
        rsi.record(tmp_path, "ciclo", {"estado": "REJEITADO", "metricas_base": recorded,
                                        "metricas_candidato": improved})
    args = ["status", "--ledger-dir", str(tmp_path), "--run", "latest"]
    with i18n.using(language):
        assert rsi.main_cli(args) == 0
        text = capsys.readouterr().out
        assert text.count("REJEITADO") == 2 and "/patches" not in text
        assert text.count("-200 bytes") == 1
        assert ("Variação em relação à base" if language == "pt" else "Change from baseline") in text
        assert ("+5 p.p." if language == "pt" else "+5 pp") in text
        assert rsi.main_cli([*args, "--format", "json"]) == 0
        first, second = json.loads(capsys.readouterr().out)["run"]["recent"]
        assert first["delta"] == {"completos": 1, "recall_essencial": 0.2, "precisao": 0.05,
                                  "bytes": -200, "falhas": 0}
        assert second["delta"] is None


def test_legacy_metrics_keep_available_values_and_local_units(tmp_path, capsys):
    rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "base", {"metricas": {"casos": 8, "precisao": 0.125}})
    rsi.record(tmp_path, "ciclo", {"estado": "REJEITADO", "metricas_candidato": {"recall_essencial": 1e-9}})
    rsi.record(tmp_path, "fim", {"custo_usd": 0.004, "parada": "prazo"})
    with i18n.using("pt"):
        assert rsi.main_cli(["status", "--ledger-dir", str(tmp_path), "--run", "latest"]) == 0
    text = capsys.readouterr().out
    assert "Casos completos ?/8" in text and "precisão 0,125" in text
    assert "recall essencial 0,000000001" in text and "Consumo registrado: US$ 0,004" in text
    assert "Variação" not in text and "failures" not in text and "? bytes" not in text


def test_preview_review_and_verified_history_for_a_disposable_candidate(environment, monkeypatch):
    repo, dev, profile = environment
    base = git(repo, "rev-parse", "HEAD").strip()
    diff = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
            "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a + b\n+    return b + a\n")
    response = json.dumps({"patch": diff, "justificativa": "Fixture", "arquivos_tocados": ["calc.py"],
                           "testes_novos": [], "riscos": []})
    usage = {"input_tokens": 30, "output_tokens": 12, "cached_input_tokens": 0, "cache_creation_input_tokens": 0}
    send = Mock(return_value=Reply(response, usage, {"estimated_cost_usd": 0.007}))
    measured = []

    def evaluate(evaluator, worktree, dataset):
        assert worktree != repo and evaluator.is_file() and dataset == dev.resolve()
        changed = "return b + a" in (worktree / "calc.py").read_text(encoding="utf-8")
        measured.append(changed)
        return ab(6, 0.85, 0.5, 1000) if changed else ab(5, 0.8, 0.5, 1000)

    monkeypatch.setattr(rsi.implementation, "send", send)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    args = args_cycle(environment, "--target", "calc.py", "--max-output", "1000", "--max-cycles", "1")
    code, output, error, prompts = call([*args, "--preview", "--format", "json"])
    assert code == 0 and not error and not prompts and not measured
    send.assert_not_called()
    plan = json.loads(output)
    assert plan["targets"] == ["calc.py"] and plan["commit"] == base
    assert plan["manifest_sha256"] == rsi.verify_seal(dev) and not profile.exists()
    digest = sha256(diff.encode()).hexdigest()
    code, output, error, prompts = call([*args, "--authorized", "--manifest-sha256", plan["manifest_sha256"]],
                                        ["RSI", f"EXECUTAR {digest[:12]}"])
    assert code == 0 and not error and len(prompts) == 2 and diff in prompts[1] and digest in prompts[1]
    assert measured == [False, True] and "complete cases +1" in output
    send.assert_called_once()
    patch, = ledger.patches(profile)
    assert patch["estado"] == "VALIDADO" and "/patches " + patch["id"] in output
    assert git(repo, "rev-parse", "HEAD").strip() == base and git(repo, "status", "--porcelain") == ""
    assert git(repo, "worktree", "list").count("\n") == 1

    status = ["rsi", "status", "--ledger-dir", str(profile), "--format", "json"]
    code, output, error, _ = call(status)
    assert code == 0 and not error
    summary = json.loads(output)
    assert summary["total"] == 4
    code, output, error, _ = call([*status, "--run", "latest", "--checkpoint", "3:" + summary["last_sha256"]])
    assert code == 0 and not error and "return b + a" not in output
    run = json.loads(output)["run"]
    assert run["commit"] == base and run["manifest_sha256"] == plan["manifest_sha256"]
    assert run["state"] == "finished" and run["cycles"] == run["validated"] == 1
    assert run["tokens"] == 42 and run["cost_usd"] == 0.007
    cycle, = run["recent"]
    assert cycle["patch_id"] == patch["id"] and cycle["delta"]["completos"] == 1
