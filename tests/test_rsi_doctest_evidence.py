"""Existing doctests must preserve their selected definition and active examples."""
import sys

import pytest

from anaconda_harness import sandbox_git


COMMAND = [
    sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
    "--rootdir=.", "--confcutdir=.", "--doctest-modules", "calc.py",
]
SOURCE = '''\
def increment(value):
    """
    >>> increment(1)
    2
    >>> increment(2)
    3
    """
    return value + 1
'''
BRANCHES = '''\
pick_first = {pick_first}
if pick_first:
    def increment(value):
        """
        >>> increment(1)
        2
        >>> increment(2)
        3
        """
        return value + 1
else:
    def increment(value):
        """
        >>> increment(1)
        2
        >>> increment(2)
        3
        """
        return value + 1
'''
SECOND_EXAMPLE = "    >>> increment(2)\n    3\n"
SKIPPED_EXAMPLE = "    >>> increment(2)  # doctest: +SKIP\n    3\n"
REPLACEMENT_EXAMPLE = "    >>> increment(3)\n    4\n"


def _run(folder, source, *, collect, plugin=""):
    folder.mkdir()
    if plugin:
        (folder / "conftest.py").write_text(plugin, encoding="utf-8")
    (folder / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (folder / "calc.py").write_text(source, encoding="utf-8")
    result = sandbox_git.execute_reviewed(
        COMMAND, folder, 60, require_complete=True, collect_suite=collect,
    )
    assert not result.timed_out, result.output
    return result


def _compare(tmp_path, baseline_source, candidate_source):
    baseline = _run(tmp_path / "baseline", baseline_source, collect=True)
    candidate = _run(tmp_path / "candidate", candidate_source, collect=False)
    assert baseline.code == 0 and baseline.suite is not None, baseline.output
    assert baseline.suite.collected, baseline.output
    return baseline, candidate


def _assert_preserved(baseline, candidate):
    assert candidate.code == 0 and candidate.suite is not None, candidate.output
    assert candidate.suite.preserves(baseline.suite)


def _assert_not_proven(baseline, candidate):
    # Both sessions completed successfully. Only the comparison exposes the missing coverage.
    assert candidate.code == 0 and candidate.suite is not None, candidate.output
    assert not candidate.suite.preserves(baseline.suite)


@pytest.mark.parametrize("pick_first", [True, False])
def test_unchanged_doctest_is_preserved_across_directories(tmp_path, pick_first):
    source = BRANCHES.format(pick_first=pick_first)
    baseline, candidate = _compare(tmp_path, source, source)
    _assert_preserved(baseline, candidate)
    assert len(candidate.suite.collected) == 3  # One parent and two active examples.
    assert candidate.suite == baseline.suite and not candidate.suite.skipped


def test_same_doctest_name_cannot_select_a_different_definition(tmp_path):
    baseline, candidate = _compare(
        tmp_path, BRANCHES.format(pick_first=True), BRANCHES.format(pick_first=False),
    )
    _assert_not_proven(baseline, candidate)


@pytest.mark.parametrize("replacement", [
    pytest.param(SKIPPED_EXAMPLE, id="partially-skipped"),
    pytest.param("", id="removed"),
    pytest.param(REPLACEMENT_EXAMPLE, id="replaced"),
])
def test_active_doctest_examples_cannot_disappear_or_change(tmp_path, replacement):
    candidate_source = SOURCE.replace(SECOND_EXAMPLE, replacement).replace(
        "return value + 1", "return value + 1 if value != 2 else value",
    )
    baseline, candidate = _compare(tmp_path, SOURCE, candidate_source)
    _assert_not_proven(baseline, candidate)


def test_unchanged_preexisting_partial_skip_is_preserved(tmp_path):
    source = SOURCE.replace(SECOND_EXAMPLE, SKIPPED_EXAMPLE)
    baseline, candidate = _compare(tmp_path, source, source)
    _assert_preserved(baseline, candidate)
    assert len(candidate.suite.collected) == 2 and candidate.suite == baseline.suite


def test_adding_an_example_preserves_all_previous_checks(tmp_path):
    extended = SOURCE.replace(SECOND_EXAMPLE, SECOND_EXAMPLE + REPLACEMENT_EXAMPLE)
    baseline, candidate = _compare(tmp_path, SOURCE, extended)
    _assert_preserved(baseline, candidate)


def test_enabling_an_existing_skipped_example_preserves_the_suite(tmp_path):
    source = SOURCE.replace(SECOND_EXAMPLE, SKIPPED_EXAMPLE)
    baseline, candidate = _compare(tmp_path, source, SOURCE)
    _assert_preserved(baseline, candidate)


def test_changed_expected_output_does_not_prove_the_original_example(tmp_path):
    candidate_source = SOURCE.replace(SECOND_EXAMPLE, "    >>> increment(2)\n    2\n").replace(
        "return value + 1", "return value + 1 if value != 2 else value",
    )
    baseline, candidate = _compare(tmp_path, SOURCE, candidate_source)
    _assert_not_proven(baseline, candidate)


@pytest.mark.parametrize("change", [
    "item.dtest.examples[1].options[doctest.SKIP] = True",
    "item.dtest.examples[1].want = '2\\n'",
    "item.dtest.examples.pop()",
])
def test_examples_changed_after_collection_cannot_pass(tmp_path, change):
    plugin = (
        "import doctest\n"
        "def pytest_runtest_setup(item):\n"
        f"    {change}\n"
    )
    broken = SOURCE.replace("return value + 1", "return value + 1 if value != 2 else value")
    candidate = _run(tmp_path / "candidate", broken, collect=False, plugin=plugin)
    assert candidate.code == sandbox_git.UNPROVEN_CODE and candidate.suite is None, candidate.output


def test_successful_item_needs_the_actual_doctest_runner(tmp_path):
    plugin = "def pytest_runtest_setup(item):\n    item.runtest = lambda: None\n"
    candidate = _run(tmp_path / "no-examples", SOURCE, collect=False, plugin=plugin)
    assert candidate.code == sandbox_git.UNPROVEN_CODE and candidate.suite is None, candidate.output
    assert "1 passed" in candidate.output


def test_examples_from_multiple_functions_use_independent_counts(tmp_path):
    source = SOURCE + "\n" + SOURCE.replace("increment", "increment_more")
    baseline, candidate = _compare(tmp_path, source, source)
    _assert_preserved(baseline, candidate)


def test_unskipped_doctest_failure_is_rejected(tmp_path):
    broken = SOURCE.replace("return value + 1", "return value + 1 if value != 2 else value")
    baseline, candidate = _compare(tmp_path, SOURCE, broken)
    assert candidate.code == sandbox_git.UNPROVEN_CODE and candidate.suite is None, candidate.output
    assert "Doctest failed" in candidate.output or "DocTestFailure" in candidate.output, candidate.output
