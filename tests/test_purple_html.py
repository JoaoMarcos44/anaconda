"""A self-contained view of the same measurements as the Purple Team JSON."""
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from anaconda_harness import experiment, experiment_purple
from anaconda_harness.conversation import Prompt


class _Document(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.tags = []
        self.parts = []
        self.feed(source)
        self.close()
        self.text = " ".join(" ".join(self.parts).split())
        assert self.tags.count("h1") == 1
        assert "default-src 'none'" in source
        assert not set(self.tags) & {"script", "link", "img", "iframe", "form"}

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        assert not {"src", "href"} & dict(attrs).keys()

    def handle_data(self, data):
        if self.tags and self.tags[-1] != "style":
            self.parts.append(data)


def _page(capsys, *args, code=0):
    with patch.object(Prompt, "submit", side_effect=AssertionError("model")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(["purple-team", "--format", "html", *args]) == code
    out, err = capsys.readouterr()
    assert not err and out.isascii()
    return _Document(out)


def test_catalog_html_needs_no_git_and_preserves_literal_text(capsys):
    value = experiment_purple.catalog("locals")
    value["scenarios"]["saved-local"]["red"] = 'Choose <marker> & "café"'
    with patch("subprocess.Popen", side_effect=AssertionError("process")), \
         patch.object(experiment_purple, "catalog", return_value=value):
        page = _page(capsys, "--suite", "locals", "--list")
    assert "marker" not in page.tags
    assert value["cleanup"] in page.text
    for name, case in value["scenarios"].items():
        assert all(s in page.text for s in (name, case["red"], case["blue"]))


def test_html_retains_the_actual_failure_and_source_lines_without_rerunning(capsys):
    scenario = "two-callers"
    args = ["--scenario", scenario, "--budget-bytes", "2080", "--budget-bytes", "2208", "--strict"]
    with patch.object(experiment_purple, "fixture_repository", wraps=experiment_purple.fixture_repository) as fixture:
        page = _page(capsys, *args, code=3)
    assert fixture.call_count == 2
    assert "Failed" in page.text and "0 model calls" in page.text
    assert "Missing" in page.text and "shop/cart.py:1,3" in page.text
    assert "shop/app.py:1-2" in page.text and "shop/cart.py:1-3,5" in page.text
    assert "anaconda-experiment purple-team --scenario two-callers --budget-bytes 2080 --budget-bytes 2208" in page.text
    assert "Recovered incomplete evidence" in page.text


def test_html_shows_pair_overrun_even_if_the_aggregate_fell(capsys):
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    page = _page(capsys, "--suite", "labels", "--baseline", str(path),
                 "--max-pair-byte-growth", "155", "--strict", code=3)
    assert "Failed" in page.text and "Over limit" in page.text
    assert "requested-label" in page.text and "+156" in page.text and "-456" in page.text
    assert "Recovered" in page.text and "155 bytes" in page.text


def test_rendering_preserves_json_and_distinguishes_estimates(capsys):
    from anaconda_harness import experiment_tokens
    from anaconda_harness.integrity import digest

    with patch.object(experiment_tokens, "token_counter", return_value=(lambda s: len(s.encode()) // 4, "bytes/4")):
        report = experiment_purple.run("alias-switch", budgets=[2400], count_tokens=True, breakdown=True)
    with patch.object(experiment_purple, "run", return_value=report), \
         patch("subprocess.Popen", side_effect=AssertionError("process")):
        page = _page(capsys, "--scenario", "alias-switch", "--budget-bytes", "2400",
                     "--count-tokens", "--breakdown", "--strict")
    assert "Passed" in page.text and "Estimated tokens" in page.text and "bytes/4" in page.text
    assert report["inputs_sha256"] in page.text and report["report_sha256"] in page.text
    assert report["report_sha256"] == digest({k: v for k, v in report.items() if k != "report_sha256"})


def test_html_leaves_precision_undefined_when_there_are_no_selected_callers(capsys):
    page = _page(capsys, "--scenario", "local-rebinding", "--budget-bytes", "1960", "--strict", code=3)
    assert "Precision n/a · Recall 0.0%" in page.text
    assert "Precision 100.0% · Recall 100.0%" in page.text
    assert "1 pair · 1 budget" in page.text
