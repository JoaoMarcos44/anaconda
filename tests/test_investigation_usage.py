"""Provider-specific usage remains accurate when case receipts are aggregated."""
from __future__ import annotations

import json
import re
import socket
import subprocess

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli, investigations
from anaconda_harness.integrity import verify_seal
from anaconda_harness.ledger import _store, audit_attempt, save
from anaconda_harness.policy import policy_for
from anaconda_harness.review import ProviderError


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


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
                                 budgets={"total_tokens": 30000})


def recorded_audit(project, provider, usage):
    repo, profile = project
    return save(profile, {"repository": str(repo), "scope": "src", "commit": git(repo, "rev-parse", "HEAD"),
        "model": "fixture", "provider": provider, "policy": policy_for(profile, repo).as_dict(),
        "method": "static_inspection", "findings": [], "coverage": {"source_bytes": 0},
        "provider_execution": {}, "provider_usage": usage})


def test_claude_cached_input_and_creation_are_separate_and_count_in_total(project):
    repo, profile = project
    iid = case_for(project)["id"]
    audit = recorded_audit(project, "claude-code-cli", {"input_tokens": 3, "output_tokens": 4356,
        "cached_input_tokens": 0, "cache_creation_input_tokens": 20537})
    state = investigations.link_audit(profile, repo, iid, audit["audit_id"], request_id="audit")
    assert state["audits"][0]["metrics"]["total_tokens"] == 24896
    assert state["budget_status"]["total_tokens"]["remaining"] == 5104
    assert state["budget_status"]["cached_input_tokens"]["known"] == 0
    assert state["budget_status"]["cache_creation_input_tokens"]["known"] == 20537


@pytest.mark.parametrize("missing", ["input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens"])
def test_claude_total_is_unknown_if_a_required_category_is_absent(missing):
    usage = {"input_tokens": 3, "output_tokens": 4356, "cached_input_tokens": 0, "cache_creation_input_tokens": 20537}
    del usage[missing]
    metrics = investigations._metrics({"provider": "claude-code-cli", "provider_usage": usage}, audit=True)
    assert metrics["total_tokens"] is None


def test_codex_cached_reads_already_count_in_input(project):
    repo, profile = project
    iid = case_for(project)["id"]
    audit = recorded_audit(project, "codex-exec", {"input_tokens": 100, "output_tokens": 10,
        "cached_input_tokens": 80, "cache_write_input_tokens": 5})
    state = investigations.link_audit(profile, repo, iid, audit["audit_id"], request_id="audit")
    metrics = state["audits"][0]["metrics"]
    assert metrics["total_tokens"] == 110
    assert metrics["cached_input_tokens"] == 80 and metrics["cache_write_input_tokens"] == 5


def test_unknown_provider_with_cache_cannot_imply_a_token_total():
    usage = {"input_tokens": 3, "output_tokens": 4356, "cached_input_tokens": 0, "cache_creation_input_tokens": 20537}
    metrics = investigations._metrics({"provider_usage": usage}, audit=True)
    assert metrics["total_tokens"] is None
    assert metrics["cache_creation_input_tokens"] == 20537


@pytest.mark.parametrize("kind,category", [("provider_refusal", "safety_refusal"),
                                           ("authentication_rejected", "authentication")])
def test_failed_receipt_preserves_claude_usage_and_outcome(project, kind, category):
    repo, profile = project
    case = case_for(project)
    usage = {"input_tokens": 3, "output_tokens": 2, "cached_input_tokens": 4, "cache_creation_input_tokens": 10}
    with pytest.raises(ProviderError):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="claude-code-cli",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            raise ProviderError(kind, "fixture", usage=usage)
    state = investigations.get(profile, case["id"])
    receipt = state["attempts"][0]
    assert receipt["metrics"]["total_tokens"] == 19
    assert receipt["outcome"] == kind and receipt["category"] == category
    assert state["budget_status"]["total_tokens"]["known"] == 19


def test_partial_claude_receipt_does_not_guess_remaining_tokens(project):
    repo, profile = project
    case = case_for(project)
    with pytest.raises(ProviderError):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="claude-code-cli",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            raise ProviderError("provider_refusal", "fixture", usage={"input_tokens": 3, "output_tokens": 4356,
                                 "cache_creation_input_tokens": 20537})
    status = investigations.get(profile, case["id"])["budget_status"]["total_tokens"]
    assert status["unknown_receipts"] == 1 and status["remaining"] is None


def test_existing_budget_metadata_needs_no_migration(project):
    repo, profile = project
    case = case_for(project)
    with _store(profile).connect() as conn, _store(profile).transaction(conn):
        (raw,) = conn.execute("SELECT state_json FROM anaconda_investigations WHERE investigation_id=?", (case["id"],)).fetchone()
        state = json.loads(raw)
        for key in ("cached_input_tokens", "cache_creation_input_tokens", "cache_write_input_tokens"):
            state["budgets"].pop(key, None)
        conn.execute("UPDATE anaconda_investigations SET state_json=? WHERE investigation_id=?", (json.dumps(state), case["id"]))
    restored = investigations.get(profile, case["id"])
    assert restored["budget_status"]["total_tokens"]["limit"] == 30000
    assert restored["budget_status"]["cache_creation_input_tokens"]["limit"] is None


def test_local_analysis_does_not_block_a_token_budget_through_public_cli(project, tmp_path, capsys, monkeypatch):
    repo, profile = project
    case_file = tmp_path / "case.json"
    case_file.write_text(json.dumps({"hypothesis": "Check value", "contract": "Preserve value",
                                     "budgets": {"total_tokens": 100}}), encoding="utf-8")
    monkeypatch.setattr(socket.socket, "connect", lambda *args, **kwargs: pytest.fail("unexpected network"))
    monkeypatch.setattr(repository_actions.claude_code, "review", lambda *args, **kwargs: pytest.fail("unexpected provider"))
    monkeypatch.setattr(repository_actions.codex, "review", lambda *args, **kwargs: pytest.fail("unexpected provider"))

    def run(*args):
        result = cli.main([str(arg) for arg in args])
        out = capsys.readouterr()
        assert result == 0, out.err
        return out.out

    repo_options = ["--repo", repo, "--ledger-dir", profile]
    created = run("caso-criar", case_file, *repo_options, "--scope", "src", "--authorized")
    iid = re.search(r"investigation_[0-9a-f]{32}", created).group()
    preview_options = [*repo_options, "--case-id", iid, "--authorized", "--provider", "claude-code", "--privacy"]
    before = json.loads(run(*preview_options))
    assert before["allowed_to_send"] and before["exhausted_budgets"] == []
    report = json.loads(run(*repo_options, "--scope", "src", "--authorized", "--analyze"))
    assert report["provider"] == "local" and report["method"] == "static_ast"
    assert report["resource_usage"]["provider_calls"] == 0 and verify_seal(report)["status"] == "verified"
    run("caso-vincular", report["audit_id"], *repo_options, "--case-id", iid, "--authorized")
    after = json.loads(run(*preview_options))
    assert after["allowed_to_send"] and after["exhausted_budgets"] == []
    state = investigations.get(profile, iid)
    assert state["budget_status"]["total_tokens"] == {
        "limit": 100, "known": 0, "unknown_receipts": 0, "remaining": 100}
    assert all(state["audits"][0]["metrics"][key] == 0 for key in (
        "input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens", "cache_write_input_tokens"))


@pytest.mark.parametrize("changes", [
    {"provider": None}, {"provider": "codex-exec"}, {"method": "static_inspection"},
    {"resource_usage": {}}, {"resource_usage": {"provider_calls": 1}},
    {"resource_usage": {"provider_calls": False}}, {"resource_usage": {"provider_calls": 0, "unknown_counter": 1}},
    {"provider_execution": {"provider_calls": 0}}, {"provider_execution": {"provider_calls": 1}},
    {"provider_execution": "unrecognized"}, {"provider_usage": {}},
    {"provider_usage": {"input_tokens": 0, "output_tokens": 0}}, {"usage": {"input_tokens": 1}},
    {"attempt_id": "attempt_fixture"}, {"coverage": {"submitted": ["src/a.py"], "source_bytes": 0}},
    {"coverage": {"submitted": [], "source_bytes": 1}}, {"coverage": {}},
])
def test_ambiguous_local_metadata_never_implies_zero_tokens(changes):
    record = {"provider": "local", "method": "static_ast", "resource_usage": {"provider_calls": 0},
              "coverage": {"submitted": [], "source_bytes": 0}}
    record.update(changes)
    metrics = investigations._metrics(record, audit=True)
    assert metrics["total_tokens"] is None


def test_running_attempt_does_not_imply_zero_tokens():
    record = {"provider": "local", "method": "static_ast", "resource_usage": {"provider_calls": 0},
              "coverage": {"submitted": [], "source_bytes": 0}}
    assert investigations._metrics(record, audit=False)["total_tokens"] is None
