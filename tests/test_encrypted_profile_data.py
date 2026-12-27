"""Synthetic profiles keep their policies, receipts and decisions through SQLCipher migration."""
from contextlib import closing, nullcontext
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

import pytest
from review_ledger.models import LedgerError
from review_ledger.storage import SCHEMA_VERSION

from anaconda_harness import (
    inspection, investigations, ledger, ledger_patches, ledger_schema, moved_profile, policy, rsi, session_state, workflow,
)
from anaconda_harness.experiment_data import fixture_repository


DB = "review-ledger.sqlite3"
PATH = "src/total.py"
FILES = {PATH: "total = 5\n", "src/rate.py": "rate = 2\n", "other/lib.py": "units = 4\n"}
DIFF = ("diff --git a/src/total.py b/src/total.py\n--- a/src/total.py\n+++ b/src/total.py\n"
        "@@ -1 +1 @@\n-total = 5\n+total = 6\n")


def _digest(text):
    return sha256(text.encode()).hexdigest()


def _report(repo, commit, summary):
    return {
        "repository": str(repo.resolve()), "commit": commit, "scope": "src", "summary": summary,
        "provider": "fixture", "model": "fixture-model", "selection_id": _digest(summary),
        "started_at": "2025-01-01T00:00:00Z", "finished_at": "2025-01-01T00:00:01Z",
        "coverage": {"submitted": [PATH], "digests": {PATH: _digest(FILES[PATH])}, "git_blobs": {PATH: "c" * 40}},
        "findings": [{"path": PATH, "line": 1, "quote": "total = 5", "observation": "Total diário.",
                      "recommendation": "Conferir a soma."}],
    }


def _record(data, report):
    binding = {field: report[field] for field in ("selection_id", "commit", "provider", "model", "started_at")}
    with ledger.audit_attempt(data, **binding) as attempt:
        saved = ledger.save(data, report, attempt_id=attempt)
    return saved


def _migrate(data, password):
    from anaconda_harness.encrypted_profile import protect, protected

    path = data / DB
    assert not protected(data) and path.read_bytes().startswith(b"SQLite format 3\x00")
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        assert conn.execute("SELECT count(*) FROM ledger_meta").fetchone()[0] > 0
    assert protect(data, password) is None
    assert protected(data)
    with pytest.raises(sqlite3.DatabaseError), closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.execute("SELECT count(*) FROM ledger_meta").fetchone()


@pytest.fixture(params=["sqlite", "sqlcipher"])
def migrate(request):
    """Exercise exactly the same profile operations on both supported stores."""
    def prepare(data):
        if request.param == "sqlite":
            return nullcontext
        password = "Café d'avril " + uuid4().hex
        _migrate(data, password)
        from anaconda_harness.encrypted_profile import unlock
        return lambda location=data: unlock(location, password)
    return prepare


def test_two_projects_keep_policy_history_and_checkpoints_after_reopen(tmp_path, migrate):
    repo, other, data = tmp_path / "loja", tmp_path / "filial", tmp_path / "memória compartilhada"
    commit = fixture_repository(repo, FILES, "shop")
    second = fixture_repository(other, FILES, "branch")
    initial = policy.set_policy(data, repo, ["src"], ["src/rate.py"], False)
    separate = policy.set_policy(data, other, ["src", "other"], [], True)
    original = _record(data, _report(repo, commit, "Conferência da manhã."))
    foreign = _record(data, _report(other, second, "Conferência da filial."))
    audit = original["audit_id"]
    fid = original["findings"][0]["finding_id"]
    decision = workflow.transition(data, fid, "UNDER_REVIEW", "Conferir totais.", repository=repo)
    session_state.checkpoint(data, repo, "src", "fixture-model", 500, audit_id=audit, objective="Conferir as somas.")
    checkpoint = session_state.resume(data, repo)
    attempts = ledger.recent_attempts(data)
    document = inspection.audit_markdown(data, original)
    assert len(attempts) == 2 and {r["audit_id"] for r in attempts} == {audit, foreign["audit_id"]}
    assert all(r["state"] == "completed" and r["receipt_integrity"]["status"] == "verified" for r in attempts)
    assert checkpoint["objective"] == "Conferir as somas." and not checkpoint["stale"]

    reopen = migrate(data)
    with reopen():
        assert policy.policy_for(data, repo) == initial and policy.policy_for(data, other) == separate
        assert list(policy.permitted_inventory(data, repo, "src").entries) == [PATH]
        assert inspection.repository_report(data, repo, audit, directory=repo) == original
        assert inspection.audit_markdown(data, original) == document
        assert ledger.recent_attempts(data) == attempts
        assert workflow.status(data, fid, repository=repo) == decision
        assert workflow.prior_coverage(data, str(repo)) == original["coverage"]["digests"]
        assert workflow.prior_git_blobs(data, str(repo), [PATH]) == original["coverage"]["git_blobs"]
        assert session_state.resume(data, repo) == checkpoint
        with pytest.raises(ValueError, match="repositório"):
            inspection.repository_report(data, other, audit)
        with pytest.raises(ValueError, match="transition"):
            workflow.transition(data, fid, "PATCHED", "Em revisão.", repository=repo)
        assert workflow.status(data, fid) == decision
        updated = workflow.transition(data, fid, "SUPPORTED", "Total conferido.", repository=repo)
        recent = _record(data, _report(repo, commit, "Conferência da tarde."))
        assert recent["findings"][0]["finding_id"] == fid
        replacement = policy.set_policy(data, repo, ["other"], [], False)

    with reopen():
        assert ledger.load(data, audit) == original and ledger.load(data, recent["audit_id"]) == recent
        assert workflow.status(data, fid) == updated and len(updated["history"]) == 2
        assert [row["audit_id"] for row in inspection.history(data, repo)] == [recent["audit_id"], audit]
        assert [row["audit_id"] for row in inspection.history(data, other)] == [foreign["audit_id"]]
        assert policy.policy_for(data, repo) == replacement and policy.policy_for(data, other) == separate
        with pytest.raises(ValueError, match="policy"):
            session_state.resume(data, repo)
        policy.set_policy(data, repo, ["src"], ["src/rate.py"], False)
        assert session_state.resume(data, repo) == checkpoint
        receipts = ledger.recent_attempts(data)
        assert len(receipts) == 3 and {r["audit_id"] for r in receipts} == {audit, foreign["audit_id"], recent["audit_id"]}
        assert all(r["receipt_integrity"]["status"] == "verified" for r in receipts)


def test_proposals_retain_seals_and_rollback_invalid_transitions(tmp_path, migrate):
    data = tmp_path / "data"
    commit = "a" * 40
    request = _digest("Conferir total")
    pid = ledger.record_patch(data, commit_base=commit, request_sha256=request, diff_sha256=_digest(DIFF), files=[PATH])
    proposed = ledger.patch_record(data, pid)
    assert proposed["estado"] == "PROPOSTO" and ledger.verify_patch(proposed)["status"] == "verified"
    reopen = migrate(data)
    with reopen():
        assert ledger.patches(data) == [proposed]
        reviewed = ledger.transition_patch(data, pid, "VALIDADO", expected_state="PROPOSTO",
                                           outcomes={"diff": DIFF, "testes_solicitados": []})
        ledger_patches.record_verification(data, pid, reviewed["selo"]["root"], base=1, candidate=0)
        verified = ledger.patch_record(data, pid)
        assert verified["desfechos"]["ultima_verificacao"]["candidato"] == 0
        assert verified["selo"] != reviewed["selo"]
        with pytest.raises(ValueError):
            ledger_patches.record_verification(data, pid, reviewed["selo"]["root"], base=1, candidate=0)
        assert ledger.patch_record(data, pid) == verified
        with pytest.raises(RuntimeError, match="interrupção local"):
            with ledger.patch_attempt(data, commit_base=commit, request_sha256=request) as interrupted:
                raise RuntimeError("interrupção local")
    with reopen():
        rejected, restored = ledger.patches(data)
        assert restored == verified and ledger.verify_patch(restored)["status"] == "verified"
        assert rejected["id"] == interrupted and rejected["estado"] == "REJEITADO"
        assert ledger.verify_patch(rejected)["status"] == "verified"
        discarded = ledger.transition_patch(data, pid, "DESCARTADO", expected_state="VALIDADO")
        assert [row["estado"] for row in discarded["transicoes"]] == ["PROPOSTO", "VALIDADO", "DESCARTADO"]
    with reopen():
        assert ledger.patch_record(data, pid) == discarded
        assert ledger.verify_patch(discarded)["status"] == "verified"


def _metrics(*_):
    case = {"completo": True, "recall_essenciais": 1, "precisao_relevantes": 1, "bytes": 8}
    totals = {"casos": 1, "completos": 1, "recall_essenciais_medio": 1, "precisao_relevantes_media": 1,
              "bytes_total": 8, "falhas": 0}
    return {"casos": [{"id": "example", "bracos": {"anaconda": case}}],
            "agregados": {"geral": {"anaconda": totals}}}


def test_declined_cycle_keeps_the_proposal_and_accounting_after_reopen(tmp_path, migrate, monkeypatch):
    repo, data, dev = tmp_path / "project", tmp_path / "profile", tmp_path / "cases"
    commit = fixture_repository(repo, {**FILES, rsi.EVALUATOR: "# fixture\n"}, "initial")
    policy.set_policy(data, repo, ["src"], [], False)
    (dev / "casos" / "example").mkdir(parents=True)
    (dev / "casos.jsonl").write_text('{"id":"example"}\n', encoding="utf-8")
    (dev / "casos" / "example" / "total.py").write_bytes(FILES[PATH].encode())
    rsi.seal_dataset(dev)
    reviewed = []

    def decline(diff, digest):
        reviewed.append((diff, digest))
        return False

    def unexpected(*args, **kwargs):
        pytest.fail("a declined change must never be applied or run")

    monkeypatch.setattr(rsi, "_apply_checked", unexpected)
    monkeypatch.setattr(rsi, "_run_timed", unexpected)
    reopen = migrate(data)
    with reopen():
        result = rsi.execute_cycle(
            repo, dev, generate_patch=lambda _: rsi.Proposal(DIFF, tokens=7, cost_usd=0.02), evaluate=_metrics,
            approve_patch=decline, budget=rsi.Budget(1, 100, 1.0, 60), data_dir=data, expected_commit=commit,
        )
        cycle, = result.cycles
        assert reviewed == [(DIFF, _digest(DIFF))]
        assert (result.stop, result.tokens, result.cost_usd) == ("max_ciclos", 7, 0.02)
        assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.REVIEW_REJECTED,)
        assert (repo / PATH).read_bytes() == FILES[PATH].encode()
    with reopen():
        saved, = ledger.patches(data)
        assert saved["id"] == cycle.patch_id and saved["estado"] == cycle.state
        assert saved["commit_base"] == commit and saved["diff_sha256"] == _digest(DIFF)
        assert ledger.verify_patch(saved)["status"] == "verified"
        outcomes = saved["desfechos"]
        assert outcomes["diff"] == DIFF and outcomes["tokens"] == 7 and outcomes["custo_usd"] == 0.02
        journal = rsi.journal_path(data)
        assert rsi.verify_journal(journal) == 4
        with rsi.journal_stream(journal) as stream:
            start, base, entry, end = [json.loads(line) for line in stream]
        assert [row["tipo"] for row in (start, base, entry, end)] == ["inicio", "base", "ciclo", "fim"]
        assert base["hash"] == outcomes["diario_anterior"] and entry["dados"]["patch_id"] == cycle.patch_id
        assert end["dados"]["tokens"] == 7 and end["dados"]["custo_usd"] == 0.02


def _locked(operation, *args, **kwargs):
    with pytest.raises(LedgerError) as refused:
        operation(*args, **kwargs)
    assert refused.value.code == "profile_locked"


def test_lock_and_failed_open_never_return_or_overwrite_a_history(tmp_path):
    from anaconda_harness.encrypted_profile import protected, unlock

    repo, data = tmp_path / "local", tmp_path / "histórico"
    assert not protected(data) and not data.exists()
    commit = fixture_repository(repo, FILES, "original")
    marker = "Folha" + uuid4().hex[:12]
    password = uuid4().hex[:15]
    report = _report(repo, commit, marker)
    saved = ledger.save(data, report)
    choice = policy.set_policy(data, repo, ["src"], ["src/rate.py"], False)
    assert marker.encode() in (data / DB).read_bytes()
    _migrate(data, password)
    original = (data / DB).read_bytes()
    _locked(ledger.load, data, saved["audit_id"])
    _locked(ledger.save, data, report)
    _locked(inspection.history, data, repo)
    _locked(policy.policy_for, data, repo)
    _locked(policy.set_policy, data, repo, ["."], [], True)
    _locked(ledger.patches, data)
    wrong = uuid4().hex
    with pytest.raises(LedgerError) as denied:
        with unlock(data, wrong):
            pytest.fail("an invalid password opened the profile")
    assert denied.value.code == "profile_authentication"
    if wrong in str(denied.value):
        pytest.fail("the authentication error reproduced the input")
    _locked(ledger.load, data, saved["audit_id"])
    assert (data / DB).read_bytes() == original

    with pytest.raises(RuntimeError, match="fim da sessão"):
        with unlock(data, password):
            assert policy.policy_for(data, repo) == choice
            assert ledger.load(data, saved["audit_id"]) == saved
            with ledger._store(data).read_only() as conn:
                assert conn.execute("PRAGMA cipher_version").fetchone()[0]
                assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
                assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
                assert not conn.execute("PRAGMA foreign_key_check").fetchall()
            raise RuntimeError("fim da sessão")
    _locked(policy.policy_for, data, repo)
    assert protected(data)
    with unlock(data, password):
        assert ledger.load(data, saved["audit_id"]) == saved
    for path in data.rglob("*"):
        if path.is_file():
            contents = path.read_bytes()
            if any(word.encode() in contents for word in (marker, password, wrong)):
                pytest.fail("a profile file retained unprotected fixture data")


def test_unlock_is_scoped_to_the_profile_even_for_equivalent_passwords(tmp_path, monkeypatch):
    from anaconda_harness.encrypted_profile import unlock

    first, second = tmp_path / "a", tmp_path / "b"
    repo = tmp_path / "loja"
    commit = fixture_repository(repo, FILES, "source")
    password = uuid4().hex
    originals = {}
    for data in (first, second):
        originals[data] = ledger.save(data, _report(repo, commit, "Relatório " + data.name))
        _migrate(data, password)
    monkeypatch.chdir(tmp_path)
    for current, other in ((first, second), (second, first)):
        with unlock(Path(current.name), password):
            assert ledger.load(current, originals[current]["audit_id"]) == originals[current]
            _locked(inspection.history, other, repo)
        _locked(inspection.history, current, repo)


def test_confirmed_project_move_preserves_the_encrypted_profile(tmp_path, migrate):
    source = tmp_path / "antiga"
    commit = fixture_repository(source, FILES, "move")
    data = source / ".anaconda"
    saved = ledger.save(data, _report(source, commit, "Fevereiro"))
    choice = policy.set_policy(data, source, ["src"], ["src/rate.py"], False)
    session_state.checkpoint(data, source, "src", "fixture-model", 1000, audit_id=saved["audit_id"])
    reopen = migrate(data)
    destination = source.rename(tmp_path / "unidade nova")
    current = destination / ".anaconda"
    with reopen(current):
        with pytest.raises(LedgerError) as unavailable:
            inspection.history(current, destination)
        assert unavailable.value.code == "profile_mismatch"
        previous = moved_profile.origin(current)
        assert previous and previous.base == str(source.resolve())
        moved_profile.adopt(current, previous)
        assert moved_profile.origin(current) is None
    with reopen(current):
        assert inspection.repository_report(current, destination, saved["audit_id"], directory=destination) == saved
        assert policy.policy_for(current, destination) == choice
        resumed = session_state.resume(current, destination)
        assert resumed["audit_id"] == saved["audit_id"] and resumed["current_commit"] == commit
        assert workflow.prior_coverage(current, str(destination)) == saved["coverage"]["digests"]


def test_migrate_older_store_then_upgrade_only_on_a_write(tmp_path, migrate):
    repo, data = tmp_path / "loja", tmp_path / "histórico #2"
    commit = fixture_repository(repo, FILES, "previous")
    store = ledger._store(data)
    data.mkdir()
    legacy = SCHEMA_VERSION - 1
    with closing(sqlite3.connect(store.path)) as conn, conn:
        for version in range(1, legacy + 1):
            store._migration(conn, version)
        conn.execute("INSERT INTO ledger_meta VALUES ('profile_key', ?)", (store.profile_key,))
        conn.execute(f"PRAGMA user_version={legacy}")
        conn.execute("PRAGMA application_id=3451")
        ledger_schema.migrate(conn, "policy")
        conn.execute("INSERT INTO anaconda_scope_policy VALUES (?, ?, ?, ?)",
                     (policy.repository_key(str(repo.resolve())), '["src"]', '["src/rate.py"]', 0))
    expected = policy.policy_for(data, repo)
    assert expected.configured and not expected.allow_send and not expected.includes("src/rate.py")
    reopen = migrate(data)
    with reopen():
        assert policy.policy_for(data, repo) == expected and inspection.history(data, repo) == []
        with store.read_only() as conn:
            assert conn.execute("PRAGMA application_id").fetchone()[0] == 3451
            assert conn.execute("PRAGMA user_version").fetchone()[0] == legacy
        saved = ledger.save(data, _report(repo, commit, "Primeira gravação após conversão."))
    with reopen():
        assert ledger.load(data, saved["audit_id"]) == saved
        assert policy.policy_for(data, repo) == expected
        with store.read_only() as conn:
            assert conn.execute("PRAGMA application_id").fetchone()[0] == 3451
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_protect_new_profile_then_resume_a_paused_case_and_receipt(tmp_path):
    from anaconda_harness.encrypted_profile import protect, protected, unlock

    repo, data = tmp_path / "loja", tmp_path / "new"
    commit = fixture_repository(repo, FILES, "case")
    with pytest.raises(LedgerError) as short:
        protect(data, uuid4().hex[:14])
    assert short.value.code == "profile_passphrase" and not (data / DB).exists()
    password = uuid4().hex
    protect(data, password)
    assert protected(data)
    with unlock(data, password):
        assert ledger.recent_attempts(data) == [] and inspection.history(data, repo) == []
        policy.set_policy(data, repo, ["src"], [], False)
        case = investigations.create(data, repo, "src", authorized=True,
                                     hypothesis="Conferir o total.", contract="Somar as parcelas.")
        paused = investigations.update(data, repo, case["id"], {
            "type": "pause", "stop_reason": "Intervalo", "next_action": "Retomar soma.",
        }, request_id="pause")
        with ledger.conversation_receipt(data, provider="fixture", model="fixture-model", commit=commit,
                                         selection_id=None) as (rid, execution):
            execution.update(prompt_bytes=72, elapsed_ms=14, provider_calls=0)
        receipt, = ledger.recent_attempts(data, rid)
        assert receipt["state"] == "completed" and receipt["provider_execution"]["prompt_bytes"] == 72
        assert receipt["kind"] == "conversation" and receipt["audit_id"] is None and receipt["receipt_seal"]
    _locked(ledger.recent_attempts, data)
    _locked(investigations.list_for_repo, data, repo)
    with unlock(data, password):
        assert ledger.recent_attempts(data, rid) == [receipt]
        restored = investigations.resume(data, repo, case["id"])
        assert not restored["stale"] and restored["status"] == paused["status"] == "paused"
        assert restored["next_action"] == "Retomar soma."
        active = investigations.update(data, repo, case["id"], {"type": "resume"}, request_id="resume")
        assert active["status"] == "active" and len(active["revisions"]) == len(paused["revisions"]) + 1
        assert inspection.history(data, repo) == []
