"""Optional A/B aggregates must agree with the measurements behind them."""
from copy import deepcopy
import math

import pytest

from anaconda_harness.rsi_metrics import InconsistentMetrics, Metrics, check_breakdown
from tests.test_ab_context import ab as ab_contexto


ARM = "anaconda"
ERROR = "JSON do avaliador incoerente: agregados não batem com os casos."
PRIVATE = "private-case-content"
OPTIONAL = (
    "recall_relevantes_medio", "fracao_completos", "bytes_linhas_total", "tokens_total",
    "bytes_por_caso_completo", "tokens_por_caso_completo",
)
INPUTS = ("recall_relevantes", "bytes_linhas", "tokens_aprox")


def report(cases):
    """Build each aggregate using the evaluator, including each language group."""
    def aggregate(subset):
        return {ARM: ab_contexto.aggregate_arm([case["bracos"][ARM] for case in subset])}

    languages = {case["linguagem"] for case in cases}
    return {"casos": cases, "agregados": {
        "geral": aggregate(cases),
        "por_linguagem": {
            language: aggregate([case for case in cases if case["linguagem"] == language])
            for language in languages
        },
    }}


def case_with_selection(ident, language, numbers, *, essential=(1, 2), relevant=(3, 4), text=None):
    file = "private-source.py"
    contents = ("a", "bb", "ccc", "dddd", "eeeee")
    case = ab_contexto.Case(
        id=ident, language=language, files={file: "\n".join(contents) + "\n"},
        query=PRIVATE, target_file=file, target_symbol="a", defect=PRIVATE,
        essential=frozenset((file, number) for number in essential),
        relevant=frozenset((file, number) for number in relevant),
    )
    line_text = "\n".join(contents[number - 1] for number in numbers)
    selection = ab_contexto.Selection(
        frozenset((file, number) for number in numbers),
        line_text if text is None else text,
        line_text,
    )

    def count_tokens(value):
        return (len(value.encode("utf-8")) + 3) // 4

    return {"id": ident, "linguagem": language, "defeito": PRIVATE,
            "bracos": {ARM: ab_contexto.calculate_metrics(selection, case, count_tokens)}}


@pytest.fixture
def measurement():
    cases = [
        case_with_selection("private-1", "python", (1, 2), text="wire:a\nbbX"),
        case_with_selection("private-2", "python", (1, 2, 3), text="wire:a\nbb\nccc"),
        case_with_selection("private-3", "python", (1, 2, 3, 4, 5),
                            text="wire:a\nbb\nccc\ndddd\neeeee"),
        case_with_selection("private-4", "python", (1, 3), text="wire:a\nccc"),
        case_with_selection("private-5", "go", (1,), text="a"),
    ]
    return report(cases)


def assert_inconsistent(data, scope):
    with pytest.raises(InconsistentMetrics) as caught:
        if scope == "geral":
            Metrics.from_ab(data)
        else:
            check_breakdown(data)
    assert type(caught.value) is InconsistentMetrics
    assert str(caught.value) == ERROR


def aggregate_at(data, scope):
    if scope == "geral":
        return data["agregados"]["geral"][ARM]
    return data["agregados"]["por_linguagem"][scope][ARM]


def changed_value(name, value):
    if value is None:
        return 1.0
    if name in ("bytes_linhas_total", "tokens_total"):
        return value + 1
    if name in ("recall_relevantes_medio", "fracao_completos"):
        return 0.25 if value == 0.125 else 0.125
    return value + 1.0


def test_evaluator_aggregates_are_accepted_with_nontrivial_rounding(measurement):
    overall = aggregate_at(measurement, "geral")
    python = aggregate_at(measurement, "python")
    go = aggregate_at(measurement, "go")

    assert {name: overall[name] for name in OPTIONAL} == {
        "recall_relevantes_medio": 0.6, "fracao_completos": 0.6,
        "bytes_linhas_total": 37, "tokens_total": 17,
        "bytes_por_caso_completo": 19.3, "tokens_por_caso_completo": 5.7,
    }
    assert (python["casos"], python["completos"], python["bytes_total"], python["tokens_total"]) == (4, 3, 57, 16)
    assert (go["casos"], go["completos"], go["bytes_total"], go["tokens_total"]) == (1, 0, 1, 1)
    assert go["bytes_por_caso_completo"] is go["tokens_por_caso_completo"] is None
    assert Metrics.from_ab(measurement) == Metrics(3, 0.8, 0.96, 58, failures=0, cases=5)
    assert check_breakdown(measurement) == {
        "private-1": (True, False), "private-2": (True, False), "private-3": (True, False),
        "private-4": (False, False), "private-5": (False, False),
    }


@pytest.mark.parametrize("scope", ["geral", "python", "go"])
@pytest.mark.parametrize("name", OPTIONAL)
def test_changing_one_optional_aggregate_is_rejected(measurement, scope, name):
    aggregate = aggregate_at(measurement, scope)
    aggregate[name] = changed_value(name, aggregate[name])
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("name", [OPTIONAL[0], OPTIONAL[1], OPTIONAL[4], OPTIONAL[5]])
@pytest.mark.parametrize("direction", [math.inf, -math.inf])
def test_optional_ratios_must_match_the_evaluator_down_to_one_ulp(measurement, scope, name, direction):
    aggregate = aggregate_at(measurement, scope)
    aggregate[name] = math.nextafter(aggregate[name], direction)
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("name", ["tokens_total", "bytes_linhas_total"])
def test_optional_counts_must_be_integers_even_when_equal_to_floats(measurement, scope, name):
    aggregate = aggregate_at(measurement, scope)
    aggregate[name] = float(aggregate[name])
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("source", INPUTS)
def test_invalid_case_values_cannot_hide_behind_omitted_totals(measurement, scope, source):
    aggregate = aggregate_at(measurement, scope)
    for key in OPTIONAL:
        del aggregate[key]
    measurement["casos"][0]["bracos"][ARM][source] = False
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("name", OPTIONAL)
def test_each_optional_aggregate_is_checked_without_the_other_optional_aggregates(measurement, scope, name):
    aggregate = aggregate_at(measurement, scope)
    for other in OPTIONAL:
        if other != name:
            del aggregate[other]
    if scope == "geral":
        Metrics.from_ab(measurement)
    else:
        check_breakdown(measurement)
    aggregate[name] = changed_value(name, aggregate[name])
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("source", INPUTS)
def test_present_aggregate_requires_every_source_value(measurement, scope, source):
    del measurement["casos"][1]["bracos"][ARM][source]
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
def test_tokens_per_complete_requires_source_even_without_reported_token_total(measurement, scope):
    del aggregate_at(measurement, scope)["tokens_total"]
    del measurement["casos"][1]["bracos"][ARM]["tokens_aprox"]
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("source,value", [
    ("recall_relevantes", 0.25),
    ("bytes_linhas", 5),
    ("tokens_aprox", 4),
])
def test_changing_one_source_value_is_rejected(measurement, scope, source, value):
    measurement["casos"][0]["bracos"][ARM][source] = value
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("source,value", [
    ("recall_relevantes", None), ("recall_relevantes", -0.1),
    ("recall_relevantes", float("nan")), ("recall_relevantes", 10**400),
    ("bytes_linhas", -1), ("bytes_linhas", 4.0), ("bytes_linhas", PRIVATE),
    ("tokens_aprox", -1), ("tokens_aprox", 3.0), ("tokens_aprox", PRIVATE),
])
def test_invalid_source_values_are_rejected_without_exposing_them(measurement, scope, source, value):
    measurement["casos"][0]["bracos"][ARM][source] = value
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("name", OPTIONAL)
@pytest.mark.parametrize("value", [False, True, None, -1, float("inf"), float("nan"), 10**400, PRIVATE],
                         ids=["false", "true", "none", "negative", "infinity", "nan", "overflow", "private"])
def test_invalid_optional_aggregates_have_a_fixed_error(measurement, scope, name, value):
    aggregate_at(measurement, scope)[name] = value
    assert_inconsistent(measurement, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("name", OPTIONAL)
def test_boolean_one_is_not_a_numeric_aggregate(scope, name):
    data = report([case_with_selection("private-single", "python", (1,), essential=(1,), relevant=(), text="a")])
    assert aggregate_at(data, scope)[name] == 1
    aggregate_at(data, scope)[name] = True
    assert_inconsistent(data, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("source", INPUTS)
def test_boolean_one_is_not_a_numeric_source(scope, source):
    data = report([case_with_selection("private-single", "python", (1,), essential=(1,), relevant=(), text="a")])
    line = data["casos"][0]["bracos"][ARM]
    assert line[source] == 1
    line[source] = True
    assert_inconsistent(data, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("name", OPTIONAL[:4])
def test_boolean_zero_is_not_a_numeric_aggregate(scope, name):
    data = report([case_with_selection("private-empty", "python", (), essential=(1,), relevant=(), text="")])
    assert aggregate_at(data, scope)[name] == 0
    aggregate_at(data, scope)[name] = False
    assert_inconsistent(data, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("source", INPUTS)
def test_boolean_zero_is_not_a_numeric_source(scope, source):
    data = report([case_with_selection("private-empty", "python", (), essential=(1,), relevant=(), text="")])
    line = data["casos"][0]["bracos"][ARM]
    assert line[source] == 0
    line[source] = False
    assert_inconsistent(data, scope)


@pytest.mark.parametrize("scope", ["geral", "go"])
@pytest.mark.parametrize("name", ["bytes_por_caso_completo", "tokens_por_caso_completo"])
def test_zero_completes_requires_null_per_complete_value(measurement, scope, name):
    data = report([deepcopy(measurement["casos"][-1])])
    assert aggregate_at(data, scope)[name] is None
    assert Metrics.from_ab(data).complete == 0
    assert check_breakdown(data) == {"private-5": (False, False)}
    aggregate_at(data, scope)[name] = 0
    assert_inconsistent(data, scope)


@pytest.mark.parametrize("scope", ["geral", "python"])
@pytest.mark.parametrize("source,total", [("bytes", "bytes_total"), ("tokens_aprox", "tokens_total")])
def test_overflow_in_per_complete_arithmetic_has_a_fixed_error(scope, source, total):
    data = report([case_with_selection("private-single", "python", (1,), essential=(1,), text="a")])
    data["casos"][0]["bracos"][ARM][source] = 10**400
    aggregate_at(data, scope)[total] = 10**400
    assert_inconsistent(data, scope)


def test_legacy_measurements_without_optional_fields_remain_valid(measurement):
    for case in measurement["casos"]:
        for name in INPUTS:
            del case["bracos"][ARM][name]
    for scope in ("geral", "python", "go"):
        aggregate = aggregate_at(measurement, scope)
        for name in OPTIONAL:
            del aggregate[name]
    assert Metrics.from_ab(measurement) == Metrics(3, 0.8, 0.96, 58, failures=0, cases=5)
    assert len(check_breakdown(measurement)) == 5
