"""Preserve safe candidate diff identities in RSI comparisons."""
import json

import pytest

from anaconda_harness import cli, i18n, rsi
from tests.test_rsi_compare import (
    BASE, CANDIDATE, COMMIT_A, COMMIT_B, PATCH_B, base, compare, cycle, entry,
)


DIFF_A = "8" * 64
DIFF_B = "9" * 64
PRIVATE = "private-diff-content"
MISSING = object()


def records(right_digest=DIFF_B):
    return [
        entry(0, "inicio", {"fonte": "local_diff", "diff_sha256": DIFF_A}),
        base(1),
        cycle(2, diff_sha256=DIFF_A, diff=PRIVATE),
        entry(3, "fim"),
        entry(4, "inicio", {"fonte": "local_diff", "diff_sha256": right_digest}),
        base(5, commit=COMMIT_B),
        cycle(6, patch_id=PATCH_B, state="REJEITADO", diff_sha256=right_digest, diff=PRIVATE),
        entry(7, "fim"),
    ]


@pytest.mark.parametrize("right_digest", [DIFF_A, DIFF_B], ids=["same-diff", "different-diffs"])
def test_candidate_provenance_belongs_to_each_run_across_commits(right_digest):
    result = compare(records(right_digest), 2, 6)

    assert result["from"]["commit"] == COMMIT_A
    assert result["to"]["commit"] == COMMIT_B
    assert result["from"]["diff_sha256"] == DIFF_A
    assert result["to"]["diff_sha256"] == right_digest
    assert result["from"]["source"] == result["to"]["source"] == "local_diff"
    assert result["from"]["metrics"] == result["to"]["metrics"] == CANDIDATE
    assert PRIVATE not in json.dumps(result)


@pytest.mark.parametrize("baseline_seq", [0, 1])
def test_baseline_does_not_inherit_the_runs_candidate_provenance(baseline_seq):
    result = compare(records(), baseline_seq, 2)

    assert result["from"]["metrics"] == BASE
    assert "diff_sha256" not in result["from"] and "source" not in result["from"]
    assert result["to"]["diff_sha256"] == DIFF_A
    assert result["to"]["source"] == "local_diff"


@pytest.mark.parametrize("invalid", [
    pytest.param(MISSING, id="absent"), None, "", "g" * 64, "a" * 63, "A" * 64, True, [PRIVATE],
])
def test_missing_or_invalid_cycle_hash_is_omitted_without_affecting_the_other_run(invalid):
    journal = records()
    if invalid is MISSING:
        del journal[2]["dados"]["diff_sha256"]
    else:
        journal[2]["dados"]["diff_sha256"] = invalid

    result = compare(journal, 2, 6)

    assert "diff_sha256" not in result["from"] and "source" not in result["from"]
    assert result["to"]["diff_sha256"] == DIFF_B and result["to"]["source"] == "local_diff"
    assert PRIVATE not in json.dumps(result)


@pytest.mark.parametrize("start", [
    {},
    {"diff_sha256": DIFF_A},
    {"fonte": "local_diff"},
    {"fonte": "local_diff", "diff_sha256": None},
    {"fonte": "local_diff", "diff_sha256": "a" * 63},
    {"fonte": "local_diff", "diff_sha256": "A" * 64},
    {"fonte": "local_diff", "diff_sha256": DIFF_B},
    {"fonte": "provider", "diff_sha256": DIFF_A},
    {"fonte": PRIVATE, "diff_sha256": DIFF_A},
])
def test_local_source_requires_a_matching_valid_start_digest(start):
    journal = records()
    journal[0]["dados"] = start

    result = compare(journal, 2, 6)

    assert result["from"]["diff_sha256"] == DIFF_A
    assert "source" not in result["from"]
    assert result["to"]["diff_sha256"] == DIFF_B and result["to"]["source"] == "local_diff"
    assert PRIVATE not in json.dumps(result)


def test_verified_comparison_json_contains_the_actual_candidate_hashes(tmp_path, capsys):
    for item in records():
        rsi.record(tmp_path, item["tipo"], item["dados"])

    assert cli.main(["rsi", "status", "--ledger-dir", str(tmp_path), "--compare", "2", "6",
                     "--format", "json"]) == 0
    out, err = capsys.readouterr()
    comparison = json.loads(out)["comparison"]
    assert not err and PRIVATE not in out
    assert comparison["from"]["diff_sha256"] == DIFF_A
    assert comparison["to"]["diff_sha256"] == DIFF_B
    assert comparison["from"]["source"] == comparison["to"]["source"] == "local_diff"


@pytest.mark.parametrize("language", ["pt", "en"])
def test_comparison_text_shows_both_hashes_in_each_language(tmp_path, capsys, language):
    for item in records():
        rsi.record(tmp_path, item["tipo"], item["dados"])

    with i18n.using(language):
        assert cli.main(["rsi", "status", "--ledger-dir", str(tmp_path), "--compare", "2", "6"]) == 0
    out, err = capsys.readouterr()
    assert not err and PRIVATE not in out
    assert DIFF_A in out and DIFF_B in out
