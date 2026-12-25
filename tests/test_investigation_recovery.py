"""Investigation accounting survives interruption without inventing remote usage."""
from __future__ import annotations

from pathlib import Path
import json
import socket
import subprocess
import sys

import pytest

from anaconda_harness import providers
from anaconda_harness import cli, codex, investigations
from anaconda_harness.ledger import audit_attempt, save
from anaconda_harness.locking import audit_lock
from anaconda_harness.policy import policy_for
from anaconda_harness.review import ProviderError
from anaconda_harness.snapshot import _environment


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", *args],
                          env=_environment(), check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("value = 1\n", encoding="utf-8")
    git(repo, "add", "src/a.py")
    git(repo, "commit", "-qm", "fixture")
    return repo, tmp_path / "profile"


def case_for(project):
    repo, profile = project
    return investigations.create(profile, repo, "src", authorized=True, hypothesis="h", contract="c",
        budgets={"attempts": 3, "provider_calls": 2, "total_tokens": 100, "prompt_bytes": 4096,
                 "analyzed_bytes": 1000, "elapsed_ms": 1000})


def local_report(project, case, **overrides):
    repo, profile = project
    data = {"repository": str(repo), "scope": "src", "commit": case["commit"], "model": "anaconda-ast/1",
            "provider": "local", "method": "static_ast", "policy": policy_for(profile, repo).as_dict(),
            "findings": [], "coverage": {"submitted": [], "source_bytes": 0, "scanned": ["src/a.py"],
                                          "analyzed_bytes": 10},
            "resource_usage": {"provider_calls": 0, "ast_parses": 1, "ast_cache_hits": 0}}
    data.update(overrides)
    return save(profile, data)


def test_abrupt_process_exit_preserves_unknown_usage_and_blocks_finite_budgets(project, tmp_path):
    repo, profile = project
    case = case_for(project)
    before = investigations.audit_context(profile, repo, case["id"])["budget_status"]
    assert before["provider_calls"]["remaining"] == 2 and before["total_tokens"]["remaining"] == 100
    code = """from pathlib import Path
import os, sys
from anaconda_harness.investigations import register_attempt
from anaconda_harness.ledger import audit_attempt
from anaconda_harness.locking import audit_lock
repo, profile, case_id, commit = sys.argv[1:]
with audit_lock(Path(profile)):
    with audit_attempt(Path(profile), selection_id='selection', commit=commit, provider='codex-exec',
                       model='fixture', started_at='2026-01-01T00:00:00+00:00', execution={}) as attempt:
        register_attempt(Path(profile), Path(repo), case_id, attempt, request_id=attempt)
        print(attempt, flush=True)
        os._exit(23)
"""
    env = _environment()
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONDONTWRITEBYTECODE="1",
               TEMP=str(tmp_path), TMP=str(tmp_path))
    process = subprocess.run([sys.executable, "-c", code, str(repo), str(profile), case["id"], case["commit"]],
                             env=env, cwd=tmp_path, capture_output=True, text=True, timeout=45)
    assert process.returncode == 23, process.stderr
    restored = investigations.resume(profile, repo, case["id"])
    assert restored["attempts"][0]["attempt_id"] == process.stdout.strip()
    assert restored["attempts"][0]["state"] == "started"
    for key in ("provider_calls", "total_tokens", "prompt_bytes", "elapsed_ms"):
        assert restored["budget_status"][key]["unknown_receipts"] == 1
        assert restored["budget_status"][key]["remaining"] is None
    assert restored["budget_status"]["attempts"]["known"] == 1
    with audit_lock(profile):
        pass


def test_codex_identity_preflight_keeps_token_budget_for_claude_privacy(project, capsys, monkeypatch):
    repo, profile = project
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="h", contract="c",
                                 budgets={"attempts": 3, "provider_calls": 2, "total_tokens": 100})
    monkeypatch.setattr(socket.socket, "connect", lambda *args, **kwargs: pytest.fail("unexpected network"))
    monkeypatch.setattr(codex, "native", lambda *args, **kwargs: pytest.fail("unexpected client"))
    monkeypatch.setattr(codex, "verified_binary", lambda *args, **kwargs: pytest.fail("unexpected binary"))
    monkeypatch.setattr(providers.claude_code, "review", lambda *args, **kwargs: pytest.fail("unexpected provider"))
    options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"], "--authorized"]
    assert cli.main([*options, "--provider", "codex"]) == 1
    assert "O Codex não informa qual modelo respondeu" in capsys.readouterr().err
    assert cli.main([*options, "--provider", "claude-code", "--privacy"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["allowed_to_send"] and preview["exhausted_budgets"] == []
    state = investigations.get(profile, case["id"])
    attempt = state["attempts"][0]
    assert attempt["state"] == "failed" and attempt["outcome"] == "model_unverified"
    assert state["budget_status"]["attempts"]["known"] == 1
    assert state["budget_status"]["provider_calls"]["known"] == 0
    assert state["budget_status"]["total_tokens"]["remaining"] == 100
    assert attempt["metrics"]["source_bytes"] == 0 and attempt["metrics"]["elapsed_ms"] == 0
    assert attempt["metrics"]["prompt_bytes"] > 0


@pytest.mark.parametrize("change", [
    {"state": "started"}, {"provider": "claude-code-cli"}, {"audit_id": "audit_other"},
    {"receipt_seal": None}, {"provider_execution": {"client": "codex-exec", "phase": "preflight", "provider_calls": 1}},
    {"provider_execution": {"client": "codex-exec", "phase": "preflight", "provider_calls": 0,
                             "outcome": "model_unverified", "usage": {"input_tokens": 1}}},
    {"provider_execution": {"client": "codex-exec", "phase": "preflight", "provider_calls": 0,
                             "outcome": "provider_refusal"}},
    {"provider_execution": {"client": "codex-exec", "phase": "preflight", "provider_calls": 0,
                             "outcome": "model_unverified", "provider_session_id": "other"}},
])
def test_ambiguous_preflight_cannot_imply_zero_tokens(change):
    row = {"provider": "codex-exec", "state": "failed", "audit_id": None, "receipt_seal": {"root": "fixture"},
           "provider_execution": {"client": "codex-exec", "phase": "preflight", "provider_calls": 0,
                                  "outcome": "model_unverified", "usage": None}}
    row.update(change)
    assert investigations._metrics(row, audit=False)["total_tokens"] is None


def test_refusal_after_send_preserves_reported_usage(project):
    repo, profile = project
    case = case_for(project)
    error = ProviderError("provider_refusal", "synthetic refusal", usage={"input_tokens": 2, "output_tokens": 3})
    error.execution = {"client": "codex-exec", "provider_calls": 1, "elapsed_ms": 17}
    with pytest.raises(ProviderError):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            raise error
    attempt = investigations.get(profile, case["id"])["attempts"][0]
    assert attempt["outcome"] == "provider_refusal"
    assert attempt["metrics"]["provider_calls"] == 1
    assert attempt["metrics"]["total_tokens"] == 5 and attempt["metrics"]["elapsed_ms"] == 17


@pytest.mark.parametrize("kind", [SystemExit, GeneratorExit])
def test_graceful_base_exception_records_interruption_with_unknown_usage(project, kind):
    repo, profile = project
    case = case_for(project)
    with pytest.raises(kind):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            raise kind()
    restored = investigations.get(profile, case["id"])
    assert restored["attempts"][0]["state"] == "interrupted"
    assert restored["attempts"][0]["outcome"] == "interrupted"
    assert restored["budget_status"]["provider_calls"]["remaining"] is None
    assert restored["budget_status"]["total_tokens"]["remaining"] is None
    assert restored["budget_status"]["elapsed_ms"]["remaining"] is None


def test_normal_exit_without_audit_is_reported_as_failed(project):
    repo, profile = project
    case = case_for(project)
    with pytest.raises(RuntimeError, match="report|relatório"):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
    restored = investigations.get(profile, case["id"])
    assert restored["attempts"][0]["state"] == "failed"
    assert restored["budget_status"]["provider_calls"]["remaining"] is None
    assert restored["budget_status"]["elapsed_ms"]["remaining"] is None


def test_graceful_exit_keeps_an_explicit_provider_elapsed_measurement(project):
    repo, profile = project
    case = case_for(project)
    with pytest.raises(SystemExit):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={"elapsed_ms": 17}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            raise SystemExit()
    status = investigations.get(profile, case["id"])["budget_status"]["elapsed_ms"]
    assert status["known"] == 17 and status["remaining"] == 983


def test_interrupt_after_saved_audit_preserves_completed_receipt(project):
    repo, profile = project
    case = case_for(project)
    stamp = "2026-01-01T00:00:00+00:00"
    with pytest.raises(KeyboardInterrupt):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                           model="fixture", started_at=stamp, execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            save(profile, {"repository": str(repo), "scope": "src", "commit": case["commit"], "model": "fixture",
                 "provider": "codex-exec", "method": "static_inspection", "selection_id": "selection",
                 "started_at": stamp, "finished_at": stamp, "policy": policy_for(profile, repo).as_dict(),
                 "findings": [], "provider_execution": {"provider_calls": 1}}, attempt_id=aid)
            raise KeyboardInterrupt()
    restored = investigations.get(profile, case["id"])
    assert restored["attempts"][0]["state"] == "completed"
    assert restored["budget_status"]["provider_calls"]["known"] == 1


def test_claimed_attempt_id_cannot_hide_a_started_attempt(project):
    repo, profile = project
    case = case_for(project)
    with pytest.raises(RuntimeError, match="fixture end"):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            unrelated = save(profile, {"repository": str(repo), "scope": "src", "commit": case["commit"],
                "model": "fixture", "provider": "codex-exec", "method": "static_inspection",
                "policy": policy_for(profile, repo).as_dict(), "findings": [], "attempt_id": aid,
                "coverage": {"submitted": [], "source_bytes": 0},
                "provider_execution": {"provider_calls": 1}, "provider_usage": {"input_tokens": 2, "output_tokens": 3}})
            state = investigations.link_audit(profile, repo, case["id"], unrelated["audit_id"], request_id="audit")
            assert state["attempts"][0]["state"] == "started"
            assert state["budget_status"]["provider_calls"]["known"] == 1
            assert state["budget_status"]["provider_calls"]["unknown_receipts"] == 1
            assert state["budget_status"]["provider_calls"]["remaining"] is None
            assert state["budget_status"]["attempts"]["known"] == 2
            raise RuntimeError("fixture end")


def test_proven_local_audit_uses_no_prompt_or_provider_time(project):
    repo, profile = project
    case = case_for(project)
    audit = local_report(project, case)
    state = investigations.link_audit(profile, repo, case["id"], audit["audit_id"], request_id="audit")
    for metric, limit in (("prompt_bytes", 4096), ("elapsed_ms", 1000), ("total_tokens", 100)):
        assert state["budget_status"][metric] == {"limit": limit, "known": 0, "unknown_receipts": 0, "remaining": limit}
    assert state["budget_status"]["analyzed_bytes"]["known"] == 10


def test_formal_report_without_local_ast_has_zero_analyzed_bytes(project):
    repo, profile = project
    case = case_for(project)
    report = save(profile, {"repository": str(repo), "scope": "src", "commit": case["commit"], "model": "fixture",
        "provider": "claude-code-cli", "method": "static_inspection", "policy": policy_for(profile, repo).as_dict(),
        "findings": [], "coverage": {"submitted": ["src/a.py"], "source_bytes": 10}, "provider_usage": None})
    state = investigations.link_audit(profile, repo, case["id"], report["audit_id"], request_id="audit")
    assert state["budget_status"]["analyzed_bytes"]["remaining"] == 1000
    assert state["budget_status"]["total_tokens"]["remaining"] is None
    assert state["budget_status"]["elapsed_ms"]["remaining"] is None


@pytest.mark.parametrize("changes", [
    {"provider": "local"}, {"method": "static_ast"}, {"coverage": {}},
    {"coverage": {"submitted": ["src/a.py"], "source_bytes": 10, "scanned": ["src/a.py"]}},
    {"resource_usage": {"ast_parses": 1}}, {"resource_usage": {"other_counter": 1}},
])
def test_ambiguous_formal_report_does_not_claim_zero_ast_usage(changes):
    record = {"provider": "claude-code-cli", "method": "static_inspection",
              "coverage": {"submitted": ["src/a.py"], "source_bytes": 10}}
    record.update(changes)
    assert investigations._metrics(record, audit=True)["analyzed_bytes"] is None


def test_case_local_subscope_can_link_but_other_narrow_reports_cannot(project):
    repo, profile = project
    case = case_for(project)
    audit = local_report(project, case, scope="src/a.py", investigation_id=case["id"])
    state = investigations.link_audit(profile, repo, case["id"], audit["audit_id"], request_id="local")
    assert state["audits"][0]["scope"] == "src/a.py"
    for index, changes in enumerate(({"investigation_id": None}, {"investigation_id": "other"},
                                     {"method": "static_inspection"}, {"provider": "claude-code-cli"},
                                     {"scope": "other.py"}, {"scope": "src/../other.py"})):
        data = {"scope": "src/a.py", "investigation_id": case["id"], **changes}
        wrong = local_report(project, case, **data)
        with pytest.raises(ValueError):
            investigations.link_audit(profile, repo, case["id"], wrong["audit_id"], request_id=f"bad-{index}")
