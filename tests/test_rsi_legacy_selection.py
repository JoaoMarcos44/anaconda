"""Old reports still have to describe a selection that fits their recorded bytes."""
from itertools import combinations
import math

import pytest

from anaconda_harness import rsi_cases
from anaconda_harness.rsi_metrics import ARM, InconsistentMetrics


def accepted(case, essential, precision, *, relevant=None, size=100, content=None):
    score = dict(completo=essential == case.essential_lines,
                 recall_essenciais=essential / case.essential_lines,
                 precisao_relevantes=precision, bytes=size)
    if relevant is not None:
        score["recall_relevantes"] = relevant / case.relevant_lines
    if content is not None:
        score["bytes_linhas"] = content
    try:
        checked, hits = case.checked_scores({"bracos": {ARM: score}})
    except InconsistentMetrics:
        return False
    assert checked == score and hits == essential
    return True


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("content,size,valid", [
    (None, 0, False), (None, 2, False), (None, 3, True),
    (0, 100, False), (2, 100, False), (3, 100, True), (4, 100, True),
])
def test_four_selected_lines_require_at_least_three_separators(content, size, valid, known):
    case = rsi_cases._Case(1, "python", 3, 3, 4)
    assert accepted(case, 3, 0.75, relevant=3 if known else None, size=size, content=content) is valid


@pytest.mark.parametrize("content,unrelated,valid", [
    (None, 0, True), (0, 0, True), (1, 0, False), (1, 1, True),
])
def test_a_nonempty_selection_with_zero_hits_needs_an_unrelated_line(content, unrelated, valid):
    case = rsi_cases._Case(1, "python", 1, 1, 1 + unrelated)
    assert accepted(case, 0, 0, content=content) is valid


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("known", [False, True])
def test_legacy_scores_and_byte_bounds_match_exhaustive_subsets(explicit, known):
    # A selected line may be empty. Without a separate line byte count an
    # empty selection can still have a nonzero cost for its surrounding text.
    for total in range(1, 6):
        ratios = {i / n for n in range(1, total + 1) for i in range(n + 1)}
        ratios.update([math.nextafter(0.5, 0), math.nextafter(0.5, 1), 0.99])
        for relevant in range(1, total + 1):
            for essential in range(1, relevant + 1):
                case = rsi_cases._Case(1, "python", essential, relevant, total)
                for size in range(total + 1):
                    possible = set()
                    for count in range(total + 1):
                        if count > size + 1 or (not count and explicit and size):
                            continue
                        for chosen in combinations(range(total), count):
                            hits = sum(n < essential for n in chosen)
                            matches = sum(n < relevant for n in chosen)
                            possible.add((hits, matches if known else None, matches / count if count else 0.0))
                    for hits in range(essential + 1):
                        for matches in (range(relevant + 1) if known else [None]):
                            for ratio in ratios:
                                result = accepted(case, hits, ratio, relevant=matches,
                                                  size=size + 50 if explicit else size,
                                                  content=size if explicit else None)
                                assert result == ((hits, matches, ratio) in possible), (
                                    total, relevant, essential, hits, matches, ratio, size)


def test_many_possible_hit_counts_do_not_require_a_search_for_each_one(monkeypatch):
    case = rsi_cases._Case(1, "python", 2, 100_002, 200_002)
    original = rsi_cases._possible_precision
    calls = 0

    def observe(*args, **kwargs):
        nonlocal calls
        calls += 1
        assert calls <= 12
        return original(*args, **kwargs)

    monkeypatch.setattr(rsi_cases, "_possible_precision", observe)
    # The first attainable hit count is far from the lower bound.
    assert accepted(case, 1, 99_991 / 100_000, size=199_999)
    assert not accepted(case, 1, math.nextafter(99_991 / 100_000, 1), size=199_999)
    assert not accepted(case, 1, 99_991 / 100_000, size=99_998)
    assert accepted(case, 1, 99_991 / 100_000, size=99_999)
    assert not accepted(case, 1, 1 / 100_002, size=200_002)
    assert accepted(case, 1, 1 / 100_001, size=200_002)


@pytest.mark.parametrize("size,valid", [(98, False), (99, True), (120, True)])
def test_a_reduced_fraction_may_require_multiple_copies_to_fit_hits(size, valid):
    case = rsi_cases._Case(1, "python", 50, 1_000, 2_000)
    # Half precision and at least 50 hits require at least 100 selected lines.
    assert accepted(case, 50, 0.5, size=size) is valid


@pytest.mark.parametrize("minimum,other,unrelated,size", [
    (1, 31, 42, 65), (1, 32, 42, 65), (3, 75, 12, 72),
    (27, 53, 64, 80), (32, 46, 14, 120),
])
def test_wide_hit_ranges_match_independent_integer_counts(minimum, other, unrelated, size):
    # Compare the shortcut and the small-range search with every achievable
    # ratio, including adjacent floats and ratios that exceed either bound.
    case = rsi_cases._Case(1, "python", minimum, minimum + other, minimum + other + unrelated)
    possible = {hits / count for count in range(1, min(size + 1, case.source_lines) + 1)
                for hits in range(minimum, min(case.relevant_lines, count) + 1)
                if count - hits <= unrelated}
    samples = {hits / count for count in range(1, case.source_lines + 2) for hits in range(count + 1)}
    samples.update(math.nextafter(value, direction) for value in possible for direction in (0, 1))
    for ratio in samples:
        assert accepted(case, minimum, ratio, size=size) == (ratio in possible), ratio


@pytest.mark.parametrize("count", [2**26 - 1, 2**26, 2**26 + 1])
def test_byte_cutoff_and_adjacent_floats_at_large_selection_sizes(count):
    case = rsi_cases._Case(1, "python", 1, 61, count)
    ratio = 61 / count
    assert math.gcd(61, count) == 1
    assert accepted(case, 1, ratio, size=count - 1)
    assert not accepted(case, 1, ratio, size=count - 2)
    for direction in (0, 1):
        assert not accepted(case, 1, math.nextafter(ratio, direction), size=count)
