"""Test bounded, single-pass indexing of synthetic verified RSI journals."""
import json
import sys
import tracemalloc

import pytest

from anaconda_harness.rsi_history import RunIndex, RunSummary


DATE = "2026-12-27T12:34:56+00:00"
METRICS = {"completos": 5, "recall_essencial": 0.8, "precisao": 0.6,
           "bytes": 100, "falhas": 0, "casos": 8}
REFERENCE = "f" * 64


def entry(seq, kind, data=None):
    return {"seq": seq, "tipo": kind, "dados": {} if data is None else data, "em": DATE}


def journal():
    return [
        entry(0, "inicio", {"orcamento": {"max_ciclos": 4}}),
        entry(1, "base", {"metricas": METRICS, "referencias_sha256": REFERENCE}),
        entry(2, "ciclo", {"estado": "VALIDADO", "tokens": 10, "custo_usd": 0.01}),
        entry(3, "fim", {"ciclos": 1, "tokens": 12, "custo_usd": 0.02, "parada": "max_ciclos"}),
        entry(4, "inicio"), entry(5, "base", {"metricas": METRICS}),
        entry(6, "ciclo", {"estado": "REJEITADO", "tokens": 10, "custo_usd": 0.01}),
        entry(7, "abortado", {"ciclos": 1, "tokens": 37, "custo_usd": 0.23, "erro": "KeyboardInterrupt"}),
        entry(8, "inicio"), entry(9, "base", {"metricas": METRICS}),
        entry(10, "ciclo", {"estado": "VALIDADO", "tokens": 100, "custo_usd": 0.8}),
    ]


def collect(entries, limit, *, before=None):
    index = RunIndex(limit, before=before)
    for item in entries:
        index.add(item)
    return index.result()


def test_pages_are_newest_first_with_exclusive_cursor_and_total_for_the_whole_journal():
    records = journal()
    first = collect(records, 2)
    assert first["total_runs"] == 3
    assert [run["start_seq"] for run in first["runs"]] == [8, 4]
    assert first["next_before"] == 4
    incomplete, aborted = first["runs"]
    assert (incomplete["state"], incomplete["cycles"], incomplete["tokens"], incomplete["cost_usd"]) == (
        "incomplete", 1, None, None)
    assert (aborted["state"], aborted["rejected"], aborted["tokens"], aborted["cost_usd"], aborted["error"]) == (
        "aborted", 1, 37, 0.23, "KeyboardInterrupt")
    assert all("recent" not in run for run in first["runs"])

    second = collect(records, 2, before=first["next_before"])
    assert second["total_runs"] == 3
    assert [run["start_seq"] for run in second["runs"]] == [0]
    assert second["runs"][0]["reference_sha256"] == REFERENCE
    assert second["runs"][0]["state"] == "finished"
    assert second["next_before"] is None


@pytest.mark.parametrize("before, sequences, next_before", [
    (None, [8, 4], 4), (9, [8, 4], 4), (8, [4, 0], None),
    (5, [4, 0], None), (4, [0], None), (0, [], None),
])
def test_cursor_uses_start_sequence_and_is_exclusive(before, sequences, next_before):
    result = collect(journal(), 2, before=before)
    assert [run["start_seq"] for run in result["runs"]] == sequences
    assert result["total_runs"] == 3
    assert result["next_before"] == next_before


def test_zero_limit_and_empty_journal_have_no_page_cursor():
    assert collect([], 0) == {"runs": [], "total_runs": 0, "next_before": None}
    assert collect([], 10) == {"runs": [], "total_runs": 0, "next_before": None}
    assert collect(journal(), 0) == {"runs": [], "total_runs": 3, "next_before": None}
    assert collect(journal(), 0, before=4) == {"runs": [], "total_runs": 3, "next_before": None}


@pytest.mark.parametrize("limit", [-1, True, None, 1.5, "2", sys.maxsize + 1])
def test_invalid_limits_are_rejected(limit):
    with pytest.raises(ValueError):
        RunIndex(limit)


@pytest.mark.parametrize("before", [-1, True, 1.5, "2", [], {}])
def test_invalid_cursors_are_rejected(before):
    with pytest.raises(ValueError):
        RunIndex(1, before=before)


def test_unfinished_run_is_finalized_at_the_next_start_without_crossing_runs():
    records = [entry(0, "inicio"), entry(1, "ciclo", {"estado": "VALIDADO", "tokens": 50}),
               entry(2, "inicio"), entry(3, "ciclo", {"estado": "REJEITADO", "tokens": 10}),
               entry(4, "fim", {"ciclos": 1, "tokens": 77, "custo_usd": 0.2, "parada": "prazo"}),
               entry(5, "ciclo", {"estado": "VALIDADO", "tokens": 999})]
    result = collect(records, 5)
    later, earlier = result["runs"]
    assert (earlier["state"], earlier["cycles"], earlier["validated"], earlier["tokens"]) == (
        "incomplete", 1, 1, None)
    assert (later["state"], later["cycles"], later["rejected"], later["tokens"]) == (
        "finished", 1, 1, 77)


def test_intermediate_results_are_independent_and_do_not_finalize_the_active_run():
    index = RunIndex(1)
    index.add(entry(0, "inicio", {"orcamento": {"max_ciclos": 2}}))
    index.add(entry(1, "ciclo", {"estado": "VALIDADO"}))
    first = index.result()
    assert first["runs"][0]["state"] == "incomplete"
    first["runs"][0]["budget"]["max_ciclos"] = 999
    index.add(entry(2, "fim", {"ciclos": 1, "tokens": 20, "custo_usd": 0.1, "parada": "prazo"}))
    latest = index.result()
    assert latest["runs"][0]["state"] == "finished"
    assert latest["runs"][0]["budget"] == {"max_ciclos": 2}
    assert first["runs"][0]["state"] == "incomplete"
    assert index.result() == latest


@pytest.mark.parametrize("value, expected", [
    (REFERENCE, REFERENCE), (None, None), ("F" * 64, None), ("f" * 63, None),
    ("z" * 64, None), ("private data", None), ([], None),
])
def test_reference_sha256_is_an_optional_valid_digest(value, expected):
    summary = RunSummary(None, 0)
    summary.add(entry(0, "inicio"))
    summary.add(entry(1, "base", {"referencias_sha256": value}))
    result = summary.result()
    if expected is None:
        assert "reference_sha256" not in result
    else:
        assert result["reference_sha256"] == expected


def test_invalid_or_missing_reference_never_reuses_a_previous_base_digest():
    records = [entry(0, "inicio"), entry(1, "base", {"referencias_sha256": REFERENCE}),
               entry(2, "base", {"referencias_sha256": "invalid"}), entry(3, "inicio"),
               entry(4, "base", {})]
    result = collect(records, 2)
    assert all("reference_sha256" not in run for run in result["runs"])


def test_index_never_exposes_free_text_or_retained_cycle_payloads():
    secret = "private-free-text-unique"
    records = [entry(0, "inicio", {"suite": secret, "orcamento": {"leak": secret}}),
               entry(1, "base", {"suite": [secret], "referencias_sha256": secret,
                                  "metricas": {**METRICS, "caso": secret}}),
               entry(2, "ciclo", {"estado": "VALIDADO", "motivos": [secret], "diff": secret,
                                   "fonte": secret, "metricas_candidato": {"caso": secret}}),
               entry(3, "abortado", {"erro": secret, "tokens": 4, "custo_usd": 0.1})]
    result = collect(records, 2)
    assert secret not in json.dumps(result)
    assert result["runs"][0]["error"] == "Exception"
    assert "reference_sha256" not in result["runs"][0]
    assert "recent" not in result["runs"][0]


def test_index_retains_bounded_memory_for_many_runs_and_cycle_payloads():
    index = RunIndex(2)
    tracemalloc.start()
    try:
        for i in range(4000):
            index.add(entry(i * 3, "inicio"))
            index.add(entry(i * 3 + 1, "ciclo", {"estado": "VALIDADO", "diff": str(i) + "x" * 4096}))
            index.add(entry(i * 3 + 2, "fim", {"ciclos": 1, "tokens": 0, "custo_usd": 0}))
        current, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    result = index.result()
    assert result["total_runs"] == 4000
    assert [run["start_seq"] for run in result["runs"]] == [11997, 11994]
    assert result["next_before"] == 11994
    assert current < 1_500_000
