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


def test_the_analysis_screen_names_the_first_files_and_the_report_all_of_them(monkeypatch):
    files = [{"path": f"src/M{n:02}.java", "language": "Java", "mode": "tree_sitter", "lines": n, "sha256": "ab" * 32, "spans": [], "omitted_spans": 0,
              "imports": []} for n in range(20)]
    result = {"audit_id": "audit_1", "forensics": {"files": files, "languages": {"Java": 20}}}
    text = lambda blocks: "\n".join(str(getattr(block, "text", "")) for block in blocks)
    monkeypatch.setenv("ANACONDA_LANG", "en")
    brief = text(terminal_reports._forensic_blocks(result, brief=True))
    assert "src/M05.java" in brief and "src/M06.java" not in brief and "SHA-256" not in brief and "… and 14 more files. Use /report" in brief
    assert "Use anaconda report audit_1" in text(terminal_reports._forensic_blocks(result, brief=True, one_shot=True))
    full = text(terminal_reports._forensic_blocks(result))
    assert "src/M19.java" in full and full.count("SHA-256") == 20 and "more files" not in full
