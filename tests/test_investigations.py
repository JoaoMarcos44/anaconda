"""Persistent, operator-directed investigations use the native local ledger."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess

import pytest

from anaconda_harness import investigations
from anaconda_harness.ledger import _store, audit_attempt, save
from anaconda_harness.policy import policy_for, set_policy
from review_ledger.models import LedgerError


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "config.json").write_text('{}\n', encoding="utf-8")
    git(repo, "add", "src/a.py", "config.json")
    git(repo, "commit", "-qm", "fixture")
    return repo, tmp_path / "profile"


def start(project):
    repo, profile = project
    return investigations.create(profile, repo, "src", authorized=True,
                                 hypothesis="Possible missing check", contract="Reject invalid input",
                                 budgets={"source_bytes": 1000, "total_tokens": 100})


def report(project, **extra):
    repo, profile = project
    value = {"repository": str(repo.resolve()), "scope": "src", "commit": git(repo, "rev-parse", "HEAD"),
             "model": "fixture", "findings": [], "policy": policy_for(profile, repo).as_dict(),
             "method": "static_inspection", "coverage": {"source_bytes": 17},
             "provider_execution": {"elapsed_ms": 45}, "provider_usage": {"input_tokens": 7, "output_tokens": 3}}
    value.update(extra)
    return save(profile, value)


def test_create_update_pause_and_resume_preserve_metadata(project):
    repo, profile = project
    with pytest.raises(ValueError, match="authoriz"):
        investigations.create(profile, repo, "src", authorized=False, hypothesis="h", contract="c")
    assert not profile.exists()
    case = start(project)
    iid = case["id"]
    assert case["status"] == "active" and case["scope"] == "src"
    assert case["commit"] == git(repo, "rev-parse", "HEAD")
    oid = git(repo, "rev-parse", "HEAD:src/a.py")
    fields = {"targets": ["src/a.py"], "configs": ["config.json"], "dependencies": ["caller"],
              "controls": ["comparison"], "alternatives": ["validation elsewhere"],
              "sources": [{"path": "src/a.py", "start_line": 1, "end_line": 1, "oid": oid}]}
    updated = investigations.update(profile, repo, iid, {"type": "set", "fields": fields}, request_id="one")
    assert all(updated[key] == value for key, value in fields.items())
    assert updated["source_validation"]["line_ranges"] == "declared_by_operator_not_verified"
    paused = investigations.update(profile, repo, iid,
        {"type": "pause", "stop_reason": "Awaiting controls", "next_action": "Inspect caller"}, request_id="two")
    assert paused["status"] == "paused" and paused["stop_reason"] == "Awaiting controls"
    restored = investigations.resume(profile, repo, iid)
    assert not restored["stale"] and restored["next_action"] == "Inspect caller"
    with pytest.raises(ValueError, match="paused"):
        investigations.audit_context(profile, repo, iid)
    assert investigations.list_for_repo(profile, repo)[0]["id"] == iid
    assert investigations.get(profile, iid)["sources"] == fields["sources"]
    active = investigations.update(profile, repo, iid, {"type": "resume"}, request_id="three")
    assert active["status"] == "active" and len(active["revisions"]) == 4
    context = investigations.audit_context(profile, repo, iid)
    assert context["configs"] == ["config.json"] and context["next_action"] == "Inspect caller"


def test_commit_and_policy_drift_block_reuse_until_explicit_rebase(project):
    repo, profile = project
    case = start(project)
    iid = case["id"]
    old_report = report(project, investigation_id=iid)
    oid = git(repo, "rev-parse", "HEAD:src/a.py")
    investigations.update(profile, repo, iid, {"type": "set", "fields": {
        "targets": ["src/a.py"], "sources": [{"path": "src/a.py", "start_line": 1, "end_line": 1, "oid": oid}]}}, request_id="one")
    (repo / "src" / "a.py").write_text("value = 2\n", encoding="utf-8")
    git(repo, "add", "src/a.py")
    git(repo, "commit", "-qm", "new")
    set_policy(profile, repo, ["src"], [], False)
    stale = investigations.resume(profile, repo, iid)
    assert stale["stale"] and set(stale["stale_reasons"]) == {"commit", "policy"}
    with pytest.raises(ValueError, match="stale"):
        investigations.audit_context(profile, repo, iid)
    with pytest.raises(ValueError, match="stale"):
        investigations.update(profile, repo, iid, {"type": "resume"}, request_id="no-resume")
    rebased = investigations.update(profile, repo, iid, {"type": "rebase", "authorized": True}, request_id="rebase")
    assert rebased["commit"] != case["commit"] and rebased["targets"] == [] and rebased["sources"] == []
    assert any(revision["event"].get("fields", {}).get("sources") for revision in rebased["revisions"])
    assert rebased["revisions"][-1]["commit"] == rebased["commit"]
    assert not investigations.resume(profile, repo, iid)["stale"]
    recovered = investigations.link_audit(profile, repo, iid, old_report["audit_id"], request_id="recover-old")
    assert recovered["audits"][0]["commit"] == case["commit"]
    assert investigations.audit_context(profile, repo, iid)["targets"] == []


@pytest.mark.parametrize("fields", [
    {"targets": ["../outside.py"]}, {"targets": ["config.json"]},
    {"configs": ["secret.key"]}, {"sources": [{"path": "src/a.py", "start_line": 1, "end_line": 1, "oid": "a" * 40}]},
    {"sources": [{"path": "src/a.py", "start_line": 0, "end_line": 1, "oid": "a" * 40}]},
])
def test_untrusted_paths_and_invalid_source_references_are_rejected(project, fields):
    repo, profile = project
    case = start(project)
    with pytest.raises(ValueError):
        investigations.update(profile, repo, case["id"], {"type": "set", "fields": fields}, request_id="bad")
    assert len(investigations.get(profile, case["id"])["revisions"]) == 1


def test_nested_authorization_cannot_be_expanded_to_root_configs(project):
    repo, profile = project
    case = investigations.create(profile, repo / "src", "src", authorized=True, hypothesis="h", contract="c")
    with pytest.raises(ValueError):
        investigations.update(profile, repo, case["id"],
                              {"type": "set", "fields": {"configs": ["config.json"]}}, request_id="bad")


def test_narrowed_repository_does_not_expose_outside_paths(project):
    repo, profile = project
    iid = start(project)["id"]
    with pytest.raises(ValueError, match="authorized"):
        investigations.update(profile, repo / "src", iid,
                              {"type": "set", "fields": {"configs": ["config.json"]}}, request_id="too-wide")
    investigations.update(profile, repo, iid, {"type": "set", "fields": {"configs": ["config.json"]}}, request_id="config")
    assert investigations.list_for_repo(profile, repo / "src") == []
    with pytest.raises(ValueError, match="authorized"):
        investigations.resume(profile, repo / "src", iid)


def test_case_list_limits_visible_results_after_directory_filter(project):
    repo, profile = project
    folder = repo / "src"
    older = investigations.create(profile, folder, "src", authorized=True, hypothesis="first", contract="c")
    newer = investigations.create(profile, folder, "src", authorized=True, hypothesis="second", contract="c")
    # Root-authorized cases have the same scope but cannot be resumed from the subdirectory.
    root_case = start(project)
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        template = json.loads(conn.execute(
            "SELECT state_json FROM anaconda_investigations WHERE investigation_id=?", (root_case["id"],)
        ).fetchone()[0])
        ids = [f"investigation_{i:032x}" for i in range(1000)]
        conn.executemany("INSERT INTO anaconda_investigations VALUES (?, ?, ?)",
                         ((iid, template["repository"], json.dumps({**template, "id": iid})) for iid in ids))

    assert [row["id"] for row in investigations.list_for_repo(profile, repo, limit=1)] == [ids[-1]]
    assert [row["id"] for row in investigations.list_for_repo(profile, folder, limit=1)] == [newer["id"]]
    assert [row["id"] for row in investigations.list_for_repo(profile, folder)] == [newer["id"], older["id"]]


def test_schema_version_and_policy_drift_fail_closed(project):
    repo, profile = project
    iid = start(project)["id"]
    set_policy(profile, repo, ["src"], [], False)
    state = investigations.resume(profile, repo, iid)
    assert state["stale_reasons"] == ["policy"]
    with pytest.raises(ValueError, match="stale"):
        investigations.audit_context(profile, repo, iid)
    with _store(profile).connect() as conn:
        conn.execute("PRAGMA user_version=99")
    with pytest.raises(LedgerError) as error:
        investigations.get(profile, iid)
    assert error.value.code == "schema_too_new"


def test_request_ids_are_transactional_idempotent_and_conflicts_rejected(project):
    repo, profile = project
    iid = start(project)["id"]
    event = {"type": "set", "fields": {"next_action": "Inspect call"}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: investigations.update(profile, repo, iid, event, request_id="same"), range(2)))
    assert all(result["next_action"] == "Inspect call" for result in results)
    assert len(investigations.get(profile, iid)["revisions"]) == 2
    with pytest.raises(ValueError, match="request"):
        investigations.update(profile, repo, iid, {"type": "set", "fields": {"next_action": "Other"}}, request_id="same")
    with _store(profile).connect() as conn, _store(profile).transaction(conn):
        conn.execute("CREATE TRIGGER fail_revision BEFORE INSERT ON anaconda_investigation_revisions "
                     "BEGIN SELECT RAISE(ABORT, 'forced'); END")
    with pytest.raises(LedgerError, match="invariant"):
        investigations.update(profile, repo, iid, {"type": "set", "fields": {"next_action": "lost"}}, request_id="bad")
    assert investigations.get(profile, iid)["next_action"] == "Inspect call"


def test_audits_use_verified_receipts_are_counted_once_and_expose_unknowns(project):
    repo, profile = project
    iid = start(project)["id"]
    first = report(project, investigation_id=iid)
    assert investigations.export_state(profile, repo, iid)["unlinked_audits"] == [first["audit_id"]]
    linked = investigations.link_audit(profile, repo, iid, first["audit_id"], request_id=first["audit_id"])
    again = investigations.link_audit(profile, repo, iid, first["audit_id"], request_id=first["audit_id"])
    assert linked["audits"] == again["audits"] and len(again["audits"]) == 1
    status = again["budget_status"]
    assert status["source_bytes"]["known"] == 17 and status["source_bytes"]["remaining"] == 983
    assert status["total_tokens"]["known"] == 10 and status["total_tokens"]["remaining"] == 90
    assert status["provider_calls"]["unknown_receipts"] == 1
    second = report(project, provider_usage=None)
    linked = investigations.link_audit(profile, repo, iid, second["audit_id"], request_id="second")
    assert linked["budget_status"]["total_tokens"]["unknown_receipts"] == 1
    assert linked["budget_status"]["total_tokens"]["remaining"] is None
    wrong = report(project, commit="b" * 40)
    with pytest.raises(ValueError, match="commit"):
        investigations.link_audit(profile, repo, iid, wrong["audit_id"], request_id="wrong")
    with _store(profile).connect() as conn, _store(profile).transaction(conn):
        conn.execute("UPDATE anaconda_audits SET report_json=replace(report_json,'fixture','tampered') WHERE audit_id=?", (first["audit_id"],))
    with pytest.raises(ValueError):
        investigations.get(profile, iid)


def test_registered_failed_attempt_remains_visible_without_post_failure_write(project):
    repo, profile = project
    iid = start(project)["id"]
    commit = git(repo, "rev-parse", "HEAD")
    execution = {"requested_model": "fixture"}
    with pytest.raises(RuntimeError, match="failed"):
        with audit_attempt(profile, selection_id="selection", commit=commit, provider="fixture", model="fixture",
                           started_at="2026-01-01T00:00:00+00:00", execution=execution) as aid:
            investigations.register_attempt(profile, repo, iid, aid, request_id=aid)
            assert investigations.get(profile, iid)["attempts"][0]["state"] == "started"
            raise RuntimeError("failed")
    restored = investigations.resume(profile, repo, iid)
    assert restored["attempts"][0]["state"] == "failed"
    assert restored["budget_status"]["elapsed_ms"]["known"] >= 0
    assert restored["budget_status"]["total_tokens"]["unknown_receipts"] == 1


def test_pending_report_survives_over_100_newer_mentions_and_rechecks_its_seal(project):
    repo, profile = project
    iid = start(project)["id"]
    saved = report(project, investigation_id=iid)
    mention = report(project, summary=iid)
    for _ in range(100):
        save(profile, mention)
    state = investigations.resume(profile, repo, iid)
    assert state["unlinked_audits"] == [saved["audit_id"]]
    assert state["budget_status"]["source_bytes"]["known"] == 17
    with _store(profile).connect() as conn, _store(profile).transaction(conn):
        conn.execute("UPDATE anaconda_audits SET report_json=replace(report_json,'fixture','changed') WHERE audit_id=?",
                     (saved["audit_id"],))
    with pytest.raises(ValueError, match="integridade"):
        investigations.resume(profile, repo, iid)


@pytest.mark.parametrize("extra", [
    {"scope": "."}, {"commit": "b" * 40}, {"policy": {}},
    {"context_selection": {"omissions": [{"path": "other/file.py"}]}},
    {"coverage": {"source_bytes": 17, "scanned_git_blobs": {"other/file.py": "a" * 40}}},
])
def test_pending_report_must_belong_to_case_baseline_and_authorized_directory(project, extra):
    repo, profile = project
    case = investigations.create(profile, repo / "src", "src", authorized=True, hypothesis="h", contract="c")
    saved = report(project, investigation_id=case["id"], **extra)
    state = investigations.resume(profile, repo / "src", case["id"])
    assert not state["unlinked_audits"] and state["budget_status"]["source_bytes"]["known"] == 0
    with pytest.raises(ValueError):
        investigations.link_audit(profile, repo, case["id"], saved["audit_id"], request_id="outside")


def test_completed_attempt_and_its_audit_are_not_counted_twice(project):
    repo, profile = project
    iid = start(project)["id"]
    commit = git(repo, "rev-parse", "HEAD")
    stamp = "2026-01-01T00:00:00+00:00"
    execution = {"requested_model": "fixture", "prompt_bytes": 24, "elapsed_ms": 3}
    with audit_attempt(profile, selection_id="selection", commit=commit, provider="fixture", model="fixture",
                       started_at=stamp, execution=execution) as aid:
        investigations.register_attempt(profile, repo, iid, aid, request_id=aid)
        saved = save(profile, {"repository": str(repo), "scope": "src", "commit": commit, "model": "fixture",
            "provider": "fixture", "method": "static_inspection", "findings": [], "investigation_id": iid,
            "started_at": stamp, "finished_at": stamp, "selection_id": "selection",
            "policy": policy_for(profile, repo).as_dict(), "coverage": {"source_bytes": 10},
            "provider_execution": execution, "provider_usage": {"input_tokens": 7, "output_tokens": 3}}, attempt_id=aid)
    pending = investigations.resume(profile, repo, iid)
    assert pending["unlinked_audits"] == [saved["audit_id"]]
    state = investigations.link_audit(profile, repo, iid, saved["audit_id"], request_id=saved["audit_id"])
    assert pending["budget_status"] == state["budget_status"]
    assert state["attempts"][0]["state"] == "completed"
    assert state["budget_status"]["attempts"]["known"] == 1
    assert state["budget_status"]["prompt_bytes"]["known"] == 24
    assert state["budget_status"]["total_tokens"]["known"] == 10


@pytest.mark.parametrize("calls,known,unknown,remaining", [(0, 0, 0, 2), (1, 1, 0, 1), (None, 0, 1, None)])
def test_provider_calls_recorded_by_failed_attempt_receipt(project, calls, known, unknown, remaining):
    repo, profile = project
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="h", contract="c",
                                 budgets={"provider_calls": 2})
    commit = git(repo, "rev-parse", "HEAD")
    execution = {"requested_model": "fixture"}
    if calls is not None:
        execution["provider_calls"] = calls
    with pytest.raises(RuntimeError, match="fixture failure"):
        with audit_attempt(profile, selection_id="selection", commit=commit, provider="fixture", model="fixture",
                           started_at="2026-01-01T00:00:00+00:00", execution=execution) as aid:
            investigations.register_attempt(profile, repo, case["id"], aid, request_id=aid)
            raise RuntimeError("fixture failure")
    state = investigations.resume(profile, repo, case["id"])
    assert state["budget_status"]["provider_calls"] == {
        "limit": 2, "known": known, "unknown_receipts": unknown, "remaining": remaining}


@pytest.mark.parametrize("calls,known,unknown", [(0, 0, 0), (1, 1, 0), (None, 0, 1)])
def test_provider_calls_recorded_by_audit_report(project, calls, known, unknown):
    repo, profile = project
    iid = start(project)["id"]
    execution = {} if calls is None else {"provider_calls": calls}
    saved = report(project, provider_execution=execution)
    state = investigations.link_audit(profile, repo, iid, saved["audit_id"], request_id="audit")
    assert state["budget_status"]["provider_calls"]["known"] == known
    assert state["budget_status"]["provider_calls"]["unknown_receipts"] == unknown


def test_provider_calls_supports_static_reports_and_conflicts_are_unknown(project):
    repo, profile = project
    iid = start(project)["id"]
    static = report(project, method="static_ast", resource_usage={"provider_calls": 0})
    state = investigations.link_audit(profile, repo, iid, static["audit_id"], request_id="static")
    assert state["budget_status"]["provider_calls"]["known"] == 0
    assert state["budget_status"]["provider_calls"]["unknown_receipts"] == 0
    conflict = report(project, resource_usage={"provider_calls": 0}, provider_execution={"provider_calls": 1})
    state = investigations.link_audit(profile, repo, iid, conflict["audit_id"], request_id="conflict")
    assert state["budget_status"]["provider_calls"]["unknown_receipts"] == 1


def test_authorized_directory_is_in_audit_context(project):
    repo, profile = project
    root_case = start(project)
    assert investigations.audit_context(profile, repo, root_case["id"])["authorized_directory"] == "."
    nested = investigations.create(profile, repo / "src", "src", authorized=True, hypothesis="h", contract="c")
    assert investigations.audit_context(profile, repo, nested["id"])["authorized_directory"] == "src"


def test_completed_investigation_stays_readable_without_starting_a_review(project):
    repo, profile = project
    iid = start(project)["id"]
    event = {"type": "complete", "reason": "Evidence reviewed"}
    state = investigations.update(profile, repo, iid, event, request_id="complete")
    assert state["status"] == "completed" and state["completion_reason"] == event["reason"]
    assert investigations.update(profile, repo, iid, event, request_id="complete") == state
    assert investigations.get(profile, iid)["status"] == "completed"
    assert investigations.resume(profile, repo, iid)["completion_reason"] == event["reason"]
    assert investigations.export_state(profile, repo, iid)["status"] == "completed"
    assert investigations.list_for_repo(profile, repo)[0]["status"] == "completed"
    with pytest.raises(ValueError, match="completed"):
        investigations.audit_context(profile, repo, iid)
    with pytest.raises(ValueError, match="completed"):
        with audit_attempt(profile, selection_id="selection", commit=state["commit"], provider="fixture", model="fixture",
                           started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
            investigations.register_attempt(profile, repo, iid, aid, request_id=aid)
    reopened = investigations.update(profile, repo, iid, {"type": "resume"}, request_id="reopen")
    assert reopened["status"] == "active" and reopened["completion_reason"] == ""
    assert any(revision["event"] == event for revision in reopened["revisions"])


def test_completed_investigation_requires_a_reason(project):
    repo, profile = project
    iid = start(project)["id"]
    with pytest.raises(ValueError):
        investigations.update(profile, repo, iid, {"type": "complete", "reason": ""}, request_id="invalid")
    assert investigations.get(profile, iid)["status"] == "active"


@pytest.mark.parametrize("field, pattern", [("targets", "src/item{}.py"), ("configs", "item{}.json")])
def test_case_rejects_unusable_path_counts_without_losing_previous_context(project, field, pattern):
    from anaconda_harness import hypothesis, snapshot

    repo, profile = project
    limit = hypothesis.MAX_TARGETS if field == "targets" else hypothesis.MAX_CONFIGS
    paths = [pattern.format(i) for i in range(limit + 1)]
    for path in paths:
        (repo / path).write_text("{}\n", encoding="utf-8")
    git(repo, "add", *paths)
    git(repo, "commit", "-qm", "boundary")
    iid = start(project)["id"]

    def set_paths(values, request_id):
        event = {"type": "set", "fields": {field: values, "next_action": request_id}}
        return investigations.update(profile, repo, iid, event, request_id=request_id)

    saved = set_paths(paths[:-1], "valid")
    with pytest.raises(ValueError, match=field):
        set_paths(paths, "excess")
    restored = investigations.resume(profile, repo, iid)
    assert restored["revisions"] == saved["revisions"]
    assert restored["next_action"] == "valid"
    context = investigations.audit_context(profile, repo, iid)
    selected, _ = hypothesis.selection_context(
        repo, snapshot.inventory(repo, context["scope"]), context["targets"], context["configs"],
        profile, 32_000, lambda files: str(files))
    assert set(paths[:-1]) <= selected.keys()


def test_case_checks_all_paths_once_against_the_recorded_commit(project, monkeypatch):
    from anaconda_harness import snapshot

    repo, profile = project
    extra = "src/ação extra.py"
    (repo / extra).write_text("sample = 2\n", encoding="utf-8")
    git(repo, "add", extra)
    git(repo, "commit", "-qm", "literal path")
    case = start(project)
    refs = [{"path": path, "oid": git(repo, "rev-parse", "HEAD:" + path), "start_line": 1, "end_line": 1}
            for path in ("config.json", extra, "src/a.py", extra)]
    (repo / extra).unlink()
    fields = {"sources": refs, "targets": ["src/a.py", extra], "configs": ["config.json"]}
    original = snapshot._run
    checks = []

    def counted(root, args, *params, **options):
        if args[0] == "cat-file" or args[0] == "rev-parse" and args[-1].startswith(case["commit"] + ":"):
            checks.append(args[0])
        return original(root, args, *params, **options)

    monkeypatch.setattr(snapshot, "_run", counted)
    state = investigations.update(profile, repo, case["id"], {"type": "set", "fields": fields}, request_id="many")
    assert all(state[key] == value for key, value in fields.items())
    assert len(checks) == 1  # All the paths share one Git deadline on Windows too.


@pytest.mark.parametrize("invalid", ["missing", "directory", "wrong_oid", "conflicting_oid", "newline"])
def test_invalid_investigation_path_in_a_batch_keeps_the_previous_revision(project, invalid):
    repo, profile = project
    case = start(project)
    ref = {"path": "src/a.py", "oid": git(repo, "rev-parse", "HEAD:src/a.py"), "start_line": 1, "end_line": 1}
    other = git(repo, "rev-parse", "HEAD:config.json")
    fields = {"targets": ["src/a.py"], "configs": ["config.json"], "sources": [ref], "next_action": "new"}
    if invalid == "wrong_oid":
        ref["oid"] = other
    elif invalid == "conflicting_oid":
        fields["sources"].append({**ref, "oid": other})
    else:
        fields["targets"].append({"missing": "src/absent.py", "directory": "src", "newline": "src/a.py\nHEAD"}[invalid])
    with pytest.raises(ValueError):
        investigations.update(profile, repo, case["id"], {"type": "set", "fields": fields}, request_id="invalid")
    assert investigations.get(profile, case["id"]) == case


@pytest.mark.parametrize("problem", ["missing", "truncated", "duplicate", "nonblob", "invalid_id", "timeout"])
def test_incomplete_git_metadata_never_saves_part_of_a_case(project, monkeypatch, problem):
    from anaconda_harness import snapshot

    repo, profile = project
    case = start(project)
    original = snapshot._run

    def damaged(root, args, *params, **options):
        if args[0] != "cat-file":
            return original(root, args, *params, **options)
        if problem == "timeout":
            raise ValueError("Git operation timed out")
        first, last = original(root, args, *params, **options).splitlines(keepends=True)
        return first + {"missing": b"", "truncated": last.rstrip(), "duplicate": last * 2,
                        "nonblob": last.replace(b"blob", b"tree"), "invalid_id": b"bad blob\n"}[problem]

    monkeypatch.setattr(snapshot, "_run", damaged)
    event = {"type": "set", "fields": {"targets": ["src/a.py"], "configs": ["config.json"], "next_action": "new"}}
    with pytest.raises(ValueError, match="timed out" if problem == "timeout" else "blob"):
        investigations.update(profile, repo, case["id"], event, request_id="incomplete")
    assert investigations.get(profile, case["id"]) == case
