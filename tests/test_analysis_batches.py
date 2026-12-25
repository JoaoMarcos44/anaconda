"""An analysis that leaves files out says how to reach them."""
import pytest

from anaconda_harness import terminal_reports


@pytest.mark.parametrize("reason", ["total_size", "file_limit"])
def test_a_capture_that_leaves_files_out_points_to_the_batches(reason):
    result = {"coverage": {"skipped": {reason: 3}}}
    assert [line.text for line in terminal_reports._batch_hint(result)] == [
        "Use /analyze --batch=1 to go through all the files, one batch at a time."]
    assert "anaconda analyze --batch=1" in terminal_reports._batch_hint(result, True)[0].text


@pytest.mark.parametrize("coverage", [{}, {"skipped": {"file_size": 1, "binary": 2}}, {"skipped": {"file_limit": 0}},
                                      {"skipped": {"total_size": 9}, "source_batch": {"number": 1, "count": 3}}])
def test_no_hint_when_a_batch_would_not_help(coverage):
    assert terminal_reports._batch_hint({"coverage": coverage}) == []
