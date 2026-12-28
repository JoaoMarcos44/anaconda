"""Keep the same innermost, source-ordered call groups without rescanning each definition for every line."""
from collections import defaultdict
import random
from types import SimpleNamespace

from anaconda_harness import question_focus, usage_context
from anaconda_harness.python_parsing import reuse_module_trees


def _reference(definitions, uses):
    grouped = defaultdict(set)
    for line in sorted(uses):
        grouped[question_focus.enclosing(definitions, line)].add(line)
    return list(grouped.items())


def _span(name, start, first, last):
    return question_focus.Definition("shop.py", name, "", name, first, first, last, attributes=start)


def test_implicit_headers_ties_and_unenclosed_lines_preserve_original_membership():
    definitions = [
        _span("outer", 5, 6, 50),
        _span("early", 4, 7, 9),
        _span("same_size", 2, 7, 9),
        _span("small", 7, 8, 8),
        _span("late", 37, 40, 62),
    ]
    for order in (definitions, definitions[::-1]):
        for uses in (set(), {10}, {1, 2, 4, 7, 8, 9, 10, 39, 50, 62, 65}, set(range(1, 68))):
            expected = _reference(order, uses)
            assert list(usage_context._grouped_uses(order, uses).items()) == expected


def test_grouping_matches_the_single_line_rule_across_overlaps_and_gaps():
    rng = random.Random(61754)
    for _ in range(350):
        definitions = []
        for n in range(rng.randrange(45)):
            first = rng.randrange(1, 115)
            start = max(1, first - rng.randrange(4))
            definitions.append(_span(str(n), start, first, first + rng.randrange(26)))
        rng.shuffle(definitions)
        uses = set(rng.sample(range(1, 151), rng.randrange(85)))
        assert list(usage_context._grouped_uses(definitions, uses).items()) == _reference(definitions, uses)


def test_a_crowded_file_does_not_rescan_all_definition_starts_for_each_use(monkeypatch):
    length = 500
    files = {
        "fees.py": "def price(n): return n * 2\n",
        "sales.py": "from fees import price\n" + "".join(
            f"def order_{i}():\n    return price({i})\n" for i in range(length)
        ),
    }
    index = SimpleNamespace(entries=dict.fromkeys(files), resolution_paths=list(files), scope="")
    found = {k: question_focus.definitions(k, v) for k, v in files.items()}
    original = question_focus.Definition.start
    inspections = 0

    def observe(definition):
        nonlocal inspections
        inspections += 1
        return original.__get__(definition)

    monkeypatch.setattr(question_focus.Definition, "start", property(observe))
    with reuse_module_trees():
        sites, complete = usage_context._sites(index, files, found, "price", found["fees.py"], float("inf"))
    assert len(sites) == usage_context._MAX_SITES and not complete
    assert [s.definition.name for s in sites] == [f"order_{i}" for i in range(usage_context._MAX_SITES)]
    assert inspections <= 5 * length
