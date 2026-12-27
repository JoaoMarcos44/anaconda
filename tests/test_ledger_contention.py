"""Concurrent clients share a synthetic profile, without a provider or a repository."""
from concurrent.futures import ThreadPoolExecutor
import errno
import os
from threading import Barrier

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import ledger, ledger_patches, ledger_store, locking


ATTEMPT = dict(provider="fixture", model="example", selection_id="selection", commit="a" * 40,
               started_at="2026-01-01T00:00:00+00:00")
PATCH = dict(commit_base=ATTEMPT["commit"], request_sha256="b" * 64)


def report(profile, digest="c"):
    return {**ATTEMPT, "repository": str(profile), "scope": "src", "finished_at": "2026-01-01T00:01:00+00:00",
            "coverage": {"digests": {"src/app.py": digest * 64}, "git_blobs": {"src/app.py": digest * 40}},
            "findings": [{"path": "src/app.py", "line": 3, "quote": "return data[0]",
                          "observation": f"Empty list {digest}", "recommendation": "Check length."}]}


def together(*actions):
    ready = Barrier(len(actions), timeout=20)

    def run(action):
        ready.wait()
        return action()

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        return list(pool.map(run, actions))


def hold_writer(conn):
    """A second client starts writing after the result is durable, before the first context exits."""
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO ledger_meta VALUES ('other-client', 'pending')")


def test_completed_audit_does_not_need_another_writer_lock(tmp_path):
    with ledger._store(tmp_path).connect() as writer:
        with ledger.audit_attempt(tmp_path, **ATTEMPT) as attempt:
            saved = ledger.save(tmp_path, report(tmp_path), attempt_id=attempt)
            hold_writer(writer)
        assert writer.in_transaction
        assert ledger.load(tmp_path, saved["audit_id"]) == saved
        row, = ledger.recent_attempts(tmp_path, attempt)
        assert row["state"] == "completed" and row["audit_id"] == saved["audit_id"]
        assert row["receipt_integrity"]["status"] == "verified"
        writer.rollback()


@pytest.mark.parametrize("decision", ["VALIDADO", "REJEITADO"])
def test_decided_patch_does_not_need_another_writer_lock(tmp_path, decision):
    with ledger._store(tmp_path).connect() as writer:
        with ledger.patch_attempt(tmp_path, **PATCH) as pid:
            decided = ledger.transition_patch(tmp_path, pid, decision)
            hold_writer(writer)
        assert writer.in_transaction
        assert ledger.patch_record(tmp_path, pid) == decided
        assert ledger.verify_patch(decided)["status"] == "verified"
        writer.rollback()


def test_console_never_waits_for_itself_through_another_spelling(tmp_path):
    profile = tmp_path / "perfil"
    alias = profile / ".." / profile.name

    def unexpected_wait():
        pytest.fail("the console would wait for its own lock")

    with locking.patient(), locking.audit_lock(profile):
        with pytest.raises(ValueError, match="Outro ANACONDA"), locking.audit_lock(alias, remaining=unexpected_wait):
            pytest.fail("the same profile was entered twice")
        with locking.audit_lock(tmp_path / "outro"):
            pass
    with locking.audit_lock(alias):
        pass


@pytest.mark.parametrize("busy_first", [False, True])
def test_a_lock_io_failure_is_not_reported_as_another_console(tmp_path, monkeypatch, busy_first):
    failures = ([BlockingIOError()] if busy_first else []) + [OSError(errno.EIO, "disk unavailable")]

    def take(handle):
        raise failures.pop(0)

    monkeypatch.setattr(locking, "_take", take)
    with pytest.raises(OSError) as error, locking.patient(), locking.audit_lock(tmp_path, remaining=lambda: len(failures)):
        pytest.fail("the lock was never acquired")
    assert error.value.errno == errno.EIO


@pytest.mark.parametrize("kind", ["audit", "patch"])
def test_just_in_time_result_survives_cleanup(tmp_path, monkeypatch, kind):
    # Commit on a second connection just before cleanup obtains its write transaction.
    begin = ledger_store._Store.begin
    winners = []

    def finish_first(store, conn):
        monkeypatch.setattr(ledger_store._Store, "begin", begin)
        if kind == "audit":
            winners.append(ledger.save(tmp_path, report(tmp_path), attempt_id=identifier))
        else:
            winners.append(ledger.transition_patch(tmp_path, identifier, "VALIDADO"))
        begin(store, conn)

    context = ledger.audit_attempt(tmp_path, **ATTEMPT) if kind == "audit" else ledger.patch_attempt(tmp_path, **PATCH)
    with context as identifier:
        monkeypatch.setattr(ledger_store._Store, "begin", finish_first)
    winner, = winners
    if kind == "audit":
        attempt, = ledger.recent_attempts(tmp_path)
        assert attempt["state"] == "completed" and attempt["audit_id"] == winner["audit_id"]
        assert attempt["receipt_integrity"]["status"] == "verified"
    else:
        assert ledger.patch_record(tmp_path, identifier) == winner


def test_older_report_without_a_provider_keeps_the_attempt_destination(tmp_path):
    legacy = report(tmp_path)
    del legacy["provider"]
    with ledger.audit_attempt(tmp_path, **ATTEMPT) as attempt:
        saved = ledger.save(tmp_path, legacy, attempt_id=attempt)
    row, = ledger.recent_attempts(tmp_path)
    assert row["provider"] == ATTEMPT["provider"] and row["audit_id"] == saved["audit_id"]


@pytest.mark.parametrize("field", ["provider", "model", "selection_id", "commit"])
def test_an_unrelated_report_cannot_complete_an_open_attempt(tmp_path, field):
    with ledger.audit_attempt(tmp_path, **ATTEMPT) as attempt:
        other = {**report(tmp_path), field: "different" if field != "commit" else "e" * 40}
        with pytest.raises(ValueError, match="tentativa"):
            ledger.save(tmp_path, other, attempt_id=attempt)
        assert ledger.recent_attempts(tmp_path, attempt)[0]["state"] == "started"
        saved = ledger.save(tmp_path, report(tmp_path, "d"), attempt_id=attempt)
    assert ledger.load(tmp_path, saved["audit_id"]) == saved


def test_one_report_wins_and_the_other_leaves_no_rows(tmp_path):
    with ledger.audit_attempt(tmp_path, **ATTEMPT) as attempt:
        def submit(digest):
            try:
                return ledger.save(tmp_path, report(tmp_path, digest), attempt_id=attempt)
            except ValueError as exc:
                assert "tentativa" in str(exc)
                return None

        results = together(lambda: submit("c"), lambda: submit("d"))
    assert results.count(None) == 1
    saved, = (result for result in results if result is not None)
    assert ledger.load(tmp_path, saved["audit_id"]) == saved
    row, = ledger.recent_attempts(tmp_path)
    assert row["audit_id"] == saved["audit_id"] and row["receipt_integrity"]["status"] == "verified"
    with ledger._store(tmp_path).connect() as conn:
        for table in ("audits", "audit_findings", "findings", "audit_seals", "provider_receipts"):
            assert conn.execute(f"SELECT count(*) FROM anaconda_{table}").fetchone()[0] == 1
        digest = saved["coverage"]["digests"]["src/app.py"]
        assert conn.execute("SELECT digest FROM anaconda_coverage").fetchone()[0] == digest
        blob, = conn.execute("SELECT oid, digest FROM anaconda_git_blobs")
        assert tuple(blob) == (saved["coverage"]["git_blobs"]["src/app.py"], digest)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_first_writers_initialize_a_single_profile_together(tmp_path):
    profile = tmp_path / ".anaconda"
    saved, pid = together(lambda: ledger.save(profile, report(tmp_path)),
                          lambda: ledger.record_patch(profile, **PATCH))
    assert ledger.load(profile, saved["audit_id"]) == saved
    assert ledger.patch_record(profile, pid)["estado"] == "PROPOSTO"
    assert (profile / ".gitignore").read_bytes() == b"*\n"
    with ledger._store(profile).connect() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_conditional_patch_decisions_cannot_overwrite_one_another(tmp_path):
    pid = ledger.record_patch(tmp_path, **PATCH)

    def decide(state):
        return ledger.transition_patch(tmp_path, pid, state, expected_state="PROPOSTO")

    results = together(lambda: decide("VALIDADO"), lambda: decide("REJEITADO"))
    assert results.count(None) == 1
    chosen, = (result for result in results if result is not None)
    assert ledger.patch_record(tmp_path, pid) == chosen
    assert [entry["estado"] for entry in chosen["transicoes"]] == ["PROPOSTO", chosen["estado"]]


def test_two_verifications_of_one_revision_cannot_both_win(tmp_path):
    pid = ledger.record_patch(tmp_path, **PATCH)
    proposal = ledger.transition_patch(tmp_path, pid, "VALIDADO", outcomes={"testes_solicitados": ["tests/"]})

    def verify():
        try:
            ledger_patches.record_verification(tmp_path, pid, proposal["selo"]["root"], base=None, candidate=0)
        except ValueError as exc:
            assert "mudou" in str(exc)
            return False
        return True

    assert sorted(together(verify, verify)) == [False, True]
    final = ledger.patch_record(tmp_path, pid)
    assert final["transicoes"] == proposal["transicoes"]
    assert final["desfechos"]["ultima_verificacao"]["candidato"] == 0


def test_aborted_patch_write_preserves_the_original_and_allows_retry(tmp_path):
    pid = ledger.record_patch(tmp_path, **PATCH)
    original = ledger.patch_record(tmp_path, pid)
    store = ledger._store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("""CREATE TRIGGER stop_patch AFTER UPDATE ON anaconda_patches
                        BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
    with pytest.raises(LedgerError) as error:
        ledger.transition_patch(tmp_path, pid, "VALIDADO", outcomes={"proposal": "new"})
    assert error.value.code == "integrity_conflict"
    assert ledger.patch_record(tmp_path, pid) == original
    with store.connect() as conn, store.transaction(conn):
        conn.execute("DROP TRIGGER stop_patch")
    accepted = ledger.transition_patch(tmp_path, pid, "VALIDADO")
    assert ledger.patch_record(tmp_path, pid) == accepted

@pytest.mark.parametrize("busy_first", [False, True])
def test_noncontention_permission_error_is_not_a_wait_condition(tmp_path, monkeypatch, busy_first):
    failures = ([BlockingIOError()] if busy_first else []) + [PermissionError(errno.EACCES, "denied")]

    def take(handle):
        raise failures.pop(0)

    monkeypatch.setattr(locking, "_take", take)
    with pytest.raises(PermissionError) as error, locking.patient(), locking.audit_lock(tmp_path, remaining=lambda: len(failures)):
        pytest.fail("a denied operation must not acquire the lock")
    assert error.value.errno == errno.EACCES and not failures


@pytest.mark.skipif(os.name != "nt", reason="the Windows CRT locks a byte of the shared file")
def test_lock_is_compatible_with_a_profile_held_by_an_older_windows_console(tmp_path):
    import msvcrt

    path = tmp_path / ".anaconda.lock"
    with path.open("x+b") as legacy:
        msvcrt.locking(legacy.fileno(), msvcrt.LK_NBLCK, 1)
        with pytest.raises(ValueError, match="Outro ANACONDA"):
            with locking.audit_lock(tmp_path):
                pytest.fail("a new session entered an old console's lock")
    with locking.audit_lock(tmp_path), path.open("r+b") as legacy:
        with pytest.raises(OSError):
            msvcrt.locking(legacy.fileno(), msvcrt.LK_NBLCK, 1)
    with path.open("r+b") as released:
        msvcrt.locking(released.fileno(), msvcrt.LK_NBLCK, 1)
