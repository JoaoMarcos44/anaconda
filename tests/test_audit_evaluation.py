"""Evaluate ordinary, sealed audits of inert multi-file Git revisions."""
from contextlib import closing
import hashlib
import json
import sqlite3
import subprocess
from copy import deepcopy

import pytest

from review_ledger.models import LedgerError

from anaconda_harness import claude_code, cli, experiment
from anaconda_harness.ledger import _store, audit_attempt, recent_attempts
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError


MODEL = "claude-fixture"


def invoke_fixture(repo, capsys):
    assert experiment.main(["audit-fixture", "--output", str(repo)]) == 0
    return json.loads(capsys.readouterr().out)


def checkout(repo, commit):
    subprocess.run(["git", "-C", str(repo), "checkout", "--quiet", "--detach", commit],
                   check=True, capture_output=True)


def judgment(**changes):
    value = {"origin": "synthetic", "cause": "correct", "impact": "correct",
             "correction": "adequate", "false_positive": False, "helped": True,
             "context": "sufficient"}
    return {**value, **changes}


def test_audit_prompt_reuses_the_sources_when_investigation_focus_changes():
    files = {"src/total.py": "def total():\n    return 'ação 🌱'\n",
             "src/taxas.py": "limite = 2\n"}
    focus = {"hypothesis": "O cálculo ignora o limite.", "contract": "Preservar o texto literal."}
    stable = claude_code.audit_prompt(files)
    serialized = stable.split("Source files follow.\n", 1)[1]
    assert json.loads(serialized) == files
    assert len(serialized.encode("utf-8")) < len(json.dumps(files, ensure_ascii=False).encode("utf-8"))

    for question in (focus, {**focus, "hypothesis": "O limite é aplicado duas vezes."}):
        prompt = claude_code.audit_prompt(files, skill="evidence-review", case_focus=question)
        assert prompt.startswith(stable + "\n")
        assert "Operator-selected review focus" in prompt[len(stable):]
        serialized = prompt.rsplit("(a verificar): ", 1)[1]
        assert json.loads(serialized) == question
        assert len(serialized.encode("utf-8")) < len(json.dumps(question, ensure_ascii=False).encode("utf-8"))


def test_fixture_is_reproducible_and_contains_distinct_multifile_revisions(tmp_path, capsys):
    first = invoke_fixture(tmp_path / "first", capsys)
    second = invoke_fixture(tmp_path / "second", capsys)
    assert first == second
    cases = first["cases"]
    assert [x["case_id"] for x in cases] == ["discount_bug", "discount_fixed", "discount_control"]
    assert len({x["commit"] for x in cases}) == 3
    for case in cases:
        assert case["scope"] == "src"
        checkout(tmp_path / "first", case["commit"])
        assert sorted(p.name for p in (tmp_path / "first" / "src").glob("*.py")) == ["discount.py", "total.py"]
    assert experiment.main(["audit-fixture", "--output", str(tmp_path / "first")]) == 1


def test_normal_audit_and_structured_judgment_keep_semantics_separate(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    manifest = invoke_fixture(repo, capsys)
    captured, records = [], []

    def fake_complete(prompt, model, **kwargs):
        assert model == MODEL
        assert prompt.startswith("Return only a JSON object matching this schema")
        files = json.loads(prompt.split("Source files follow.\n", 1)[1])
        captured.append(dict(files))
        path = "src/total.py"
        lines = files[path].splitlines()
        index = next(i for i, line in enumerate(lines) if "return subtotal" in line)
        finding = {"path": path, "line": index + 1, "quote": lines[index].strip(),
                   "observation": "Causa errada: o desconto sempre arredonda para zero.",
                   "recommendation": "Arredondar o total."}
        findings = [] if "return subtotal - amount" in files[path] else [finding]
        answer = {"summary": "Resposta sintética.", "findings": findings, "limitations": []}
        text = json.dumps(answer, ensure_ascii=False)
        captured.append(text)
        return Reply(text, {"input_tokens": 40, "output_tokens": 12},
                     {"reported_model": model, "elapsed_ms": 23})

    monkeypatch.setattr(claude_code, "complete", fake_complete)
    for case in manifest["cases"]:
        checkout(repo, case["commit"])
        output = []
        args = ["--repo", str(repo), "--scope", case["scope"], "--authorized", "--ledger-dir", str(profile),
                "--provider", "claude-code", "--model", MODEL]
        assert cli.main(args, on_json=output.append) == 0
        report, = output
        assert set(captured[-2]) == {"src/total.py", "src/discount.py"}
        assert "discount_bug" not in json.dumps(captured[-2])
        assert report["evidence_check"] == "literal_source_line"
        assert report["provider_execution"]["response_sha256"] == hashlib.sha256(captured[-1].encode()).hexdigest()
        label = (judgment(cause="not_applicable", impact="not_applicable", correction="not_applicable", decision="correct")
                 if case["case_id"] == "discount_fixed" else
                 judgment(cause="incorrect", correction="inadequate", false_positive=case["case_id"] == "discount_control"))
        records.append({"case_id": case["case_id"], "audit_id": report["audit_id"],
                        "response_sha256": report["provider_execution"]["response_sha256"], "judgment": label})

    def refused(*args, **kwargs):
        raise ProviderError("provider_refusal", "refused")

    monkeypatch.setattr(claude_code, "complete", refused)
    assert cli.main(args) == 1
    refusal = next(row for row in recent_attempts(profile) if row["state"] == "refused")
    records.append({"case_id": "discount_control", "attempt_id": refusal["attempt_id"]})
    path = tmp_path / "evaluations.json"
    path.write_text(json.dumps({"version": 1, "records": records}), encoding="utf-8")
    capsys.readouterr()
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    wrong = result["records"][0]
    assert wrong["semantic_approval"] is False
    assert wrong["judgment"]["cause"] == "incorrect"
    assert wrong["response_sha256"] == records[0]["response_sha256"]
    assert result["summary"]["by_origin"]["synthetic"]["cause"]["incorrect"] == 2
    assert result["summary"]["by_origin"]["synthetic"]["decision"]["correct"] == 1
    assert result["records"][1]["semantic_approval"] is None
    assert result["summary"]["by_origin"]["synthetic"]["false_positive"]["yes"] == 1
    assert result["summary"]["by_origin"]["human"]["count"] == 0
    assert result["summary"]["states"]["refused"] == 1
    assert result["summary"]["categories"]["safety_refusal"] == 1
    assert result["summary"]["inconclusive"] == 1
    assert result["summary"]["unjudged"] == 0
    assert result["summary"]["usage"]["input_tokens"] == {"observed_sum": 120, "reported": 3, "total": None}
    assert result["records"][-1]["category"] == "safety_refusal"

    mixed = deepcopy(records)
    del mixed[0]["judgment"]
    with pytest.raises(ProviderError, match="stop synthetic attempt"):
        with audit_attempt(profile, selection_id="a" * 64, commit=manifest["cases"][-1]["commit"],
                           provider="claude-code-cli", model=MODEL, started_at="2026-01-01T00:00:00+00:00",
                           execution={}) as attempt_id:
            mixed.append({"case_id": "discount_control", "attempt_id": attempt_id})
            path.write_text(json.dumps({"version": 1, "records": mixed}), encoding="utf-8")
            assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 0
            summary = json.loads(capsys.readouterr().out)["summary"]
            assert summary["unjudged"] == 1
            assert summary["states"] == {"completed": 3, "refused": 1, "started": 1}
            raise ProviderError("interrupted", "stop synthetic attempt")

    altered = deepcopy(records)
    altered[0]["response_sha256"] = "0" * 64
    path.write_text(json.dumps({"version": 1, "records": altered}), encoding="utf-8")
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 1
    altered = deepcopy(records)
    altered[0]["case_id"] = "discount_fixed"
    path.write_text(json.dumps({"version": 1, "records": altered}), encoding="utf-8")
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 1


def test_missing_fields_duplicate_trials_and_unverified_hash_are_rejected(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    case = invoke_fixture(repo, capsys)["cases"][0]
    checkout(repo, case["commit"])
    text = json.dumps({"summary": "sintético", "findings": [], "limitations": []})
    monkeypatch.setattr(claude_code, "complete", lambda prompt, model, **kw:
                        Reply(text, None, {"reported_model": model}))
    reports = []
    assert cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
                     "--provider", "claude-code", "--model", MODEL], on_json=reports.append) == 0
    report, = reports
    entry = {"case_id": case["case_id"], "audit_id": report["audit_id"],
             "response_sha256": report["provider_execution"]["response_sha256"], "judgment": judgment()}
    path = tmp_path / "eval.json"
    for records in ([entry, entry], [{**entry, "judgment": {"origin": "human"}}],
                    [{**entry, "response_sha256": "bogus"}]):
        path.write_text(json.dumps({"version": 1, "records": records}), encoding="utf-8")
        assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 1
    path.write_text(json.dumps({"version": 1, "records": [entry]}), encoding="utf-8")
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 0
    capsys.readouterr()
    with closing(sqlite3.connect(_store(profile).path)) as conn, conn:
        raw, = conn.execute("SELECT data_json FROM anaconda_provider_receipts WHERE receipt_id=?",
                            (report["attempt_id"],)).fetchone()
        receipt = json.loads(raw)
        receipt["provider_execution"]["response_sha256"] = "0" * 64
        conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?",
                     (json.dumps(receipt), report["attempt_id"]))
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 1
    assert "integridade" in capsys.readouterr().err.lower()


def test_unknown_label_is_not_an_approval():
    from anaconda_harness.audit_evaluation import semantic_approval

    assert semantic_approval(judgment(cause="unknown")) is None
    assert semantic_approval(judgment(context="insufficient")) is None
    assert semantic_approval(judgment()) is True
    assert semantic_approval(judgment(cause="incorrect")) is False


def test_explicit_labels_distinguish_humans_and_incomplete_context(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    case = invoke_fixture(repo, capsys)["cases"][0]
    checkout(repo, case["commit"])
    finding = {"path": "src/total.py", "line": 7, "quote": "return subtotal + amount",
               "observation": "O acréscimo aumenta o total.", "recommendation": "Subtrair o desconto."}
    text = json.dumps({"summary": "sintético", "findings": [finding], "limitations": []})
    monkeypatch.setattr(claude_code, "complete", lambda prompt, model, **kw:
                        Reply(text, None, {"reported_model": model}))
    reports = []
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--provider", "claude-code", "--model", MODEL]
    assert cli.main(args, on_json=reports.append) == 0
    assert cli.main(args, on_json=reports.append) == 0
    labels = [judgment(origin="human", context="insufficient", reviewer="synthetic-test-reviewer",
                       notes="Simulated reviewer record"), judgment(origin="synthetic")]
    records = [{"case_id": case["case_id"], "audit_id": report["audit_id"],
                "response_sha256": report["provider_execution"]["response_sha256"], "judgment": label}
               for report, label in zip(reports, labels)]
    path = tmp_path / "eval.json"
    path.write_text(json.dumps({"version": 1, "records": records}), encoding="utf-8")
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["summary"]["by_origin"]["human"]["count"] == 1
    assert result["summary"]["by_origin"]["synthetic"]["count"] == 1
    assert result["records"][0]["judgment"] == {"decision": "unknown", **labels[0]}
    assert result["records"][0]["semantic_approval"] is None
    assert result["records"][0]["inconclusive"] is True
    assert result["summary"]["inconclusive"] == 1


def test_missing_fixture_file_forces_inconclusive_even_if_judged_sufficient(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    case = invoke_fixture(repo, capsys)["cases"][0]
    checkout(repo, case["commit"])
    source = (repo / "src" / "total.py").read_text(encoding="utf-8")
    budget = len(claude_code.audit_prompt({"src/total.py": source}).encode("utf-8"))
    text = json.dumps({"summary": "sintético", "findings": [], "limitations": []})
    monkeypatch.setattr(claude_code, "complete", lambda prompt, model, **kw:
                        Reply(text, None, {"reported_model": model}))
    reports = []
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--provider", "claude-code", "--model", MODEL, "--budget-tokens", str(budget)]
    assert cli.main(args, on_json=reports.append) == 0
    report, = reports
    assert len(report["coverage"]["submitted"]) == 1
    label = judgment(cause="not_applicable", impact="not_applicable", correction="not_applicable", decision="correct")
    entry = {"case_id": case["case_id"], "audit_id": report["audit_id"],
             "response_sha256": report["provider_execution"]["response_sha256"], "judgment": label}
    path = tmp_path / "eval.json"
    path.write_text(json.dumps({"version": 1, "records": [entry]}), encoding="utf-8")
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    record, = result["records"]
    assert record["inconclusive"] is True
    assert "incomplete_context" in record["inconclusive_reasons"]
    assert result["summary"]["inconclusive_reasons"]["incomplete_context"] == 1
    assert record["semantic_approval"] is None


def test_failed_attempt_with_response_requires_its_recorded_hash(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    case = invoke_fixture(repo, capsys)["cases"][0]
    checkout(repo, case["commit"])
    text = "resposta sintética fora do JSON"
    monkeypatch.setattr(claude_code, "complete", lambda prompt, model, **kw:
                        Reply(text, {"input_tokens": 4}, {"reported_model": model}))
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--provider", "claude-code", "--model", MODEL]
    assert cli.main(args) == 1
    attempt, = recent_attempts(profile)
    assert attempt["state"] == "failed"
    response_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert attempt["provider_execution"]["response_sha256"] == response_hash
    entry = {"case_id": case["case_id"], "attempt_id": attempt["attempt_id"]}
    path = tmp_path / "eval.json"
    path.write_text(json.dumps({"version": 1, "records": [entry]}), encoding="utf-8")
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 1
    entry["response_sha256"] = response_hash
    path.write_text(json.dumps({"version": 1, "records": [entry]}), encoding="utf-8")
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", str(path)]) == 0
    row, = json.loads(capsys.readouterr().out)["records"]
    assert row["category"] == "incomplete_response"
    assert row["inconclusive"] is True and row["semantic_approval"] is None


def test_cli_reports_ledger_errors_without_a_traceback(tmp_path, monkeypatch, capsys):
    def inaccessible(*args):
        raise LedgerError("storage_error", "perfil indisponível")

    monkeypatch.setattr(experiment, "evaluate_audits", inaccessible)
    assert experiment.main(["audit-evaluate", "--profile", str(tmp_path), "--input", "entrada.json"]) == 1
    assert "perfil indisponível" in capsys.readouterr().err
