"""Inspect attempts associated with synthetic, locally verified RSI runs."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, ledger, rsi
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError
from tests.test_rsi import environment
from tests.test_rsi_provider_deadline import generator, run


COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40
REQUEST = "c" * 64
PRIVATE = "local_diagnostic_marker_482"
FREE_ID = "free_form_private_identifier_236"
GHOST = "patch_" + "f" * 32


def propose(profile, *, start=None, commit=COMMIT):
    fields = {"commit_base": commit, "request_sha256": REQUEST}
    if start is not None:
        fields["rsi_start_sha256"] = start
    return ledger.record_patch(profile, **fields)


def decide(profile, patch_id, state, *, outcomes=None, receipt=None):
    ledger.transition_patch(profile, patch_id, state, outcomes=outcomes,
                            provider_receipt=receipt, reason=PRIVATE)


def status(profile, capsys, *options):
    code = rsi.main_cli(["status", "--ledger-dir", str(profile), "--format", "json", *options])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def snapshot(profile):
    return {path.relative_to(profile).as_posix(): path.read_bytes()
            for path in profile.rglob("*") if path.is_file()}


@pytest.fixture
def runs(tmp_path):
    profile = tmp_path / "profile"
    start1 = rsi.record(profile, "inicio", {})
    base1 = rsi.record(profile, "base", {"commit": COMMIT})
    completed = propose(profile, start=start1)
    proposed = propose(profile, start=start1)
    interrupted = propose(profile, start=start1)
    decide(profile, completed, "REJEITADO",
           outcomes={"origem": "rsi", "diario_anterior": base1, "tokens": 999, "custo_usd": 0.99,
                     "motivos": [PRIVATE]},
           receipt={"provider_calls": 3, "estimated_cost_usd": 0.7})
    decide(profile, interrupted, "REJEITADO", outcomes={"uso": {"input_tokens": 40, "cached_input_tokens": 25}},
           receipt={"provider_calls": 2, "estimated_cost_usd": 0.25, "usage_source": "assistant_message"})
    rsi.record(profile, "ciclo", {"patch_id": completed, "estado": "REJEITADO",
                                  "tokens": 11, "custo_usd": 0.02, "motivos": [PRIVATE]})
    rsi.record(profile, "ciclo", {"patch_id": GHOST, "estado": "REJEITADO"})
    rsi.record(profile, "ciclo", {"patch_id": FREE_ID, "estado": "REJEITADO", "motivos": [PRIVATE]})
    rsi.record(profile, "abortado", {"ciclos": 3, "tokens": 135, "custo_usd": 0.4, "erro": "ProviderError"})
    start2 = rsi.record(profile, "inicio", {})
    base2 = rsi.record(profile, "base", {"commit": COMMIT})
    other = propose(profile, start=start2)
    decide(profile, other, "VALIDADO",
           outcomes={"origem": "rsi", "diario_anterior": base2, "tokens": 200, "custo_usd": 0.8},
           receipt={"provider_calls": 1, "estimated_cost_usd": 0.8})
    rsi.record(profile, "ciclo", {"patch_id": other, "estado": "VALIDADO", "tokens": 5, "custo_usd": 0.01})
    rsi.record(profile, "fim", {"ciclos": 1, "tokens": 55, "custo_usd": 0.1, "parada": "prazo"})
    return profile, {"completed": completed, "proposed": proposed, "interrupted": interrupted, "other": other}


def test_exact_run_links_keep_partial_receipts_and_official_totals_separate(runs, capsys):
    profile, ids = runs
    before = snapshot(profile)
    code, data, _ = status(profile, capsys, "--run", "0", "--attempts", "--limit", "10")
    assert code == 0 and data["status"] == "verified"
    run, attempts = data["run"], data["run"]["attempts"]
    assert (run["tokens"], run["cost_usd"]) == (135, 0.4)
    assert {key: attempts[key] for key in ("total", "with_cycle", "without_cycle", "unmatched_cycles")} == {
        "total": 3, "with_cycle": 1, "without_cycle": 2, "unmatched_cycles": 2,
    }
    assert [item["patch_id"] for item in attempts["recent"]] == [
        ids["completed"], ids["proposed"], ids["interrupted"],
    ]
    completed, proposed, interrupted = attempts["recent"]
    assert (completed["state"], completed["cycle_seq"], completed["tokens"], completed["cost_usd"],
            completed["provider_calls"]) == ("REJEITADO", 2, 11, 0.02, 3)
    assert (proposed["state"], proposed["cycle_seq"], proposed["tokens"], proposed["cost_usd"],
            proposed["provider_calls"]) == ("PROPOSTO", None, None, None, None)
    assert (interrupted["state"], interrupted["cycle_seq"], interrupted["tokens"], interrupted["cost_usd"],
            interrupted["provider_calls"]) == ("REJEITADO", None, None, 0.25, 2)
    serialized = json.dumps(data)
    assert PRIVATE not in serialized and FREE_ID not in serialized and ids["other"] not in serialized
    assert snapshot(profile) == before


def test_limit_does_not_hide_old_cycle_matches_or_mix_runs_with_same_head_and_request(runs, capsys):
    profile, ids = runs
    before = snapshot(profile)
    code, first, _ = status(profile, capsys, "--run", "0", "--attempts", "--limit", "1")
    assert code == 0 and first["run"]["recent"][0]["seq"] == 4
    attempts = first["run"]["attempts"]
    assert (attempts["total"], attempts["with_cycle"], attempts["without_cycle"], attempts["unmatched_cycles"]) == (
        3, 1, 2, 2)
    assert [item["patch_id"] for item in attempts["recent"]] == [ids["interrupted"]]

    code, latest, _ = status(profile, capsys, "--run", "latest", "--tentativas", "--limit", "2")
    assert code == 0 and latest["run"]["start_seq"] == 6
    assert (latest["run"]["tokens"], latest["run"]["cost_usd"]) == (55, 0.1)
    attempts = latest["run"]["attempts"]
    assert (attempts["total"], attempts["with_cycle"], attempts["without_cycle"], attempts["unmatched_cycles"]) == (
        1, 1, 0, 0)
    [item] = attempts["recent"]
    assert (item["patch_id"], item["state"], item["cycle_seq"], item["tokens"], item["cost_usd"],
            item["provider_calls"]) == (ids["other"], "VALIDADO", 8, 5, 0.01, 1)
    assert snapshot(profile) == before


def test_legacy_attempts_require_the_cycle_origin_previous_hash_and_base_commit(tmp_path, capsys):
    profile = tmp_path / "profile"
    rsi.record(profile, "inicio", {})
    previous = rsi.record(profile, "base", {"commit": COMMIT})
    matched = propose(profile)
    decide(profile, matched, "REJEITADO", outcomes={"origem": "rsi", "diario_anterior": previous})
    previous = rsi.record(profile, "ciclo", {"patch_id": matched, "estado": "REJEITADO", "tokens": 9})
    wrong_origin = propose(profile)
    decide(profile, wrong_origin, "REJEITADO", outcomes={"origem": "manual", "diario_anterior": previous})
    previous = rsi.record(profile, "ciclo", {"patch_id": wrong_origin, "estado": "REJEITADO"})
    wrong_hash = propose(profile)
    decide(profile, wrong_hash, "REJEITADO", outcomes={"origem": "rsi", "diario_anterior": "0" * 64})
    previous = rsi.record(profile, "ciclo", {"patch_id": wrong_hash, "estado": "REJEITADO"})
    wrong_commit = propose(profile, commit=OTHER_COMMIT)
    decide(profile, wrong_commit, "REJEITADO", outcomes={"origem": "rsi", "diario_anterior": previous})
    rsi.record(profile, "ciclo", {"patch_id": wrong_commit, "estado": "REJEITADO"})
    orphan = propose(profile)
    decide(profile, orphan, "REJEITADO", outcomes={"origem": "rsi", "diario_anterior": previous})
    rsi.record(profile, "fim", {"ciclos": 4, "tokens": 9, "custo_usd": 0, "parada": "prazo"})
    before = snapshot(profile)

    code, data, _ = status(profile, capsys, "--run", "0", "--attempts", "--limit", "10")
    assert code == 0
    attempts = data["run"]["attempts"]
    assert (attempts["total"], attempts["with_cycle"], attempts["without_cycle"], attempts["unmatched_cycles"]) == (
        1, 1, 0, 3)
    assert [(item["patch_id"], item["cycle_seq"]) for item in attempts["recent"]] == [(matched, 2)]
    assert PRIVATE not in json.dumps(data)
    assert snapshot(profile) == before


def test_incomplete_run_never_derives_official_totals_from_a_partial_receipt(tmp_path, capsys):
    profile = tmp_path / "profile"
    start = rsi.record(profile, "inicio", {})
    rsi.record(profile, "base", {"commit": COMMIT})
    patch_id = propose(profile, start=start)
    decide(profile, patch_id, "REJEITADO", outcomes={"uso": {"input_tokens": 90}},
           receipt={"provider_calls": 1, "estimated_cost_usd": 0.3, "usage_source": "assistant_message"})
    code, data, _ = status(profile, capsys, "--run", "latest", "--attempts")
    assert code == 0 and data["run"]["state"] == "incomplete"
    assert data["run"]["tokens"] is None and data["run"]["cost_usd"] is None
    [item] = data["run"]["attempts"]["recent"]
    assert (item["patch_id"], item["cycle_seq"], item["tokens"], item["cost_usd"], item["provider_calls"]) == (
        patch_id, None, None, 0.3, 1)


def test_complete_receipt_uses_reported_total_without_adding_its_components(tmp_path, capsys):
    profile = tmp_path / "profile"
    start = rsi.record(profile, "inicio", {})
    rsi.record(profile, "base", {"commit": COMMIT})
    patch_id = propose(profile, start=start)
    decide(profile, patch_id, "REJEITADO",
           outcomes={"uso": {"input_tokens": 40, "output_tokens": 12,
                              "cached_input_tokens": 7, "total_tokens": 52}},
           receipt={"provider_calls": 1, "estimated_cost_usd": 0.05, "usage_source": "result"})
    rsi.record(profile, "abortado", {"ciclos": 0, "tokens": 88, "custo_usd": 0.7, "erro": "ProviderError"})
    code, data, _ = status(profile, capsys, "--run", "0", "--attempts")
    assert code == 0 and (data["run"]["tokens"], data["run"]["cost_usd"]) == (88, 0.7)
    [item] = data["run"]["attempts"]["recent"]
    assert (item["patch_id"], item["cycle_seq"], item["tokens"], item["cost_usd"], item["provider_calls"]) == (
        patch_id, None, 52, 0.05, 1)


def test_invalid_numbers_are_null_instead_of_using_ledger_fallback_for_a_matched_cycle(tmp_path, capsys):
    profile = tmp_path / "profile"
    start = rsi.record(profile, "inicio", {})
    rsi.record(profile, "base", {"commit": COMMIT})
    patch_id = propose(profile, start=start)
    decide(profile, patch_id, "REJEITADO", outcomes={"tokens": 999, "custo_usd": 0.9},
           receipt={"provider_calls": True, "estimated_cost_usd": 0.9})
    rsi.record(profile, "ciclo", {"patch_id": patch_id, "estado": "REJEITADO", "tokens": True, "custo_usd": -1})
    rsi.record(profile, "fim", {"ciclos": 1, "tokens": 7, "custo_usd": 0.2, "parada": "prazo"})
    code, data, _ = status(profile, capsys, "--run", "0", "--attempts")
    assert code == 0
    [item] = data["run"]["attempts"]["recent"]
    assert (item["tokens"], item["cost_usd"], item["provider_calls"]) == (None, None, None)
    assert (data["run"]["tokens"], data["run"]["cost_usd"]) == (7, 0.2)


def test_missing_ledger_is_read_only_and_reports_unmatched_cycles(tmp_path, capsys):
    profile = tmp_path / "profile"
    rsi.record(profile, "inicio", {})
    rsi.record(profile, "ciclo", {"patch_id": FREE_ID, "estado": "REJEITADO", "tokens": 7})
    before = snapshot(profile)
    code, data, _ = status(profile, capsys, "--run", "latest", "--attempts")
    assert code == 0
    assert data["run"]["attempts"] == {
        "total": 0, "with_cycle": 0, "without_cycle": 0, "unmatched_cycles": 1, "recent": [],
    }
    assert data["run"]["tokens"] is None and data["run"]["cost_usd"] is None
    assert FREE_ID not in json.dumps(data)
    assert snapshot(profile) == before


@pytest.mark.parametrize("flag", ["--attempts", "--tentativas"])
def test_attempts_require_a_selected_run_without_creating_a_profile(tmp_path, capsys, flag):
    profile = tmp_path / "absent"
    code, result, _ = status(profile, capsys, flag)
    assert code == 2 and result["status"] == "invalid" and not profile.exists()


def test_bad_checkpoint_releases_no_attempts_and_changes_nothing(runs, capsys):
    profile, _ = runs
    before = snapshot(profile)
    code, data, _ = status(profile, capsys, "--run", "0", "--attempts", "--checkpoint", "0:" + "0" * 64)
    assert code == 1 and data["status"] == "checkpoint_mismatch"
    assert "run" not in data and "attempts" not in data
    assert snapshot(profile) == before


def test_a_conflicting_explicit_link_cannot_be_replaced_by_a_legacy_match(tmp_path, capsys):
    first = rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "base", {"commit": COMMIT})
    rsi.record(tmp_path, "fim", {"ciclos": 0})
    rsi.record(tmp_path, "inicio", {})
    previous = rsi.record(tmp_path, "base", {"commit": COMMIT})
    patch = propose(tmp_path, start=first)
    decide(tmp_path, patch, "REJEITADO", outcomes={"origem": "rsi", "diario_anterior": previous})
    rsi.record(tmp_path, "ciclo", {"patch_id": patch, "estado": "REJEITADO"})
    code, data, _ = status(tmp_path, capsys, "--run", "latest", "--attempts")
    assert code == 0
    attempts = data["run"]["attempts"]
    assert attempts["total"] == 0 and attempts["unmatched_cycles"] == 1


def test_repeated_cycle_id_does_not_attribute_arbitrary_usage(tmp_path, capsys):
    start = rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "base", {"commit": COMMIT})
    patch = propose(tmp_path, start=start)
    decide(tmp_path, patch, "REJEITADO")
    for tokens in (2, 9):
        rsi.record(tmp_path, "ciclo", {"patch_id": patch, "estado": "REJEITADO", "tokens": tokens})
    code, data, _ = status(tmp_path, capsys, "--run", "latest", "--attempts")
    assert code == 0
    attempts = data["run"]["attempts"]
    assert attempts["with_cycle"] == 0 and attempts["unmatched_cycles"] == 2
    attempt, = attempts["recent"]
    assert attempt["tokens"] is None and attempt["cycle_seq"] is None


def test_current_patch_decision_is_separate_from_the_original_cycle(runs, capsys):
    profile, ids = runs
    ledger.transition_patch(profile, ids["other"], "DESCARTADO")
    code, data, _ = status(profile, capsys, "--run", "latest", "--attempts")
    assert code == 0
    assert data["run"]["recent"][0]["state"] == "VALIDADO"
    assert data["run"]["attempts"]["recent"][0]["state"] == "DESCARTADO"


@pytest.mark.parametrize("language,flag,title,missing", [
    ("pt", "--tentativas", "Tentativas", "sem ciclo"),
    ("en", "--attempts", "Attempts", "without a cycle"),
])
def test_text_lists_only_the_selected_attempts_with_translated_totals(runs, capsys, language, flag, title, missing):
    profile, ids = runs
    with i18n.using(language):
        assert rsi.main_cli(["status", "--ledger-dir", str(profile), "--run", "0", flag, "--limit", "1"]) == 0
    text = capsys.readouterr().out
    assert title in text and missing in text
    assert ids["interrupted"] in text and "0.25" in text.replace(",", ".")
    assert all(value not in text for value in (ids["completed"], ids["other"], PRIVATE, FREE_ID))


def test_broken_patch_record_fails_only_the_opt_in_inspection(runs, capsys):
    profile, ids = runs
    store = ledger._store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_patches SET motivo=? WHERE id=?", (PRIVATE + "_changed", ids["proposed"]))
    before = snapshot(profile)
    code, data, _ = status(profile, capsys, "--run", "0")
    assert code == 0 and "attempts" not in data["run"]
    code, data, _ = status(profile, capsys, "--run", "0", "--attempts")
    assert code == 1 and data["status"] == "invalid" and "run" not in data
    assert all(value not in json.dumps(data) for value in (PRIVATE, *ids.values()))
    assert snapshot(profile) == before


def test_completed_and_interrupted_requests_show_observed_calls_only(environment, monkeypatch, capsys):
    reply = Reply("no patch", {"input_tokens": 8, "output_tokens": 2},
                  {"provider_calls": 2, "estimated_cost_usd": 0.01, "diagnostic": PRIVATE})
    failed = ProviderError("network_error", PRIVATE, usage={"input_tokens": 3, "total_tokens": 3})
    failed.execution = {"provider_calls": 1, "estimated_cost_usd": 0.02, "usage_source": "assistant_message"}
    send = Mock(side_effect=[reply, failed])
    with pytest.raises(ProviderError):
        run(environment, generator(environment, monkeypatch, send), [100.0])
    code, result, _ = status(environment[2], capsys, "--run", "latest", "--attempts")
    assert code == 0 and PRIVATE not in json.dumps(result)
    summary = result["run"]
    assert summary["state"] == "aborted" and summary["tokens"] == 13 and summary["cost_usd"] == 0.03
    first, second = summary["attempts"]["recent"]
    assert (first["tokens"], first["provider_calls"], first["cost_usd"]) == (10, 2, 0.01)
    assert (second["tokens"], second["provider_calls"], second["cost_usd"]) == (None, 1, 0.02)
