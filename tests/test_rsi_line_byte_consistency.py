"""Line and byte measurements must describe a possible benchmark selection."""
import math

import pytest

from anaconda_harness.rsi_metrics import InconsistentMetrics, Metrics
from tests.test_ab_context import ab as benchmark


ARM = "anaconda"
PRIVATE = "private-source-marker"
PATH = "private-source.py"
ERROR = "JSON do avaliador incoerente: agregados não batem com os casos."


def measured(source, numbers, *, prefix=""):
    case = benchmark.Case(
        id=PRIVATE, language="python", files={PATH: source}, query=PRIVATE,
        target_file=PATH, target_symbol=PRIVATE, defect=PRIVATE,
        essential=frozenset({(PATH, 1)}), relevant=frozenset({(PATH, 1)}),
    )
    selected = frozenset((PATH, number) for number in numbers)
    selection = benchmark._simple_selection(selected, case.files)
    selection = benchmark.Selection(selected, prefix + selection.text, selection.line_text)
    return benchmark.calculate_metrics(selection, case, lambda text: len(text.encode("utf-8")))


def report(*lines):
    return {
        "casos": [{"id": PRIVATE, "defeito": PRIVATE, "arquivo": PATH,
                   "bracos": {ARM: line}} for line in lines],
        "agregados": {"geral": {ARM: benchmark.aggregate_arm(lines)}},
    }


def assert_inconsistent(data):
    with pytest.raises(InconsistentMetrics) as caught:
        Metrics.from_ab(data)
    assert str(caught.value) == ERROR
    assert PRIVATE not in str(caught.value)
    assert PATH not in str(caught.value)


@pytest.mark.parametrize("source,numbers,prefix,expected", [
    ("\n", (), "", (0, 0, 0)),
    ("\n", (), "frame:", (0, 0, 6)),
    ("\n", (1,), "", (1, 0, 0)),
    ("\n\n\n", (1, 2, 3), "", (3, 2, 2)),
    ("ç\n🚀\n", (1, 2), "", (2, 7, 7)),
    ("ç\n🚀\n", (1, 2), "frame:", (2, 7, 13)),
], ids=["empty-selection", "empty-framed", "one-blank-line", "three-blank-lines",
        "unicode", "unicode-framed"])
def test_accepts_actual_benchmark_line_and_byte_boundaries(source, numbers, prefix, expected):
    line = measured(source, numbers, prefix=prefix)
    assert (line["linhas"], line["bytes_linhas"], line["bytes"]) == expected
    metrics = Metrics.from_ab(report(line))
    assert metrics.bytes == expected[2]
    assert metrics.cases == 1


class IntegerSubclass(int):
    pass


@pytest.mark.parametrize("value", [
    True, False, -1, 1.0, None, PRIVATE, IntegerSubclass(1),
], ids=["true", "false", "negative", "float", "null", "text", "int-subclass"])
def test_present_line_count_requires_an_exact_nonnegative_int(value):
    line = measured("x\n", (1,))
    line["linhas"] = value
    assert_inconsistent(report(line))


@pytest.mark.parametrize("count,line_bytes,total_bytes", [
    (0, 1, 1),
    (2, 0, 0),
    (3, 1, 1),
    (4, 2, 10),
    (1, 2, 1),
    (3, 2, 1),
    (10**100, 0, 0),
], ids=["zero-lines-with-content", "one-separator-missing", "two-separators-missing",
        "separators-missing-despite-framing", "line-bytes-exceed-total",
        "separators-exceed-total", "huge-line-count"])
def test_impossible_line_and_byte_counts_are_rejected_with_consistent_aggregates(
        count, line_bytes, total_bytes):
    line = measured("\n", ())
    line.update(linhas=count, bytes_linhas=line_bytes, bytes=total_bytes)
    assert_inconsistent(report(line))


def test_surplus_bytes_in_another_case_cannot_hide_an_impossible_case():
    bad = measured("x\n", (1,))
    bad.update(bytes_linhas=2, bytes=1)
    other = measured("\n", (), prefix="extra bytes")
    data = report(bad, other)
    aggregate = data["agregados"]["geral"][ARM]
    assert aggregate["bytes_linhas_total"] <= aggregate["bytes_total"]
    assert_inconsistent(data)


@pytest.mark.parametrize("precision", [0.1, 0.5, math.nextafter(2 / 3, 0.0),
                                       math.nextafter(2 / 3, 1.0), 1e-320])
def test_three_selected_lines_require_an_integer_number_of_hits_without_an_oracle(precision):
    line = measured("a\nb\nc\n", (1, 2, 3))
    line["precisao_relevantes"] = precision
    assert_inconsistent(report(line))


@pytest.mark.parametrize("selected,precision,essential,relevant", [
    (0, 0.0, 1.0, 1.0), (0, 1.0, 0.0, 0.0), (0, 0.0, 0.0, 0.5),
    (1, 0.0, 0.5, 0.5), (2, 0.5, 0.0, 0.0), (3, 0.0, 0.0, 0.25),
])
def test_zero_hits_must_agree_with_each_reported_recall(selected, precision, essential, relevant):
    line = measured("a\nb\nc\n", range(1, selected + 1))
    line.update(precisao_relevantes=precision, recall_essenciais=essential, completo=essential == 1,
                recall_relevantes=relevant)
    assert_inconsistent(report(line))


def test_essential_hits_without_optional_relevant_recall_still_need_positive_precision():
    line = measured("a\nb\n", (1, 2))
    line["precisao_relevantes"] = 0
    data = report(line)
    del line["recall_relevantes"]
    del data["agregados"]["geral"][ARM]["recall_relevantes_medio"]
    assert_inconsistent(data)


@pytest.mark.parametrize("selected", range(1, 12))
def test_all_integer_hit_counts_allow_nonessential_relevant_rows(selected):
    for hits in range(selected + 1):
        line = measured("x\n" * selected, range(1, selected + 1))
        line.update(precisao_relevantes=hits / selected, recall_essenciais=0, completo=False,
                    recall_relevantes=hits / (selected + 1))
        metrics = Metrics.from_ab(report(line))
        assert metrics.precision == hits / selected and metrics.essential_recall == 0


def test_failed_selection_is_counted_without_disclosing_its_error():
    line = measured("\n", ())
    line["erro"] = f"{PRIVATE} {PATH}"
    metrics = Metrics.from_ab(report(line))
    assert metrics.failures == 1
    assert PRIVATE not in str(metrics)
    assert PATH not in str(metrics)


def test_invalid_failed_selection_does_not_disclose_its_error():
    line = measured("\n", ())
    line.update(linhas=2, erro=f"{PRIVATE} {PATH}")
    assert_inconsistent(report(line))


@pytest.mark.parametrize("missing", [(), ("linhas",), ("bytes_linhas",),
                                      ("linhas", "bytes_linhas")])
def test_legacy_reports_can_omit_optional_line_measurements(missing):
    line = measured("\n\n\n", (1, 2, 3))
    data = report(line)
    for key in missing:
        del line[key]
    if "bytes_linhas" in missing:
        del data["agregados"]["geral"][ARM]["bytes_linhas_total"]
    assert Metrics.from_ab(data).bytes == 2


def test_mixed_legacy_and_current_cases_remain_compatible():
    current = measured("\n\n\n", (1, 2, 3))
    legacy = measured("x\n", (1,))
    data = report(current, legacy)
    del legacy["linhas"]
    del legacy["bytes_linhas"]
    del data["agregados"]["geral"][ARM]["bytes_linhas_total"]
    metrics = Metrics.from_ab(data)
    assert (metrics.cases, metrics.bytes) == (2, 3)


def test_bytes_still_bound_line_bytes_when_line_count_is_absent():
    line = measured("x\n", (1,))
    del line["linhas"]
    line["bytes_linhas"] = 2
    assert_inconsistent(report(line))


def test_reported_line_bytes_total_requires_each_case_value():
    line = measured("\n", (1,))
    data = report(line)
    del line["bytes_linhas"]
    assert_inconsistent(data)


def test_missing_required_total_bytes_is_rejected_without_disclosure():
    line = measured("x\n", (1,))
    data = report(line)
    del line["bytes"]
    assert_inconsistent(data)


@pytest.mark.parametrize("value", [True, False, -1, 1.0, None, PRIVATE],
                         ids=["true", "false", "negative", "float", "null", "text"])
def test_invalid_line_byte_values_are_rejected_even_without_optional_total(value):
    line = measured("x\n", (1,))
    data = report(line)
    del data["agregados"]["geral"][ARM]["bytes_linhas_total"]
    line["bytes_linhas"] = value
    assert_inconsistent(data)
