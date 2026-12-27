"""Keep each patch attempt bound to the RSI run that opened it."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from anaconda_harness import ledger, ledger_patches, rsi
from anaconda_harness.review import ProviderError
from tests.test_ledger_patches import COMMIT, REQUEST
from tests.test_rsi import Fakes, GENEROUS_BUDGET, SUITE_OK, diff_level, environment, git, journal


START = sha256(b"synthetic RSI start").hexdigest()
OTHER_START = sha256(b"another synthetic RSI start").hexdigest()


def _arguments():
    return {"commit_base": COMMIT, "request_sha256": REQUEST}


def _initial(record, digest):
    return {"estado": "PROPOSTO", "em": record["criado_em"], "rsi_inicio_sha256": digest}


@pytest.mark.parametrize("api", ["record", "attempt"])
def test_link_is_in_the_first_sealed_write(tmp_path, monkeypatch, api):
    writes = []
    save = ledger_patches._save_patch

    def observe(conn, record, *, new):
        saved = save(conn, record, new=new)
        writes.append((new, deepcopy(saved)))
        return saved

    monkeypatch.setattr(ledger_patches, "_save_patch", observe)

    def check(patch_id):
        assert len(writes) == 1 and writes[0][0] is True
        saved = writes[0][1]
        assert saved["transicoes"] == [_initial(saved, START)]
        assert ledger.verify_patch(saved)["status"] == "verified"
        assert ledger.patch_record(tmp_path, patch_id) == saved

    if api == "record":
        check(ledger.record_patch(tmp_path, **_arguments(), rsi_start_sha256=START))
    else:
        with ledger.patch_attempt(tmp_path, **_arguments(), rsi_start_sha256=START) as patch_id:
            check(patch_id)
            ledger.transition_patch(tmp_path, patch_id, "REJEITADO")


def _assert_ordinary_initial_format(profile, patch_id):
    record = ledger.patch_record(profile, patch_id)
    expected = [{"estado": "PROPOSTO", "em": record["criado_em"]}]
    assert record["transicoes"] == expected
    assert ledger.verify_patch(record)["status"] == "verified"
    with ledger._store(profile).read_only() as conn:
        raw = conn.execute("SELECT transicoes FROM anaconda_patches WHERE id=?", (patch_id,)).fetchone()[0]
    assert raw == json.dumps(expected, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


@pytest.mark.parametrize("api", ["record", "attempt"])
@pytest.mark.parametrize("link", [{}, {"rsi_start_sha256": None}], ids=["omitted", "none"])
def test_unlinked_calls_preserve_the_original_transition_format(tmp_path, api, link):
    if api == "record":
        patch_id = ledger.record_patch(tmp_path, **_arguments(), **link)
        _assert_ordinary_initial_format(tmp_path, patch_id)
    else:
        with ledger.patch_attempt(tmp_path, **_arguments(), **link) as patch_id:
            _assert_ordinary_initial_format(tmp_path, patch_id)
            ledger.transition_patch(tmp_path, patch_id, "REJEITADO")


@pytest.mark.parametrize("api", ["record", "attempt"])
@pytest.mark.parametrize("invalid", ["", "a" * 63, "a" * 65, "A" * 64, "g" * 64, " " + "a" * 64,
                                     b"a" * 64, 7, False])
def test_invalid_link_is_rejected_before_creating_a_profile(tmp_path, api, invalid):
    profile = tmp_path / "profile"
    with pytest.raises(ValueError):
        if api == "record":
            ledger.record_patch(profile, **_arguments(), rsi_start_sha256=invalid)
        else:
            with ledger.patch_attempt(profile, **_arguments(), rsi_start_sha256=invalid):
                pytest.fail("invalid digest entered the attempt")
    assert not profile.exists()


@pytest.mark.parametrize("state", ["REJEITADO", "VALIDADO"])
def test_link_exists_during_attempt_and_survives_decision(tmp_path, state):
    with ledger.patch_attempt(tmp_path, **_arguments(), rsi_start_sha256=START) as patch_id:
        proposed = ledger.patch_record(tmp_path, patch_id)
        assert proposed["estado"] == "PROPOSTO"
        assert proposed["transicoes"] == [_initial(proposed, START)]
        ledger.transition_patch(tmp_path, patch_id, state)

    decided = ledger.patch_record(tmp_path, patch_id)
    assert decided["estado"] == state
    assert decided["transicoes"][0] == proposed["transicoes"][0]
    assert [item["estado"] for item in decided["transicoes"]] == ["PROPOSTO", state]
    assert ledger.verify_patch(decided)["status"] == "verified"


@pytest.mark.parametrize("kind", ["provider", "interrupt"])
def test_failed_generation_keeps_link_and_billing_receipt(tmp_path, kind):
    failure = ProviderError("timeout", "synthetic failure") if kind == "provider" else KeyboardInterrupt()
    failure.execution = {"provider_calls": 1, "estimated_cost_usd": 0.02}
    failure.usage = {"input_tokens": 20, "output_tokens": 3}
    execution = {"prompt_bytes": 12}

    with pytest.raises(type(failure)) as raised:
        with ledger.patch_attempt(tmp_path, **_arguments(), rsi_start_sha256=START,
                                  execution=execution) as patch_id:
            proposed = ledger.patch_record(tmp_path, patch_id)
            assert proposed["transicoes"] == [_initial(proposed, START)]
            raise failure

    assert raised.value is failure
    rejected = ledger.patch_record(tmp_path, patch_id)
    assert rejected["estado"] == "REJEITADO"
    assert rejected["motivo"] == f"erro: {type(failure).__name__}"
    assert rejected["transicoes"][0] == proposed["transicoes"][0]
    assert rejected["recibo_provedor"] == {"prompt_bytes": 12, "provider_calls": 1, "estimated_cost_usd": 0.02}
    assert rejected["desfechos"]["uso"] == failure.usage
    assert ledger.verify_patch(rejected)["status"] == "verified"


@pytest.mark.parametrize("operation", ["replace", "remove"])
def test_a_changed_link_breaks_the_patch_seal(tmp_path, operation):
    patch_id = ledger.record_patch(tmp_path, **_arguments(), rsi_start_sha256=START)
    original = ledger.patch_record(tmp_path, patch_id)
    altered = deepcopy(original)
    if operation == "replace":
        altered["transicoes"][0]["rsi_inicio_sha256"] = OTHER_START
    else:
        del altered["transicoes"][0]["rsi_inicio_sha256"]

    with pytest.raises(ValueError, match="integridade"):
        ledger.verify_patch(altered)

    store = ledger._store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_patches SET transicoes=? WHERE id=?",
                     (json.dumps(altered["transicoes"]), patch_id))
    with pytest.raises(ValueError, match="integridade"):
        ledger.patch_record(tmp_path, patch_id)
    with pytest.raises(ValueError, match="integridade"):
        ledger.patches(tmp_path)


@pytest.mark.parametrize("interrupt_first", [False, True])
def test_identical_requests_in_separate_runs_link_to_their_own_start(environment, interrupt_first):
    repo, dev, profile = environment
    head = git(repo, "rev-parse", "HEAD").strip()
    fake = Fakes(diff_level(complete=6))
    attempts = []

    def generate(request):
        proposed, = ledger.patches(profile, limit=1)
        starts = [entry for entry in journal(profile) if entry["tipo"] == "inicio"]
        assert proposed["estado"] == "PROPOSTO"
        assert proposed["transicoes"] == [_initial(proposed, starts[-1]["hash"])]
        attempts.append((request, proposed["id"]))
        if interrupt_first and len(attempts) == 1:
            raise KeyboardInterrupt()
        return rsi.Proposal(diff_level(complete=6), 10, 0.01)

    def run():
        return rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=fake.evaluate,
                                 approve_patch=lambda *_: False, budget=GENEROUS_BUDGET,
                                 data_dir=profile, command_suite=SUITE_OK)

    if interrupt_first:
        with pytest.raises(KeyboardInterrupt):
            run()
    else:
        run()
    run()

    entries = journal(profile)
    starts = [entry for entry in entries if entry["tipo"] == "inicio"]
    assert len(starts) == len(attempts) == 2
    assert starts[0]["hash"] != starts[1]["hash"]
    assert attempts[0][0] == attempts[1][0]
    records = [ledger.patch_record(profile, patch_id) for _, patch_id in attempts]
    assert records[0]["id"] != records[1]["id"]
    for (request, _), record, start in zip(attempts, records, starts, strict=True):
        assert record["commit_base"] == head
        assert record["pedido_sha256"] == sha256(request.encode("utf-8")).hexdigest()
        assert record["transicoes"][0] == _initial(record, start["hash"])
        assert record["estado"] == "REJEITADO"
        assert ledger.verify_patch(record)["status"] == "verified"
    first_run = [entry for entry in entries if starts[0]["seq"] < entry["seq"] < starts[1]["seq"]]
    assert any(entry["tipo"] == "abortado" for entry in first_run) is interrupt_first
