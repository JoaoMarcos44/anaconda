"""Exercise a whole investigation through the public CLI with synthetic data."""
from __future__ import annotations

import hashlib
import io
import json
import re
import socket
import subprocess
import sys

from anaconda_harness import claude_code, cli
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError
from anaconda_harness.snapshot import _environment, _git_executable


def test_case_survives_interruption_review_and_documented_fix(tmp_path, capsys, monkeypatch):
    """Imported before/after receipts are synthetic and never run the target."""
    repo, profile = tmp_path / "repo", tmp_path / "ledger"
    before_source = "from .helper import adjustment\n\ndef calculate(value):\n    return adjustment(value) + 2\n"
    before_commit = fixture_repository(repo, {
        "src/calculo.py": before_source,
        "src/helper.py": "def adjustment(value):\n    return value\n",
        "pyproject.toml": "[project]\nname = 'synthetic-calculation'\n",
    }, "before")

    def no_network(*args, **kwargs):
        raise AssertionError("A synthetic CLI test attempted a network connection")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)

    def run(*args, expected=0):
        code = cli.main([str(arg) for arg in args])
        captured = capsys.readouterr()
        assert code == expected, f"exit={code}; stderr={captured.err}; stdout={captured.out}"
        return captured.out, captured.err

    def json_file(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    repo_options = ["--repo", repo, "--ledger-dir", profile]
    creation = json_file("case.json", {"hypothesis": "O cálculo soma uma unidade a mais.",
                                       "contract": "O cálculo acrescenta uma unidade.",
                                       "budgets": {"attempts": 3}})
    created, _ = run("caso-criar", creation, *repo_options, "--scope", "src", "--authorized")
    case_id = re.search(r"investigation_[0-9a-f]{32}", created).group()
    selection = json_file("selection.json", {"request_id": "selection-1", "event": {"type": "set", "fields": {
        "targets": ["src/calculo.py"], "configs": ["pyproject.toml"], "next_action": "Conferir o cálculo"}}})
    run("caso-evento", selection, *repo_options, "--case-id", case_id)

    review_options = [*repo_options, "--case-id", case_id, "--authorized", "--provider", "claude-code",
                      "--model", "fixture-model"]
    planned, _ = run(*review_options, "--plan")
    plan = json.loads(planned)
    assert {"src/calculo.py", "src/helper.py", "pyproject.toml"} <= set(plan["selected"])
    assert plan["investigation_focus"] == {"hypothesis": "O cálculo soma uma unidade a mais.",
                                           "contract": "O cálculo acrescenta uma unidade."}

    answer = {"summary": "Uma diferença no cálculo requer revisão.", "limitations": ["Fixture sintética."],
              "findings": [{"path": "src/calculo.py", "line": 4, "quote": "    return adjustment(value) + 2",
                            "observation": "O cálculo pode acrescentar uma unidade a mais.",
                            "recommendation": "Compare com o contrato.", "references": [
                                {"role": "definition", "path": "src/calculo.py", "line": 3,
                                 "quote": "def calculate(value):"},
                                {"role": "context", "path": "src/helper.py", "line": 2,
                                 "quote": "    return value"},
                            ]}]}
    interrupted = ProviderError("interrupted", "Interrupção sintética do adaptador.")
    interrupted.execution.update(provider_calls=1, elapsed_ms=1)
    replies = iter([interrupted, Reply(json.dumps(answer), {"input_tokens": 30, "output_tokens": 10},
                                     {"reported_model": "fixture-model", "provider_calls": 1})])
    calls = []

    def synthetic_review(selected, model, **kwargs):
        calls.append((set(selected), model, kwargs["case_focus"]))
        reply = next(replies)
        if isinstance(reply, ProviderError):
            raise reply
        return reply

    monkeypatch.setattr(claude_code, "review", synthetic_review)
    run(*review_options, expected=1)
    attempts_text, _ = run("--attempts", "--ledger-dir", profile)
    first_attempt, = json.loads(attempts_text)["attempts"]
    assert first_attempt["state"] == "interrupted" and first_attempt["audit_id"] is None
    history, _ = run("historico", *repo_options)
    assert "Nenhuma auditoria" in history

    pause = json_file("pause.json", {"request_id": "pause-1", "event": {"type": "pause",
        "stop_reason": "Interrupção sintética", "next_action": "Retomar revisão"}})
    run("caso-evento", pause, *repo_options, "--case-id", case_id)
    monkeypatch.setattr(sys, "stdin", io.StringIO("/caso\n/sair\n"))
    reopened, _ = run("--console", *repo_options, "--case-id", case_id)
    assert case_id in reopened and "paused" in reopened and "Retomar revisão" in reopened
    run("caso-retomar", *repo_options, "--case-id", case_id)

    audited, _ = run(*review_options)
    report = json.loads(audited)
    audit_id = report["audit_id"]
    finding = report["findings"][0]
    assert report["investigation_id"] == case_id and report["commit"] == before_commit
    assert len(finding["references"]) == 2 and len(calls) == 2
    assert {"src/calculo.py", "src/helper.py", "pyproject.toml"} <= calls[1][0]
    restored, _ = run("caso", *repo_options, "--case-id", case_id)
    assert "submitted" in restored and "src/helper.py" in restored and "pyproject.toml" in restored
    run("--transition", finding["finding_id"], "--to", "UNDER_REVIEW", "--note", "Decisão sintética de revisão",
        "--ledger-dir", profile)

    (repo / "src/calculo.py").write_text(before_source.replace("+ 2", "+ 1"), encoding="utf-8")
    git_base = [_git_executable(), "-C", str(repo)]
    git_env = _environment()
    subprocess.run([*git_base, "add", "--", "src/calculo.py"], env=git_env, check=True, capture_output=True, timeout=30)
    subprocess.run([*git_base, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "after"],
                   env=git_env, check=True, capture_output=True, timeout=30)
    after_commit = subprocess.check_output([*git_base, "rev-parse", "HEAD"], env=git_env, text=True, timeout=30).strip()
    assert after_commit != before_commit

    receipt = {"status": "not_run", "reason": "Fixture sintética: o código não foi executado.",
               "comparison": {"case_sha256": hashlib.sha256(b"synthetic-input-2").hexdigest(),
                              "before": {"status": "not_run", "reason": "Antes: resultado declarado 4.",
                                         "commit": before_commit},
                              "after": {"status": "not_run", "reason": "Depois: resultado declarado 3.",
                                        "commit": after_commit}}}
    evidence = json_file("evidence.json", {"audit_id": audit_id, "commit": before_commit, "records": [{
        "id": "contrary-1", "finding_id": finding["finding_id"], "kind": "reviewer_note",
        "relation": "contradicts", "source": "contrato sintético independente",
        "text": "Evidência contrária declarada para revisão humana.", "receipt": receipt}]})
    graph_text, _ = run("--claims", audit_id, "--evidence-file", evidence, "--ledger-dir", profile)
    graph = json.loads(graph_text)
    assert any(edge["relation"] == "contradicts" for edge in graph["edges"])
    rebase = json_file("rebase.json", {"request_id": "rebase-1", "event": {"type": "rebase", "authorized": True}})
    run("caso-evento", rebase, *repo_options, "--case-id", case_id)

    output = tmp_path / "investigation.md"
    run("caso-exportar", output, *repo_options, "--case-id", case_id)
    exported = output.read_text(encoding="utf-8").replace("\\_", "_").replace("\\:", ":")
    for expected in (case_id, audit_id, first_attempt["attempt_id"], "Decisão sintética de revisão",
                     "Evidência contrária declarada", "Antes: resultado declarado 4", "Depois: resultado declarado 3"):
        assert expected in exported
    assert before_commit in exported and after_commit in exported

    saved_text, _ = run("--report", audit_id, "--ledger-dir", profile)
    saved = json.loads(saved_text)
    assert saved["investigation_id"] == case_id and saved["findings"][0]["references"] == finding["references"]
    markdown, _ = run("--report", audit_id, "--format", "markdown", "--ledger-dir", profile)
    markdown = markdown.replace("\\_", "_")
    assert case_id in markdown and "Evidência contrária declarada" in markdown
    assert "Decisão sintética de revisão" in markdown and after_commit in markdown
