"""Offline behavior of minimization against recorded synthetic outcomes."""

import json

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli
from anaconda_harness.validation import minimize


def observation(conditions, outcome, failure_id="same"):
    result = {"conditions": list(conditions), "outcome": outcome}
    if outcome == "fail":
        result["failure_id"] = failure_id
    return result


def write_case(tmp_path, conditions, observations):
    case = tmp_path / "case.json"
    case.write_text(json.dumps({"conditions": conditions, "failure_id": "same", "observations": observations}),
                    encoding="utf-8")
    return case


def test_finds_smaller_observed_failure_outside_first_partition(tmp_path):
    initial = ["a", "b", "c", "d", "e", "f"]
    path = write_case(tmp_path, initial, [
        observation(initial, "fail"),
        observation(["a", "b", "c"], "fail"),
        observation(["e", "f"], "fail"),
        observation(["e"], "pass"),
        observation(["f"], "pass"),
    ])

    result = minimize(path)

    assert result["reduced"] == ["e", "f"]
    assert result["one_minimal"] is True
    assert result["minimality"] == "one_minimal"
    assert result["minimum_observed_count"] == 1
    assert result["oracle_queries"] == 2
    assert result["unresolved_neighbors"] == 0
    assert result["unresolved_neighbor_details"] == []
    assert result["unresolved_neighbor_details_omitted"] == 0


@pytest.mark.parametrize("reverse", [False, True])
def test_ties_follow_initial_order_and_count_distinct_sets(tmp_path, reverse):
    initial = ["z", "y", "a", "x", "b", "v"]
    rows = [
        observation(initial, "fail"),
        observation(["x", "z"], "fail"),
        observation(["a", "y"], "fail"),
        observation(["z", "x"], "fail"),
        observation(["x"], "pass"),
        observation(["z"], "fail", "other"),
    ]
    if reverse:
        rows.reverse()

    result = minimize(write_case(tmp_path, initial, rows))

    assert result["reduced"] == ["z", "x"]
    assert result["minimum_observed_count"] == 2
    assert result["observations"] == 5
    assert result["one_minimal"] is True
    assert result["oracle_queries"] == 2


def test_unresolved_neighbors_distinguish_missing_from_recorded_unresolved(tmp_path):
    initial = ["a", "b", "c", "d"]
    rows = [
        observation(initial, "fail"),
        observation(["a", "c", "d"], "unresolved"),
        observation(["a", "b", "d"], "fail", "other"),
        observation(["a", "b", "c"], "pass"),
    ]

    result = minimize(write_case(tmp_path, initial, rows))

    assert result["reduced"] == initial
    assert result["one_minimal"] is False
    assert result["minimality"] == "unconfirmed"
    assert result["unresolved_neighbors"] == 2
    assert result["unresolved_neighbor_details"] == [
        {"remove": "a", "status": "absent"},
        {"remove": "b", "status": "unresolved"},
    ]
    assert result["unresolved_neighbor_details_omitted"] == 0
    assert result["oracle_queries"] == 4


def test_unresolved_neighbor_details_are_bounded(tmp_path):
    initial = [f"condition-{index}" for index in range(40)]
    result = minimize(write_case(tmp_path, initial, [observation(initial, "fail")]))

    assert result["unresolved_neighbors"] == 40
    assert len(result["unresolved_neighbor_details"]) == 32
    assert result["unresolved_neighbor_details"][0] == {"remove": "condition-0", "status": "absent"}
    assert result["unresolved_neighbor_details"][-1] == {"remove": "condition-31", "status": "absent"}
    assert result["unresolved_neighbor_details_omitted"] == 8
    assert result["oracle_queries"] == 40
    assert result["one_minimal"] is False


@pytest.mark.parametrize("initial", [[], ["a", "b"]])
def test_empty_failure_is_one_minimal_without_neighbor_queries(tmp_path, initial):
    rows = [observation(initial, "fail")]
    if initial:
        rows.append(observation([], "fail"))

    result = minimize(write_case(tmp_path, initial, rows))

    assert result["reduced"] == []
    assert result["one_minimal"] is True
    assert result["minimality"] == "one_minimal"
    assert result["minimum_observed_count"] == 1
    assert result["oracle_queries"] == 0
    assert result["unresolved_neighbors"] == 0
    assert result["unresolved_neighbor_details"] == []
    assert result["unresolved_neighbor_details_omitted"] == 0


@pytest.mark.parametrize("other", [
    observation(["b", "a"], "pass"),
    observation(["b", "a"], "unresolved"),
    observation(["b", "a"], "fail", "other"),
])
def test_conflicting_results_for_same_set_are_rejected(tmp_path, other):
    initial = ["a", "b"]
    path = write_case(tmp_path, initial, [observation(initial, "fail"), other])

    with pytest.raises(ValueError, match="contradit"):
        minimize(path)


@pytest.mark.parametrize("observations", [
    [],
    [observation(["a", "b"], "pass")],
    [observation(["a", "b"], "unresolved")],
    [observation(["a", "b"], "fail", "other")],
])
def test_original_must_reproduce_requested_failure(tmp_path, observations):
    path = write_case(tmp_path, ["a", "b"], observations)

    with pytest.raises(ValueError, match="conjunto original"):
        minimize(path)


def test_observation_cannot_add_condition_outside_original(tmp_path):
    initial = ["a", "b"]
    path = write_case(tmp_path, initial, [
        observation(initial, "fail"),
        observation(["c"], "fail"),
    ])

    with pytest.raises(ValueError, match="desconhecida"):
        minimize(path)


def test_cli_returns_synthetic_recorded_result_without_provider(tmp_path, capsys, monkeypatch):
    initial = ["a", "b", "c", "d", "e", "f"]
    path = write_case(tmp_path, initial, [
        observation(initial, "fail"),
        observation(["a", "b", "c"], "fail"),
        observation(["e", "f"], "fail"),
        observation(["e"], "unresolved"),
    ])

    def no_provider(*args, **kwargs):
        raise AssertionError("the offline CLI must not invoke a provider")

    monkeypatch.setattr(repository_actions.codex, "review", no_provider)
    assert cli.main(["--minimize", str(path), "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["reduced"] == ["e", "f"]
    assert result["oracle"] == "recorded_outcomes"
    assert result["minimum_observed_count"] == 1
    assert result["one_minimal"] is False
    assert result["unresolved_neighbor_details"] == [
        {"remove": "e", "status": "absent"},
        {"remove": "f", "status": "unresolved"},
    ]
