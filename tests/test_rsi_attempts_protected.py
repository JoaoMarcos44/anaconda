"""Inspect RSI attempts in a synthetic protected profile without exposing private data."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, encrypted_profile, ledger, profile_cli, rsi
from tests.test_encrypted_rsi_history import password as password
from tests.test_rsi_attempts_cli import COMMIT, FREE_ID, PRIVATE, REQUEST, decide, runs as runs, snapshot


def _append_latest(profile):
    start = rsi.record(profile, "inicio", {"nota": PRIVATE})
    base = rsi.record(profile, "base", {"commit": COMMIT})
    completed = ledger.record_patch(profile, commit_base=COMMIT, request_sha256=REQUEST,
                                    rsi_start_sha256=start)
    decide(profile, completed, "VALIDADO", outcomes={"origem": "rsi", "diario_anterior": base,
                                                    "motivos": [PRIVATE]},
           receipt={"provider_calls": 1, "estimated_cost_usd": 0.8})
    rsi.record(profile, "ciclo", {"patch_id": completed, "estado": "VALIDADO", "tokens": 5,
                                  "custo_usd": 0.01, "motivos": [PRIVATE]})
    pending = ledger.record_patch(profile, commit_base=COMMIT, request_sha256=REQUEST,
                                  rsi_start_sha256=start)
    decide(profile, pending, "REJEITADO", outcomes={"uso": {"input_tokens": 40}, "motivos": [PRIVATE]},
           receipt={"provider_calls": 2, "estimated_cost_usd": 0.25, "usage_source": "assistant_message"})
    rsi.record(profile, "fim", {"ciclos": 1, "tokens": 55, "custo_usd": 0.1, "parada": "prazo"})
    return {"latest_completed": completed, "latest_pending": pending}


@pytest.fixture
def history(runs):
    profile, ids = runs
    return profile, {**ids, **_append_latest(profile)}


def _args(profile):
    return ["rsi", "status", "--ledger-dir", str(profile), "--run", "latest", "--attempts", "--format", "json"]


def _assert_latest(data, ids):
    assert data["status"] == "verified"
    run = data["run"]
    assert (run["start_seq"], run["tokens"], run["cost_usd"]) == (10, 55, 0.1)
    attempts = run["attempts"]
    assert (attempts["total"], attempts["with_cycle"], attempts["without_cycle"], attempts["unmatched_cycles"]) == (
        2, 1, 1, 0)
    recent = {item["patch_id"]: item for item in attempts["recent"]}
    assert set(recent) == {ids["latest_completed"], ids["latest_pending"]}
    completed, pending = recent[ids["latest_completed"]], recent[ids["latest_pending"]]
    assert (completed["state"], completed["cycle_seq"], completed["tokens"], completed["cost_usd"],
            completed["provider_calls"]) == ("VALIDADO", 12, 5, 0.01, 1)
    assert (pending["state"], pending["cycle_seq"], pending["tokens"], pending["cost_usd"],
            pending["provider_calls"]) == ("REJEITADO", None, None, 0.25, 2)


def test_latest_attempts_survive_protection_and_repeated_read_only_status(history, password, capsys, monkeypatch):
    profile, ids = history
    prompt = Mock(return_value=password)
    monkeypatch.setattr(profile_cli, "_password", prompt)
    assert cli.main(_args(profile)) == 0
    out, err = capsys.readouterr()
    assert not err
    expected = json.loads(out)
    _assert_latest(expected, ids)
    prompt.assert_not_called()

    encrypted_profile.protect(profile, password)
    assert encrypted_profile.protected(profile) and not rsi.journal_path(profile).exists()
    before = snapshot(profile)
    for count in (1, 2):
        assert cli.main(_args(profile)) == 0
        out, err = capsys.readouterr()
        assert not err and json.loads(out) == expected
        assert all(marker not in out for marker in (PRIVATE, FREE_ID, ids["completed"], ids["proposed"], ids["other"]))
        assert prompt.call_count == count
        assert snapshot(profile) == before and not rsi.journal_path(profile).exists()


def test_latest_attempts_written_after_protection_remain_linked(runs, password, capsys, monkeypatch):
    profile, ids = runs
    encrypted_profile.protect(profile, password)
    with encrypted_profile.unlock(profile, password):
        ids = {**ids, **_append_latest(profile)}
    before = snapshot(profile)
    prompt = Mock(return_value=password)
    monkeypatch.setattr(profile_cli, "_password", prompt)

    assert cli.main(_args(profile)) == 0
    out, err = capsys.readouterr()
    assert not err
    _assert_latest(json.loads(out), ids)
    assert all(marker not in out for marker in (PRIVATE, FREE_ID, ids["completed"], ids["other"]))
    prompt.assert_called_once()
    assert snapshot(profile) == before and not rsi.journal_path(profile).exists()


@pytest.mark.parametrize("corrupted", ["latest_completed", "latest_pending"], ids=["matched-cycle", "without-cycle"])
def test_corrupted_protected_patch_releases_no_partial_report_or_private_content(
    history, password, capsys, monkeypatch, corrupted,
):
    profile, ids = history
    encrypted_profile.protect(profile, password)
    prompt = Mock(return_value=password)
    monkeypatch.setattr(profile_cli, "_password", prompt)

    assert cli.main(_args(profile)) == 0
    out, err = capsys.readouterr()
    assert not err
    _assert_latest(json.loads(out), ids)

    with encrypted_profile.unlock(profile, password):
        store = ledger._store(profile)
        with store.connect() as conn, store.transaction(conn):
            updated = conn.execute("UPDATE anaconda_patches SET transicoes=? WHERE id=?",
                                   ("ACF1:corrupted", ids[corrupted]))
            assert updated.rowcount == 1
    before = snapshot(profile)
    assert cli.main(_args(profile)) != 0
    out, err = capsys.readouterr()
    assert out.strip() or err.strip()
    if out.strip():
        error = json.loads(out)
        assert error.get("status") != "verified"
        assert not {"run", "attempts", "recent", "total", "last_sha256"} & error.keys()
    assert all(marker not in out + err for marker in (PRIVATE, FREE_ID, *ids.values()))
    assert prompt.call_count == 2
    assert snapshot(profile) == before and not rsi.journal_path(profile).exists()
