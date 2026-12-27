"""Exercise summaries of already-verified, synthetic RSI journal entries."""
import json

import pytest

from anaconda_harness.rsi_history import RunSummary, metric_delta


DATE = "2026-12-27T12:34:56+00:00"
COMMIT = "a" * 40
MANIFEST = "b" * 64
EVALUATOR = "c" * 64
PATCH = "patch_" + "d" * 32
METRICS = {"completos": 5, "recall_essencial": 0.8, "precisao": 0.6,
           "bytes": 100, "falhas": 0, "casos": 8}
BUDGET = {"max_ciclos": 4, "max_tokens": 500, "max_custo_usd": 0.5, "prazo_s": 60}


def entry(seq, kind, data=None, when=DATE):
    return {"seq": seq, "tipo": kind, "dados": {} if data is None else data, "em": when}


def cycle(seq, state="VALIDADO", **fields):
    return entry(seq, "ciclo", {"patch_id": PATCH, "estado": state, "tokens": 10,
                                 "custo_usd": 0.01, "metricas_candidato": METRICS, **fields})


def collect(entries, start=None, limit=10):
    summary = RunSummary(start, limit)
    for item in entries:
        summary.add(item)
    return summary.result()


def test_finished_run_counts_every_cycle_and_keeps_only_the_recent_limit():
    entries = [
        entry(0, "inicio", {"orcamento": BUDGET, "limitacoes": ["private"]}),
        entry(1, "base", {"commit": COMMIT, "manifesto_sha256": MANIFEST,
                           "avaliador_sha256": EVALUATOR, "metricas": METRICS, "suite": ["private"]}),
        cycle(2, "VALIDADO"), cycle(3, "REJEITADO"), cycle(4, "VALIDADO"),
        entry(5, "fim", {"ciclos": 3, "tokens": 47, "custo_usd": 0.12, "parada": "max_ciclos"}),
    ]

    assert collect(entries, limit=2) == {
        "start_seq": 0, "state": "finished", "started_at": DATE, "ended_at": DATE,
        "commit": COMMIT, "manifest_sha256": MANIFEST, "evaluator_sha256": EVALUATOR,
        "budget": BUDGET, "baseline": METRICS, "cycles": 3, "recorded_cycles": 3,
        "validated": 2, "rejected": 1,
        "tokens": 47, "cost_usd": 0.12, "stop": "max_ciclos", "error": None,
        "recent": [
            {"seq": 3, "patch_id": PATCH, "state": "REJEITADO", "tokens": 10,
             "cost_usd": 0.01, "candidate": METRICS, "delta": None},
            {"seq": 4, "patch_id": PATCH, "state": "VALIDADO", "tokens": 10,
             "cost_usd": 0.01, "candidate": METRICS, "delta": None},
        ],
    }


def test_abort_uses_official_totals_including_an_interrupted_attempt():
    result = collect([entry(0, "inicio"), cycle(1, "REJEITADO"),
                      entry(2, "abortado", {"ciclos": 1, "tokens": 37,
                                             "custo_usd": 0.23, "erro": "KeyboardInterrupt"})])
    assert (result["state"], result["cycles"], result["rejected"], result["tokens"], result["cost_usd"]) == (
        "aborted", 1, 1, 37, 0.23)
    assert result["stop"] is None
    assert result["error"] == "KeyboardInterrupt"


def test_incomplete_run_has_observed_counts_but_unknown_spending():
    result = collect([entry(2, "inicio"), cycle(3), cycle(4, "REJEITADO")])
    assert result["state"] == "incomplete"
    assert (result["cycles"], result["validated"], result["rejected"]) == (2, 1, 1)
    assert result["tokens"] is None
    assert result["cost_usd"] is None
    assert result["ended_at"] is None
    assert result["stop"] is None
    assert result["error"] is None


@pytest.mark.parametrize("source,digest", [("private", "a" * 64), ("local_diff", "private"), ("local_diff", None)])
def test_local_diff_history_requires_both_a_known_source_and_a_digest(source, digest):
    run = collect([entry(0, "inicio", {"fonte": source, "diff_sha256": digest})])
    assert "source" not in run and "diff_sha256" not in run and "private" not in json.dumps(run)


def test_a_failed_cycle_write_is_not_counted_as_an_available_entry():
    result = collect([entry(0, "inicio"), cycle(1), entry(2, "abortado", {"ciclos": 2, "erro": "OSError"})])
    assert result["cycles"] == 2
    assert result["recorded_cycles"] == len(result["recent"]) == 1


def test_new_start_and_terminal_are_boundaries_for_the_selected_run():
    entries = [entry(0, "inicio"), cycle(1), entry(2, "inicio"), cycle(3, "REJEITADO"),
               entry(4, "fim", {"ciclos": 1, "tokens": 12, "custo_usd": 0.3, "parada": "prazo"}),
               cycle(5), entry(6, "abortado", {"tokens": 999, "erro": "RuntimeError"}),
               entry(7, "inicio"), cycle(8)]
    first = collect(entries, start=0)
    second = collect(entries, start=2)
    last = collect(entries)
    assert (first["state"], first["cycles"], first["tokens"], first["recent"][0]["seq"]) == (
        "incomplete", 1, None, 1)
    assert (second["state"], second["cycles"], second["tokens"], second["recent"][0]["seq"]) == (
        "finished", 1, 12, 3)
    assert (last["start_seq"], last["cycles"], last["recent"][0]["seq"]) == (7, 1, 8)
    assert collect(entries, start=3) is None
    assert collect([cycle(0)]) is None


def test_zero_limit_still_counts_all_cycles():
    result = collect([entry(0, "inicio"), cycle(1), cycle(2, "REJEITADO")], limit=0)
    assert result["recent"] == []
    assert (result["cycles"], result["validated"], result["rejected"]) == (2, 1, 1)


def test_allowlisted_fields_never_return_free_text_or_invalid_numbers():
    secret = "private-free-form-value"
    result = collect([
        entry(0, "inicio", {"orcamento": {**BUDGET, "max_ciclos": True, "max_tokens": -1,
                                          "max_custo_usd": float("inf"), "leak": secret}}, when=secret),
        entry(1, "base", {"commit": secret, "manifesto_sha256": "z" * 64,
                           "avaliador_sha256": EVALUATOR, "suite": [secret],
                           "metricas": {**METRICS, "completos": -3, "precisao": 1.1,
                                        "falhas": True, "bytes": 10**400, "extra": secret}}),
        cycle(2, secret, patch_id=secret, tokens=True, custo_usd=float("nan"),
              metricas_candidato={"completos": 3.5, "recall_essencial": -0.1, "segredo": secret},
              motivos=[secret], fonte=secret, diff=secret),
        entry(3, "fim", {"ciclos": -4, "tokens": False, "custo_usd": float("nan"),
                         "parada": secret, "extra": secret}, when="2026-99-01T00:00:00Z"),
    ])
    serialized = json.dumps(result, allow_nan=False)
    assert secret not in serialized
    assert result["started_at"] is None and result["ended_at"] is None
    assert result["commit"] is None and result["manifest_sha256"] is None
    assert result["evaluator_sha256"] == EVALUATOR
    assert result["budget"] == {"prazo_s": 60}
    assert result["baseline"] == {"recall_essencial": 0.8, "casos": 8}
    assert result["recent"] == [{"seq": 2, "patch_id": None, "state": None, "tokens": None,
                                 "cost_usd": None, "candidate": None, "delta": None}]
    assert (result["cycles"], result["validated"], result["rejected"]) == (1, 0, 0)
    assert result["tokens"] is None and result["cost_usd"] is None and result["stop"] is None


@pytest.mark.parametrize("error", ["CustomSecretException", "RuntimeError: private detail", "x" * 1000, [], 123])
def test_unknown_abort_errors_are_replaced_by_a_generic_marker(error):
    result = collect([entry(0, "inicio"), entry(1, "abortado", {"erro": error})])
    assert result["error"] == "Exception"


@pytest.mark.parametrize("kind", [None, [], {"ciclos": "bad"}])
def test_legacy_missing_or_invalid_data_cannot_contaminate_the_next_run(kind):
    result = collect([entry(0, "inicio"), entry(1, "base", kind), entry(2, "abortado", kind),
                      entry(3, "inicio", {"orcamento": BUDGET}), cycle(4),
                      entry(5, "fim", {"ciclos": 1, "tokens": 4, "custo_usd": 0.2, "parada": "prazo"})])
    assert (result["start_seq"], result["state"], result["cycles"], result["tokens"]) == (3, "finished", 1, 4)
    assert result["budget"] == BUDGET
    assert result["baseline"] is None and result["error"] is None


def test_new_start_with_bad_sequence_still_closes_the_previous_run():
    result = collect([entry(0, "inicio"), cycle(1), entry(True, "inicio"), cycle(2),
                      entry(3, "fim", {"tokens": 999})], start=0)
    assert result["state"] == "incomplete"
    assert result["cycles"] == 1 and result["tokens"] is None


def test_result_is_a_snapshot_that_cannot_mutate_the_accumulator():
    summary = RunSummary(None, 2)
    for item in [entry(0, "inicio", {"orcamento": BUDGET}), cycle(1)]:
        summary.add(item)
    first = summary.result()
    first["budget"]["max_ciclos"] = 999
    first["recent"][0]["candidate"]["casos"] = 999
    assert summary.result()["budget"] == BUDGET
    assert summary.result()["recent"][0]["candidate"] == METRICS


def test_metric_delta_returns_only_signed_changes_and_rounds_each_fraction():
    base = {**METRICS, "recall_essencial": 0.1234567894, "precisao": 0.8765432106,
            "caso_privado": "nao divulgar"}
    candidate = {**METRICS, "completos": 6, "recall_essencial": 0.1234567896,
                 "precisao": 0.8765432104, "bytes": 80, "falhas": 1,
                 "origem": "nao divulgar"}
    assert metric_delta(base, candidate) == {
        "completos": 1, "recall_essencial": 0.000000001, "precisao": -0.000000001,
        "bytes": -20, "falhas": 1,
    }
    assert base["recall_essencial"] == 0.1234567894
    assert candidate["recall_essencial"] == 0.1234567896


def test_metric_delta_preserves_a_tie_as_zero_changes():
    assert metric_delta(METRICS, dict(METRICS)) == {
        "completos": 0, "recall_essencial": 0.0, "precisao": 0.0, "bytes": 0, "falhas": 0,
    }


def test_metric_delta_reports_gains_and_losses_without_a_decision():
    candidate = {**METRICS, "completos": 6, "recall_essencial": 0.7,
                 "precisao": 0.7, "bytes": 120, "falhas": 1}
    assert metric_delta(METRICS, candidate) == {
        "completos": 1, "recall_essencial": -0.1, "precisao": 0.1, "bytes": 20, "falhas": 1,
    }


@pytest.mark.parametrize("missing", list(METRICS))
@pytest.mark.parametrize("side", ["base", "candidate"])
def test_metric_delta_requires_every_recorded_metric(missing, side):
    incomplete = {key: value for key, value in METRICS.items() if key != missing}
    base, candidate = (incomplete, METRICS) if side == "base" else (METRICS, incomplete)
    assert metric_delta(base, candidate) is None


@pytest.mark.parametrize("invalid", [None, [], "metrics", {},
    {**METRICS, "completos": True}, {**METRICS, "completos": 1.5},
    {**METRICS, "recall_essencial": -0.1}, {**METRICS, "recall_essencial": float("nan")},
    {**METRICS, "precisao": 1.1}, {**METRICS, "precisao": float("inf")},
    {**METRICS, "bytes": -1}, {**METRICS, "bytes": 10**400},
    {**METRICS, "falhas": None}, {**METRICS, "casos": 0},
    {**METRICS, "completos": 9}, {**METRICS, "falhas": 9},
])
def test_metric_delta_rejects_invalid_or_inconsistent_metrics_on_either_side(invalid):
    assert metric_delta(invalid, METRICS) is None
    assert metric_delta(METRICS, invalid) is None


def test_metric_delta_requires_the_same_positive_number_of_cases():
    assert metric_delta(METRICS, {**METRICS, "casos": 9}) is None
    assert metric_delta({**METRICS, "casos": 0, "completos": 0},
                        {**METRICS, "casos": 0, "completos": 0}) is None


def test_recent_delta_requires_the_filtered_run_baseline():
    candidate = {**METRICS, "completos": 6, "bytes": 90, "falhas": 1}
    result = collect([
        entry(0, "inicio"),
        entry(1, "base", {"metricas": {**METRICS, "segredo": "base privada"}}),
        cycle(2, metricas_base={**METRICS, "segredo": "texto ignorado"},
              metricas_candidato={**candidate, "segredo": "candidato privado"}),
        cycle(3, metricas_base={**METRICS, "bytes": 101}, metricas_candidato=candidate),
        cycle(4, metricas_base=METRICS, metricas_candidato=None),
        cycle(5, metricas_base={"completos": 5}, metricas_candidato=candidate),
        cycle(6, metricas_candidato=candidate),
    ])
    assert [item["delta"] for item in result["recent"]] == [
        {"completos": 1, "recall_essencial": 0.0, "precisao": 0.0, "bytes": -10, "falhas": 1},
        None, None, None, None,
    ]
    assert "privad" not in json.dumps(result)


def test_recent_delta_never_uses_a_baseline_from_another_run():
    other = {**METRICS, "completos": 4, "bytes": 110}
    candidate = {**other, "completos": 5, "bytes": 95}
    entries = [entry(0, "inicio"), entry(1, "base", {"metricas": METRICS}),
               cycle(2, metricas_base=METRICS, metricas_candidato=METRICS),
               entry(3, "inicio"), cycle(4, metricas_base=METRICS, metricas_candidato=candidate),
               entry(5, "base", {"metricas": other}),
               cycle(6, metricas_base=METRICS, metricas_candidato=candidate),
               cycle(7, metricas_base=other, metricas_candidato=candidate)]
    first, latest = collect(entries, start=0), collect(entries)
    assert first["recent"][0]["delta"] == {
        "completos": 0, "recall_essencial": 0.0, "precisao": 0.0, "bytes": 0, "falhas": 0,
    }
    assert [item["delta"] for item in latest["recent"]] == [
        None, None,
        {"completos": 1, "recall_essencial": 0.0, "precisao": 0.0, "bytes": -15, "falhas": 0},
    ]


@pytest.mark.parametrize("legacy_base", [None, [], {}, {"completos": 5}])
def test_legacy_or_incomplete_recorded_baseline_cannot_generate_delta(legacy_base):
    result = collect([entry(0, "inicio"), entry(1, "base", {"metricas": legacy_base}),
                      cycle(2, metricas_base=legacy_base, metricas_candidato=METRICS)])
    assert result["recent"][0]["delta"] is None
