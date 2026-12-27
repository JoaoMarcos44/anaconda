"""Compare synthetic RSI measurements from a verified, streamed journal."""
import json
import tracemalloc

import pytest

from anaconda_harness.rsi_compare import Comparison


COMMIT_A = "a" * 40
COMMIT_B = "b" * 64
MANIFEST = "c" * 64
EVALUATOR = "d" * 64
REFERENCE = "e" * 64
PATCH_A = "patch_" + "1" * 32
PATCH_B = "patch_" + "2" * 32
BASE = {"completos": 5, "recall_essencial": 0.8, "precisao": 0.6,
        "bytes": 100, "falhas": 0, "casos": 8}
CANDIDATE = {"completos": 6, "recall_essencial": 0.9, "precisao": 0.5,
             "bytes": 80, "falhas": 1, "casos": 8}
OTHER_BASE = {**BASE, "completos": 4, "bytes": 120}


def entry(seq, kind, data=None):
    return {"seq": seq, "tipo": kind, "dados": {} if data is None else data}


def base(seq, *, commit=COMMIT_A, metrics=BASE, **fields):
    return entry(seq, "base", {"commit": commit, "manifesto_sha256": MANIFEST,
                                "avaliador_sha256": EVALUATOR, "referencias_sha256": REFERENCE,
                                "metricas": metrics, **fields})


def cycle(seq, *, baseline=BASE, candidate=CANDIDATE, patch_id=PATCH_A, state="VALIDADO", **fields):
    return entry(seq, "ciclo", {"metricas_base": baseline, "metricas_candidato": candidate,
                                 "patch_id": patch_id, "estado": state, **fields})


def journal():
    return [entry(0, "inicio"), base(1), cycle(2), entry(3, "abortado"),
            entry(4, "inicio"), base(5, commit=COMMIT_B, metrics=OTHER_BASE),
            cycle(6, baseline=OTHER_BASE, patch_id=PATCH_B, state="REJEITADO"), entry(7, "fim"),
            entry(8, "inicio"), base(9), cycle(10, candidate=OTHER_BASE)]


def compare(records, left, right):
    comparison = Comparison(left, right)
    for record in records:
        comparison.add(record)
    return comparison.result()


def replace_data(records, seq, **changes):
    return [({**item, "dados": {**item["dados"], **changes}} if item["seq"] == seq else item)
            for item in records]


def test_start_and_base_select_the_same_measurement_and_candidates_cross_commits():
    result = compare(journal(), 0, 6)
    assert result == {
        "from": {"seq": 0, "start_seq": 0, "kind": "baseline", "commit": COMMIT_A,
                 "manifest_sha256": MANIFEST, "evaluator_sha256": EVALUATOR,
                 "reference_sha256": REFERENCE, "metrics": BASE},
        "to": {"seq": 6, "start_seq": 4, "kind": "candidate", "commit": COMMIT_B,
               "manifest_sha256": MANIFEST, "evaluator_sha256": EVALUATOR,
               "reference_sha256": REFERENCE, "metrics": CANDIDATE,
               "patch_id": PATCH_B, "state": "REJEITADO"},
        "delta": {"completos": 1, "recall_essencial": 0.1, "precisao": -0.1,
                  "bytes": -20, "falhas": 1},
    }
    by_base = compare(journal(), 1, 6)
    assert by_base == {**result, "from": {**result["from"], "seq": 1}}


def test_reversed_endpoints_and_aborted_or_incomplete_runs_remain_comparable():
    result = compare(journal(), 10, 2)
    assert (result["from"]["start_seq"], result["to"]["start_seq"]) == (8, 0)
    assert result["from"]["metrics"] == OTHER_BASE
    assert result["to"]["metrics"] == CANDIDATE
    assert result["delta"] == {"completos": 2, "recall_essencial": 0.1,
                               "precisao": -0.1, "bytes": -40, "falhas": 1}


@pytest.mark.parametrize("seq", [0, 1, 2])
def test_same_measurement_compared_to_itself_has_zero_delta(seq):
    result = compare(journal(), seq, seq)
    assert result["from"] == result["to"]
    assert result["delta"] == {"completos": 0, "recall_essencial": 0.0,
                               "precisao": 0.0, "bytes": 0, "falhas": 0}


@pytest.mark.parametrize("left, right", [(-1, 0), (0, -1), (True, 0), (0, False),
                                           (None, 0), (0, "1"), (1.2, 0)])
def test_invalid_sequence_arguments_are_rejected(left, right):
    with pytest.raises(ValueError):
        Comparison(left, right)


@pytest.mark.parametrize("left, right", [(0, 99), (99, 0), (0, 3), (7, 0), (0, 42)])
def test_missing_or_unrelated_sequence_is_not_found(left, right):
    assert compare(journal(), left, right) == {"reason": "not_found"}


@pytest.mark.parametrize("records, selected", [
    ([base(0), entry(1, "inicio"), base(2)], 0),
    ([cycle(0), entry(1, "inicio"), base(2)], 0),
    ([entry(0, "inicio"), cycle(1), base(2)], 1),
    ([entry(0, "inicio"), entry(1, "fim"), base(2)], 0),
    ([entry(0, "inicio"), base(1), entry(2, "fim"), cycle(3)], 3),
])
def test_no_start_or_no_earlier_base_is_missing_baseline(records, selected):
    assert compare(records, selected, selected) == {"reason": "missing_baseline"}


@pytest.mark.parametrize("selected", [0, 1, 2, 3])
def test_two_bases_in_one_run_are_ambiguous_even_when_the_second_is_later(selected):
    records = [entry(0, "inicio"), base(1), cycle(2), base(3),
               entry(4, "inicio"), base(5), cycle(6)]
    assert compare(records, selected, 5) == {"reason": "ambiguous_baseline"}


def test_duplicate_base_in_another_run_does_not_contaminate_selected_endpoints():
    records = journal() + [base(11)]
    assert "delta" in compare(records, 0, 6)
    assert compare(records, 8, 6) == {"reason": "ambiguous_baseline"}


@pytest.mark.parametrize("field, invalid", [
    ("commit", None), ("commit", "f" * 39), ("commit", "F" * 40),
    ("manifesto_sha256", "private"), ("avaliador_sha256", None),
    ("referencias_sha256", "g" * 64),
])
@pytest.mark.parametrize("selected", [0, 4])
def test_missing_or_invalid_identity_is_inconclusive(field, invalid, selected):
    seq = 1 if selected == 0 else 5
    records = replace_data(journal(), seq, **{field: invalid})
    assert compare(records, 0, 4) == {"reason": "missing_identity"}


@pytest.mark.parametrize("field, reason", [
    ("manifesto_sha256", "manifest_mismatch"),
    ("avaliador_sha256", "evaluator_mismatch"),
    ("referencias_sha256", "reference_mismatch"),
])
def test_each_sealed_input_must_match(field, reason):
    records = replace_data(journal(), 5, **{field: "f" * 64})
    assert compare(records, 0, 6) == {"reason": reason}


@pytest.mark.parametrize("repeated", [None, {}, {"completos": 5}, {**BASE, "bytes": 101},
                                        {**BASE, "completos": True}])
def test_candidate_must_repeat_every_filtered_baseline_metric(repeated):
    records = replace_data(journal(), 2, metricas_base=repeated)
    assert compare(records, 0, 2) == {"reason": "baseline_mismatch"}


@pytest.mark.parametrize("state", [None, "PROPOSTO", "private-free-form", [], 4])
def test_invalid_cycle_decision_is_not_a_comparable_candidate(state):
    records = replace_data(journal(), 2, estado=state)
    assert compare(records, 0, 2) == {"reason": "missing_identity"}


@pytest.mark.parametrize("metrics", [None, {}, {"completos": 5}, {**BASE, "bytes": -1},
                                     {**BASE, "completos": 9}, {**BASE, "falhas": 9},
                                     {**BASE, "precisao": float("nan")}, {**BASE, "casos": True}])
def test_invalid_metrics_are_reported_without_exposing_inputs(metrics):
    records = replace_data(journal(), 2, metricas_candidato=metrics)
    assert compare(records, 0, 2) == {"reason": "missing_metrics"}


def test_invalid_baseline_metrics_cannot_be_promoted_by_a_matching_cycle():
    invalid = {**BASE, "falhas": 9}
    records = replace_data(journal(), 1, metricas=invalid)
    records = replace_data(records, 2, metricas_base=invalid)
    assert compare(records, 0, 2) == {"reason": "missing_metrics"}


def test_case_counts_must_match_between_endpoints_and_each_candidates_own_baseline():
    records = replace_data(journal(), 5, metricas={**OTHER_BASE, "casos": 9})
    assert compare(records, 0, 5) == {"reason": "cases_mismatch"}
    records = replace_data(journal(), 2, metricas_candidato={**CANDIDATE, "casos": 9})
    records = replace_data(records, 6, metricas_candidato={**CANDIDATE, "casos": 9})
    assert compare(records, 2, 6) == {"reason": "cases_mismatch"}
    empty = {**BASE, "casos": 0, "completos": 0, "falhas": 0}
    assert compare(replace_data(journal(), 1, metricas=empty), 0, 1) == {"reason": "cases_mismatch"}


def test_only_safe_fields_are_returned_and_filtered_base_metrics_are_matched():
    secret = "private-sensitive-value"
    records = replace_data(journal(), 1, metricas={**BASE, "extra": secret}, suite=[secret])
    records = replace_data(records, 2, metricas_base={**BASE, "other": secret},
                           metricas_candidato={**CANDIDATE, "reason": secret},
                           patch_id=secret, diff=secret, fonte=secret, motivos=[secret])
    result = compare(records, 0, 2)
    assert result["to"]["patch_id"] is None
    assert result["to"]["metrics"] == CANDIDATE
    assert secret not in json.dumps(result)


def test_result_is_an_independent_snapshot():
    comparison = Comparison(0, 2)
    for record in journal():
        comparison.add(record)
    first = comparison.result()
    first["from"]["metrics"]["bytes"] = 999
    assert comparison.result()["from"]["metrics"] == BASE


def test_memory_does_not_grow_with_unselected_runs_or_cycle_payloads():
    comparison = Comparison(0, 4)
    tracemalloc.start()
    try:
        for i in range(3000):
            seq = i * 4
            comparison.add(entry(seq, "inicio"))
            comparison.add(base(seq + 1))
            comparison.add(cycle(seq + 2, diff=str(i) + "x" * 4096))
            comparison.add(entry(seq + 3, "fim"))
        current, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert "delta" in comparison.result()
    assert current < 1_500_000
