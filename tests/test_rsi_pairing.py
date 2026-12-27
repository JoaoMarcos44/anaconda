"""Exercise per-case pairing and safe aggregate changes in RSI history."""
import json
import statistics

import pytest

from anaconda_harness.rsi_history import RunSummary
from anaconda_harness.rsi_metrics import InconsistentMetrics, case_transitions, check_breakdown


BASE = {"completos": 2, "recall_essencial": 0.5, "precisao": 0.6,
        "bytes": 100, "falhas": 2, "casos": 6}
CANDIDATE = {"completos": 3, "recall_essencial": 0.7, "precisao": 0.6,
             "bytes": 90, "falhas": 1, "casos": 6}
CHANGES = {"completed": 2, "lost": 1, "new_failures": 0, "recovered": 1}


def case(name, complete, failed):
    arm = {"completo": complete, "recall_essenciais": 1.0 if complete else 0.5,
           "precisao_relevantes": 0.6, "bytes": 100}
    if failed:
        arm["erro"] = "synthetic diagnostic"
    result = {"linguagem": "python", "bracos": {"anaconda": arm}}
    if name is not None:
        result["id"] = name
    return result


def breakdown(cases, *, by_language=False):
    data = {"casos": cases, "agregados": {}}
    if by_language:
        arms = [item["bracos"]["anaconda"] for item in cases]
        aggregate = {"casos": len(arms), "completos": sum(arm["completo"] for arm in arms),
                     "falhas": sum("erro" in arm for arm in arms),
                     "bytes_total": sum(arm["bytes"] for arm in arms),
                     "recall_essenciais_medio": statistics.fmean(arm["recall_essenciais"] for arm in arms),
                     "precisao_relevantes_media": statistics.fmean(arm["precisao_relevantes"] for arm in arms)}
        data["agregados"]["por_linguagem"] = {"python": {"anaconda": aggregate}}
    return data


def entry(seq, kind, data=None):
    return {"seq": seq, "tipo": kind, "dados": {} if data is None else data,
            "em": "2026-12-27T12:34:56+00:00"}


def summary_cycle(*, changes=CHANGES, recorded_base=BASE, cycle_base=BASE, candidate=CANDIDATE):
    summary = RunSummary(None, 5)
    for item in [entry(0, "inicio"), entry(1, "base", {"metricas": recorded_base}),
                 entry(2, "ciclo", {"estado": "VALIDADO", "metricas_base": cycle_base,
                                     "metricas_candidato": candidate, "mudancas_casos": changes})]:
        summary.add(item)
    return summary.result()["recent"][0]


@pytest.mark.parametrize("by_language", [False, True])
def test_check_breakdown_returns_only_completion_and_error_presence_by_case_id(by_language):
    cases = [case("private-case-a", True, False), case("private-case-b", False, True),
             case("private-case-c", False, False)]
    cases[2]["bracos"]["anaconda"]["erro"] = None
    result = check_breakdown(breakdown(cases, by_language=by_language))
    assert result == {"private-case-a": (True, False), "private-case-b": (False, True),
                      "private-case-c": (False, True)}


def test_single_legacy_case_without_id_uses_none_as_its_identity():
    assert check_breakdown(breakdown([case(None, True, False)])) == {None: (True, False)}
    assert check_breakdown(breakdown([case(None, False, True)], by_language=True)) == {None: (False, True)}


@pytest.mark.parametrize("cases", [
    [case("duplicate", True, False), case("duplicate", False, False)],
    [case(None, True, False), case("named", False, False)],
    [case("", True, False)], [case("  ", True, False)],
])
def test_invalid_or_duplicate_case_ids_remain_rejected(cases):
    with pytest.raises(InconsistentMetrics):
        check_breakdown(breakdown(cases))


def test_check_breakdown_still_rejects_inconsistent_language_aggregates():
    data = breakdown([case("a", True, False), case("b", False, False)], by_language=True)
    data["agregados"]["por_linguagem"]["python"]["anaconda"]["completos"] = 2
    with pytest.raises(InconsistentMetrics):
        check_breakdown(data)


def test_case_transitions_pair_by_id_when_candidate_order_changes():
    before = breakdown([case("a", False, False), case("b", True, True),
                        case("c", True, False), case("d", False, True)])
    after = breakdown([case("d", False, True), case("c", True, False),
                       case("b", False, False), case("a", True, True)])
    result = case_transitions(check_breakdown(before), check_breakdown(after))
    assert result == {"completed": 1, "lost": 1, "new_failures": 1, "recovered": 1}
    assert all(type(value) is int for value in result.values())


def test_no_changes_and_single_idless_case_are_compared():
    cases = check_breakdown(breakdown([case("a", True, True), case("b", False, False)]))
    assert case_transitions(cases, dict(reversed(list(cases.items())))) == {
        "completed": 0, "lost": 0, "new_failures": 0, "recovered": 0,
    }
    before = check_breakdown(breakdown([case(None, False, True)]))
    after = check_breakdown(breakdown([case(None, True, False)]))
    assert case_transitions(before, after) == {"completed": 1, "lost": 0,
                                               "new_failures": 0, "recovered": 1}


@pytest.mark.parametrize("before, after", [
    ({"private-one": (True, False)}, {"private-two": (True, False)}),
    ({"a": (False, False)}, {"a": (False, False), "b": (True, False)}),
    ({"a": (False, False), "b": (True, False)}, {"a": (False, False)}),
    ({None: (True, False)}, {"named": (True, False)}),
])
def test_case_identity_mismatch_is_rejected_without_reporting_ids(before, after):
    with pytest.raises(InconsistentMetrics) as failure:
        case_transitions(before, after)
    assert "private-one" not in str(failure.value)
    assert "private-two" not in str(failure.value)


def test_recent_cycle_includes_only_the_four_consistent_case_counts():
    recent = summary_cycle()
    assert recent["case_changes"] == CHANGES
    assert set(recent["case_changes"]) == {"completed", "lost", "new_failures", "recovered"}


@pytest.mark.parametrize("base_complete, base_failures, candidate_complete, candidate_failures, changes", [
    (0, 0, 6, 6, {"completed": 6, "lost": 0, "new_failures": 6, "recovered": 0}),
    (6, 6, 0, 0, {"completed": 0, "lost": 6, "new_failures": 0, "recovered": 6}),
    (3, 3, 3, 3, {"completed": 3, "lost": 3, "new_failures": 3, "recovered": 3}),
])
def test_feasible_boundary_counts_and_offsetting_changes_are_preserved(
        base_complete, base_failures, candidate_complete, candidate_failures, changes):
    base = {**BASE, "completos": base_complete, "falhas": base_failures,
            "recall_essencial": base_complete / BASE["casos"]}
    candidate = {**CANDIDATE, "completos": candidate_complete, "falhas": candidate_failures,
                 "recall_essencial": candidate_complete / CANDIDATE["casos"]}
    assert summary_cycle(changes=changes, recorded_base=base, cycle_base=base,
                         candidate=candidate)["case_changes"] == changes


def test_legacy_cycle_without_case_counts_has_no_case_changes_field():
    summary = RunSummary(None, 1)
    for item in [entry(0, "inicio"), entry(1, "base", {"metricas": BASE}),
                 entry(2, "ciclo", {"estado": "VALIDADO", "metricas_base": BASE,
                                     "metricas_candidato": CANDIDATE})]:
        summary.add(item)
    assert "case_changes" not in summary.result()["recent"][0]


@pytest.mark.parametrize("key", list(CHANGES))
def test_incomplete_case_counts_are_omitted(key):
    changes = {name: value for name, value in CHANGES.items() if name != key}
    assert "case_changes" not in summary_cycle(changes=changes)


@pytest.mark.parametrize("changes", [None, [], "private data", {},
    {**CHANGES, "ids": ["private-case-a"]}, {**CHANGES, "extra": 0},
    {**CHANGES, "completed": -1}, {**CHANGES, "lost": 7},
    {**CHANGES, "completed": 10**400}, {**CHANGES, "recovered": float("nan")},
])
def test_malformed_counts_and_extra_keys_are_omitted_without_leaking_ids(changes):
    recent = summary_cycle(changes=changes)
    assert "case_changes" not in recent
    assert "private-case-a" not in json.dumps(recent, allow_nan=False)


@pytest.mark.parametrize("key", list(CHANGES))
@pytest.mark.parametrize("cast", [bool, float])
def test_case_counts_reject_bools_and_floats_even_when_numerically_consistent(key, cast):
    valid = {"completed": 1, "lost": 0, "new_failures": 0, "recovered": 1}
    changes = {**valid, key: cast(valid[key])}
    assert "case_changes" not in summary_cycle(changes=changes)


@pytest.mark.parametrize("changes", [
    {**CHANGES, "completed": 1}, {**CHANGES, "lost": 0},
    {**CHANGES, "new_failures": 1}, {**CHANGES, "recovered": 0},
    {**CHANGES, "completed": 5, "lost": 4},
    {**CHANGES, "new_failures": 5, "recovered": 6},
])
def test_counts_must_match_aggregate_deltas_and_possible_case_bounds(changes):
    assert "case_changes" not in summary_cycle(changes=changes)


@pytest.mark.parametrize("recorded_base, cycle_base, candidate", [
    (None, BASE, CANDIDATE), (BASE, None, CANDIDATE), (BASE, BASE, None),
    (BASE, {**BASE, "bytes": 101}, CANDIDATE),
    ({**BASE, "casos": 7}, BASE, CANDIDATE),
    (BASE, BASE, {**CANDIDATE, "casos": 7}),
    (BASE, BASE, {**CANDIDATE, "completos": 7}),
    (BASE, BASE, {**CANDIDATE, "falhas": True}),
    (BASE, BASE, {key: value for key, value in CANDIDATE.items() if key != "bytes"}),
])
def test_case_counts_need_matching_complete_and_valid_run_metrics(recorded_base, cycle_base, candidate):
    recent = summary_cycle(recorded_base=recorded_base, cycle_base=cycle_base, candidate=candidate)
    assert "case_changes" not in recent


def test_case_counts_never_cross_run_boundaries():
    summary = RunSummary(None, 2)
    for item in [entry(0, "inicio"), entry(1, "base", {"metricas": BASE}),
                 entry(2, "ciclo", {"metricas_base": BASE, "metricas_candidato": CANDIDATE,
                                     "mudancas_casos": CHANGES}),
                 entry(3, "inicio"),
                 entry(4, "ciclo", {"metricas_base": BASE, "metricas_candidato": CANDIDATE,
                                     "mudancas_casos": CHANGES})]:
        summary.add(item)
    assert summary.result()["start_seq"] == 3
    assert "case_changes" not in summary.result()["recent"][0]
