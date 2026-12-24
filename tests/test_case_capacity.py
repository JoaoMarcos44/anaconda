"""Case capacity is checked before local analysis or provider invocation."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
from threading import Event

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import claude_code, cli, investigations
from anaconda_harness.ledger import _store, audit_attempt, recent_attempts, save
from anaconda_harness.locking import audit_lock
from anaconda_harness.policy import policy_for
from anaconda_harness.provenance import Reply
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
    profile = tmp_path / "profile"
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="h", contract="c")
    return repo, profile, case


def report_for(project, *, pending=False):
    repo, profile, case = project
    return save(profile, {"repository": str(repo), "scope": "src", "commit": case["commit"],
        "model": "anaconda-ast/1", "provider": "local", "method": "static_ast",
        "policy": policy_for(profile, repo).as_dict(), "findings": [],
        "coverage": {"submitted": [], "source_bytes": 0, "scanned": ["src/a.py"], "analyzed_bytes": 10},
        "resource_usage": {"provider_calls": 0}, **({"investigation_id": case["id"]} if pending else {})})


def options(project):
    repo, profile, case = project
    return ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"], "--authorized"]


def count_audits(profile):
    with _store(profile).connect() as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='anaconda_audits'").fetchone()
        return conn.execute("SELECT COUNT(*) FROM anaconda_audits").fetchone()[0] if exists else 0


def fake_provider(monkeypatch):
    calls = []

    def review(files, model, **kwargs):
        calls.append(tuple(files))
        return Reply(json.dumps({"summary": "fixture", "findings": [], "limitations": []}), None,
                     {"reported_model": model, "provider_calls": 1})

    monkeypatch.setattr(claude_code, "review", review)
    return calls


def test_full_audit_links_block_analysis_before_creating_a_report(project, monkeypatch, capsys):
    repo, profile, case = project
    existing = report_for(project)
    investigations.link_audit(profile, repo, case["id"], existing["audit_id"], request_id="first")
    monkeypatch.setattr(investigations, "MAX_LINKS", 1)
    actual_analyze = repository_actions.analyze
    calls = []
    monkeypatch.setattr(repository_actions, "analyze", lambda *a, **kw: (calls.append(True), actual_analyze(*a, **kw))[1])
    assert cli.main([*options(project), "--analyze"]) == 1
    assert not calls and count_audits(profile) == 1
    assert "limit" in capsys.readouterr().err.casefold()


def test_full_audit_links_block_provider_before_attempt(project, monkeypatch, capsys):
    repo, profile, case = project
    existing = report_for(project)
    investigations.link_audit(profile, repo, case["id"], existing["audit_id"], request_id="first")
    monkeypatch.setattr(investigations, "MAX_LINKS", 1)
    calls = fake_provider(monkeypatch)
    assert cli.main([*options(project), "--provider", "claude-code"]) == 1
    assert not calls and not recent_attempts(profile) and count_audits(profile) == 1
    capsys.readouterr()


@pytest.mark.parametrize("limit", [1, 2])
def test_too_few_revisions_block_review_without_orphan_attempt(project, monkeypatch, capsys, limit):
    _, profile, _ = project
    monkeypatch.setattr(investigations, "MAX_REVISIONS", limit)
    calls = fake_provider(monkeypatch)
    assert cli.main([*options(project), "--provider", "claude-code"]) == 1
    assert not calls and not recent_attempts(profile) and count_audits(profile) == 0
    capsys.readouterr()


def test_full_attempt_links_block_review_without_new_orphan(project, monkeypatch, capsys):
    repo, profile, case = project
    with pytest.raises(RuntimeError, match="fixture end"):
        with audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                           model="fixture", started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            raise RuntimeError("fixture end")
    monkeypatch.setattr(investigations, "MAX_LINKS", 1)
    calls = fake_provider(monkeypatch)
    assert cli.main([*options(project), "--provider", "claude-code"]) == 1
    assert not calls and len(recent_attempts(profile)) == 1
    capsys.readouterr()


@pytest.mark.parametrize("limit_name", ["MAX_LINKS", "MAX_REVISIONS"])
def test_pending_audit_keeps_capacity_for_recovery(project, monkeypatch, capsys, limit_name):
    repo, profile, case = project
    pending = report_for(project, pending=True)
    monkeypatch.setattr(investigations, limit_name, 1 if limit_name == "MAX_LINKS" else 2)
    actual_analyze = repository_actions.analyze
    calls = []
    monkeypatch.setattr(repository_actions, "analyze", lambda *a, **kw: (calls.append(True), actual_analyze(*a, **kw))[1])
    assert cli.main([*options(project), "--analyze"]) == 1
    assert not calls and count_audits(profile) == 1
    state = investigations.link_audit(profile, repo, case["id"], pending["audit_id"], request_id="recover")
    assert state["audits"][0]["audit_id"] == pending["audit_id"] and state["unlinked_audits"] == []
    capsys.readouterr()


def test_capacity_exhaustion_keeps_plan_and_privacy_previews_available(project, monkeypatch, capsys):
    repo, profile, case = project
    existing = report_for(project)
    investigations.link_audit(profile, repo, case["id"], existing["audit_id"], request_id="first")
    monkeypatch.setattr(investigations, "MAX_LINKS", 1)
    assert cli.main([*options(project), "--provider", "claude-code", "--plan"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["selected"] and plan["capacity_blockers"]
    assert cli.main([*options(project), "--provider", "claude-code", "--privacy"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["selected"] and not preview["allowed_to_send"] and preview["capacity_blockers"]


def test_exact_capacity_allows_formal_review(project, monkeypatch, capsys):
    repo, profile, case = project
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 3)
    calls = fake_provider(monkeypatch)
    assert cli.main([*options(project), "--provider", "claude-code"]) == 0
    assert len(calls) == 1 and len(investigations.get(profile, case["id"])["audits"]) == 1
    capsys.readouterr()


def test_exact_capacity_allows_local_analysis(project, monkeypatch, capsys):
    _, profile, case = project
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 2)
    monkeypatch.setattr(investigations, "MAX_LINKS", 1)
    assert cli.main([*options(project), "--analyze"]) == 0
    result = json.loads(capsys.readouterr().out)
    state = investigations.get(profile, case["id"])
    assert len(state["revisions"]) == 2 and len(state["audits"]) == 1
    assert state["audits"][0]["audit_id"] == result["audit_id"]


def test_public_event_cannot_consume_last_revision_during_review(project, tmp_path, monkeypatch, capsys):
    repo, profile, case = project
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 3)
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"request_id": "competing", "event": {
        "type": "set", "fields": {"next_action": "other"}}}), encoding="utf-8")
    entered, release = Event(), Event()

    def review(files, model, **kwargs):
        entered.set()
        if not release.wait(timeout=15):
            raise RuntimeError("fixture timeout")
        return Reply(json.dumps({"summary": "fixture", "findings": [], "limitations": []}), None,
                     {"reported_model": model, "provider_calls": 1})

    monkeypatch.setattr(claude_code, "review", review)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(cli.main, [*options(project), "--provider", "claude-code"])
        try:
            assert entered.wait(timeout=15)
            competing = cli.main(["caso-evento", str(event_file), "--repo", str(repo), "--ledger-dir", str(profile),
                                  "--case-id", case["id"], "--authorized"])
            assert competing == 1
        finally:
            release.set()
        assert future.result(timeout=20) == 0
    state = investigations.get(profile, case["id"])
    assert len(state["revisions"]) == 3 and len(state["audits"]) == 1
    assert state["next_action"] == "" and state["unlinked_audits"] == []
    capsys.readouterr()


def test_case_reads_remain_available_while_other_mutations_are_locked(project, capsys):
    repo, profile, case = project
    pending = report_for(project, pending=True)
    with audit_lock(profile):
        assert cli.main(["caso", "--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]) == 0
        assert cli.main(["caso-retomar", "--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]) == 1
        assert cli.main(["caso-vincular", pending["audit_id"], "--repo", str(repo), "--ledger-dir", str(profile),
                         "--case-id", case["id"]]) == 1
    assert pending["audit_id"] in investigations.get(profile, case["id"])["unlinked_audits"]
    capsys.readouterr()


def test_manual_event_cannot_take_last_pending_revision(project, tmp_path, monkeypatch, capsys):
    repo, profile, case = project
    pending = report_for(project, pending=True)
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"request_id": "manual", "event": {
        "type": "set", "fields": {"next_action": "other"}}}), encoding="utf-8")
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 2)
    case_options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main(["caso-evento", str(event_file), *case_options]) == 1
    state = investigations.get(profile, case["id"])
    assert len(state["revisions"]) == 1 and state["unlinked_audits"] == [pending["audit_id"]]
    assert cli.main(["caso-vincular", pending["audit_id"], *case_options]) == 0
    assert investigations.get(profile, case["id"])["unlinked_audits"] == []
    capsys.readouterr()


@pytest.mark.parametrize("limit_name", ["MAX_LINKS", "MAX_REVISIONS"])
def test_linking_other_audit_cannot_take_pending_capacity(project, monkeypatch, capsys, limit_name):
    repo, profile, case = project
    pending = report_for(project, pending=True)
    other = report_for(project)
    monkeypatch.setattr(investigations, limit_name, 1 if limit_name == "MAX_LINKS" else 2)
    case_options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main(["caso-vincular", other["audit_id"], *case_options]) == 1
    state = investigations.get(profile, case["id"])
    assert len(state["revisions"]) == 1 and state["unlinked_audits"] == [pending["audit_id"]]
    assert cli.main(["caso-vincular", pending["audit_id"], *case_options]) == 0
    assert investigations.get(profile, case["id"])["unlinked_audits"] == []
    capsys.readouterr()


def test_existing_request_stays_idempotent_with_last_revision_reserved(project, tmp_path, monkeypatch, capsys):
    repo, profile, case = project
    event = {"type": "set", "fields": {"next_action": "first"}}
    investigations.update(profile, repo, case["id"], event, request_id="already")
    pending = report_for(project, pending=True)
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 3)
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"request_id": "already", "event": event}), encoding="utf-8")
    case_options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main(["caso-evento", str(event_file), *case_options]) == 0
    assert len(investigations.get(profile, case["id"])["revisions"]) == 2
    event_file.write_text(json.dumps({"request_id": "already", "event": {"type": "set", "fields": {
        "next_action": "conflicting"}}}), encoding="utf-8")
    assert cli.main(["caso-evento", str(event_file), *case_options]) == 1
    assert len(investigations.get(profile, case["id"])["revisions"]) == 2
    assert cli.main(["caso-vincular", pending["audit_id"], *case_options]) == 0
    assert len(investigations.get(profile, case["id"])["revisions"]) == 3
    capsys.readouterr()


def test_spare_capacity_still_allows_manual_event_before_recovery(project, tmp_path, monkeypatch, capsys):
    repo, profile, case = project
    pending = report_for(project, pending=True)
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 3)
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"request_id": "manual", "event": {
        "type": "set", "fields": {"next_action": "other"}}}), encoding="utf-8")
    case_options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main(["caso-evento", str(event_file), *case_options]) == 0
    assert cli.main(["caso-vincular", pending["audit_id"], *case_options]) == 0
    assert investigations.get(profile, case["id"])["next_action"] == "other"
    capsys.readouterr()


def test_spare_capacity_allows_other_audit_before_recovery(project, monkeypatch, capsys):
    repo, profile, case = project
    pending = report_for(project, pending=True)
    other = report_for(project)
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 3)
    monkeypatch.setattr(investigations, "MAX_LINKS", 2)
    case_options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main(["caso-vincular", other["audit_id"], *case_options]) == 0
    assert cli.main(["caso-vincular", pending["audit_id"], *case_options]) == 0
    assert len(investigations.get(profile, case["id"])["audits"]) == 2
    capsys.readouterr()


def test_existing_audit_link_stays_idempotent_with_pending_capacity(project, monkeypatch, capsys):
    repo, profile, case = project
    other = report_for(project)
    request_id = "link-" + other["audit_id"]
    investigations.link_audit(profile, repo, case["id"], other["audit_id"], request_id=request_id)
    pending = report_for(project, pending=True)
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 3)
    monkeypatch.setattr(investigations, "MAX_LINKS", 2)
    case_options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main(["caso-vincular", other["audit_id"], *case_options]) == 0
    assert len(investigations.get(profile, case["id"])["revisions"]) == 2
    assert cli.main(["caso-vincular", pending["audit_id"], *case_options]) == 0
    assert len(investigations.get(profile, case["id"])["revisions"]) == 3
    capsys.readouterr()


def test_pending_capacity_does_not_block_read_or_export(project, tmp_path, monkeypatch, capsys):
    repo, profile, case = project
    pending = report_for(project, pending=True)
    monkeypatch.setattr(investigations, "MAX_REVISIONS", 2)
    destination = tmp_path / "case.md"
    case_options = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"]]
    assert cli.main(["caso", *case_options]) == 0
    assert cli.main(["caso-exportar", str(destination), *case_options]) == 0
    assert destination.exists() and pending["audit_id"] in destination.read_text(encoding="utf-8").replace("\\_", "_")
    assert investigations.get(profile, case["id"])["unlinked_audits"] == [pending["audit_id"]]
    capsys.readouterr()
