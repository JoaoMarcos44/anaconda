"""Optional per-case prompt sizes remain bounded, comparable and private."""

from copy import deepcopy
import json
import re

import pytest

from anaconda_harness import cli, i18n, rsi, rsi_cases
from tests.test_rsi import environment, journal
from tests.test_rsi_baseline import arguments, baseline
from tests.test_rsi_baseline_details import EXPECTED_DETAILS, assert_private, detailed
from tests.test_rsi_cases import draft
from tests.test_rsi_local_case_details import EXPECTED, _assert_private, _command, improved_details, local_details


def _arm(data, case_id):
    return next(row["bracos"]["anaconda"] for row in data["casos"] if row["id"] == case_id)


@pytest.fixture(params=["local_details", "improved_details"], ids=["rejected", "validated"])
def trial(request):
    sample = request.getfixturevalue(request.param)
    sample.rejected = request.param == "local_details"
    return sample


def _assert_decision(trial, code, report):
    assert code == (1 if trial.rejected else 0)
    assert report["status"] == ("rejected" if trial.rejected else "validated")
    if trial.rejected:
        assert report["reason"] == "complete_case_lost"
    assert trial.evaluate.call_count == 2


@pytest.fixture
def checked(draft):
    root, _, _ = draft
    return rsi_cases.inspect_cases(root)


def _measurement():
    return {"orcamento_bytes": 100, "casos": [
        {"id": "private-one", "linguagem": "python", "bracos": {"anaconda": {
            "recall_essenciais": 2 / 3, "precisao_relevantes": 2 / 3, "completo": False,
            "bytes": 48, "bytes_prompt": 95}}},
        {"id": "private-two", "linguagem": "go", "bracos": {"anaconda": {
            "recall_essenciais": 1.0, "precisao_relevantes": 1.0, "completo": True, "bytes": 0}}},
    ]}


FIRST = {"line": 1, "essential_lines": 3, "missing_lines": 1, "recall": 2 / 3,
         "precision": 2 / 3, "bytes": 48, "failed": False}
SECOND = {"line": 2, "essential_lines": 1, "missing_lines": 0, "recall": 1.0,
          "precision": 1.0, "bytes": 0, "failed": False}


@pytest.mark.parametrize("size", [0, 100])
def test_valid_prompt_size_cannot_hide_missing_line_separators(checked, size):
    data = _measurement()
    _arm(data, "private-one").update(bytes=0, bytes_prompt=size)
    with pytest.raises(rsi.InconsistentMetrics):
        checked.details(data, 100, budget_bytes=100)


def test_correct_prompt_size_does_not_excuse_impossible_precision(checked):
    data = _measurement()
    # Two essential hits and a single unrelated line cannot yield a precision of 1/2.
    _arm(data, "private-one")["precisao_relevantes"] = 0.5
    with pytest.raises(rsi.InconsistentMetrics):
        checked.details(data, 100, budget_bytes=100)


def test_checked_details_expose_only_available_sizes_with_an_explicit_budget(checked):
    data = _measurement()
    original = deepcopy(data)
    assert checked.details(data, 100, budget_bytes=100) == [
        {**FIRST, "prompt_bytes": 95, "remaining_bytes": 5}, SECOND,
    ]
    assert checked.details(data, 100) == [FIRST, SECOND]
    assert data == original


@pytest.mark.parametrize("size,remaining", [(0, 100), (100, 0)])
def test_checked_details_preserve_inclusive_numeric_boundaries(checked, size, remaining):
    data = _measurement()
    # A zero-byte context is possible with an empty selection. The original
    # two essential hits at 2/3 precision would require at least two line breaks.
    _arm(data, "private-one").update(bytes=0, bytes_prompt=size, recall_essenciais=0, precisao_relevantes=0)
    details = checked.details(data, 100, budget_bytes=100)
    assert type(details[0]["prompt_bytes"]) is int and details[0]["prompt_bytes"] == size
    assert type(details[0]["remaining_bytes"]) is int and details[0]["remaining_bytes"] == remaining


@pytest.mark.parametrize("invalid", [None, True, -1, 101, 42.5, "private-size"])
def test_invalid_prompt_in_a_case_outside_the_display_limit_rejects_the_result(checked, invalid):
    data = _measurement()
    _arm(data, "private-two")["bytes_prompt"] = invalid
    with pytest.raises(rsi.InconsistentMetrics) as caught:
        checked.details(data, 1, budget_bytes=100)
    assert "private" not in str(caught.value)
    comparison = rsi_cases.CaseComparison(1, budget_bytes=100)
    comparison.add(checked, _measurement())
    with pytest.raises(rsi.InconsistentMetrics):
        comparison.add(checked, data)
    assert comparison.details is None


def test_comparison_detects_a_prompt_only_change_and_pairs_cases_by_identity(checked):
    before = _measurement()
    after = deepcopy(before)
    after["casos"].reverse()
    _arm(after, "private-one")["bytes_prompt"] = 99
    comparison = rsi_cases.CaseComparison(100, budget_bytes=100)
    comparison.add(checked, before)
    comparison.add(checked, after)
    assert comparison.details == [{
        "line": 1, "essential_lines": 3,
        "baseline": {key: value for key, value in {**FIRST, "prompt_bytes": 95, "remaining_bytes": 5}.items()
                     if key not in ("line", "essential_lines")},
        "candidate": {key: value for key, value in {**FIRST, "prompt_bytes": 99, "remaining_bytes": 1}.items()
                      if key not in ("line", "essential_lines")},
    }]


@pytest.mark.parametrize("known_side", ["baseline", "candidate"])
def test_one_sided_size_is_not_itself_a_change(checked, known_side):
    before = _measurement()
    after = deepcopy(before)
    unknown = after if known_side == "baseline" else before
    del _arm(unknown, "private-one")["bytes_prompt"]
    comparison = rsi_cases.CaseComparison(100, budget_bytes=100)
    comparison.add(checked, before)
    comparison.add(checked, after)
    assert comparison.details == []


@pytest.mark.parametrize("known_side", ["baseline", "candidate"])
def test_other_changes_include_sizes_only_on_the_known_side(checked, known_side):
    before = _measurement()
    after = deepcopy(before)
    _arm(after, "private-one")["precisao_relevantes"] = 0.75
    unknown = after if known_side == "baseline" else before
    del _arm(unknown, "private-one")["bytes_prompt"]
    comparison = rsi_cases.CaseComparison(100, budget_bytes=100)
    comparison.add(checked, before)
    comparison.add(checked, after)
    assert len(comparison.details) == 1 and comparison.details[0]["line"] == 1
    change = comparison.details[0]
    unknown_side = "candidate" if known_side == "baseline" else "baseline"
    assert change[known_side]["prompt_bytes"] == 95
    assert change[known_side]["remaining_bytes"] == 5
    assert "prompt_bytes" not in change[unknown_side] and "remaining_bytes" not in change[unknown_side]


def test_comparison_without_an_explicit_budget_ignores_prompt_sizes(checked):
    before = _measurement()
    after = deepcopy(before)
    _arm(after, "private-one")["bytes_prompt"] = 99
    comparison = rsi_cases.CaseComparison(100)
    comparison.add(checked, before)
    comparison.add(checked, after)
    assert comparison.details == []


@pytest.mark.parametrize("language,action,flag,budget_flag", [
    ("en", "baseline", "--show-cases", "--budget-bytes"),
    ("pt", "base", "--mostrar-casos", "--orcamento-bytes"),
])
def test_baseline_json_adds_sizes_only_for_available_cases(detailed, capsys, language, action, flag, budget_flag):
    detailed.evaluation["orcamento_bytes"] = 100
    _arm(detailed.evaluation, "private-case-six")["bytes_prompt"] = 95
    with i18n.using(language):
        code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, action, flag, "100", budget_flag, "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 0 and report["budget_bytes"] == 100
    expected = deepcopy(EXPECTED_DETAILS)
    next(row for row in expected if row["line"] == 9).update(prompt_bytes=95, remaining_bytes=5)
    assert report["case_details"] == expected
    assert_private(out + err)
    assert str(detailed.dataset) not in out + err


def test_baseline_without_explicit_budget_keeps_case_details_exact(detailed, capsys):
    detailed.evaluation["orcamento_bytes"] = 100
    _arm(detailed.evaluation, "private-case-six")["bytes_prompt"] = 95
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "base", "--mostrar-casos", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 0 and "budget_bytes" not in report
    assert report["case_details"] == EXPECTED_DETAILS
    assert_private(out + err)


@pytest.mark.parametrize("language,action,flag,budget_flag,remaining", [
    ("en", "baseline", "--show-cases", "--budget-bytes", "remaining"),
    ("pt", "base", "--mostrar-casos", "--orcamento-bytes", "restante"),
])
def test_baseline_text_names_prompt_bytes_and_remaining(detailed, capsys, language, action, flag, budget_flag, remaining):
    detailed.evaluation["orcamento_bytes"] = 100
    _arm(detailed.evaluation, "private-case-six")["bytes_prompt"] = 95
    args = [action, "--repo", str(detailed.repo), "--dev-set", str(detailed.dataset),
            "--format", "text", flag, "100", budget_flag, "100"]
    with i18n.using(language):
        code = rsi.main_cli(args)
    out, err = capsys.readouterr()
    assert code == 0
    assert all(term in out.lower() for term in ("prompt", "bytes", remaining))
    assert re.search(r"(?<!\d)95(?!\d)", out) and re.search(r"(?<!\d)5(?!\d)", out)
    assert_private(out + err)


@pytest.mark.parametrize("language,action,flag,budget_flag", [
    ("en", "evaluate-diff", "--show-cases", "--budget-bytes"),
    ("pt", "avaliar-diff", "--mostrar-casos", "--orcamento-bytes"),
])
def test_diff_json_includes_prompt_only_change_and_one_sided_sizes(trial, capsys,
                                                                  language, action, flag, budget_flag):
    trial.baseline["orcamento_bytes"] = trial.candidate["orcamento_bytes"] = 100
    _arm(trial.baseline, "private-case-seven")["bytes_prompt"] = 97
    _arm(trial.candidate, "private-case-seven")["bytes_prompt"] = 98
    _arm(trial.baseline, "private-case-one")["bytes_prompt"] = 20
    with i18n.using(language):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                                 action, flag, "100", budget_flag, "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    _assert_decision(trial, code, report)
    assert report["budget_bytes"] == 100
    changes = {row["line"]: row for row in report["case_details"]}
    assert list(changes) == ([8, 9, 5, 2, 3, 6, 10, 12] if trial.rejected else [2, 3, 6, 10, 12])
    prompt_only = changes[10]
    assert prompt_only["baseline"]["bytes"] == prompt_only["candidate"]["bytes"] == 96
    assert (prompt_only["baseline"]["prompt_bytes"], prompt_only["baseline"]["remaining_bytes"]) == (97, 3)
    assert (prompt_only["candidate"]["prompt_bytes"], prompt_only["candidate"]["remaining_bytes"]) == (98, 2)
    assert (changes[2]["baseline"]["prompt_bytes"], changes[2]["baseline"]["remaining_bytes"]) == (20, 80)
    assert "prompt_bytes" not in changes[2]["candidate"] and "remaining_bytes" not in changes[2]["candidate"]
    _assert_private(trial, out + err)
    recorded = json.dumps(journal(trial.profile))
    assert "prompt_bytes" not in recorded and "remaining_bytes" not in recorded


@pytest.mark.parametrize("known_side", ["baseline", "candidate"])
def test_diff_cli_does_not_report_a_change_when_only_availability_differs(trial, capsys, known_side):
    trial.baseline["orcamento_bytes"] = trial.candidate["orcamento_bytes"] = 100
    _arm(getattr(trial, known_side), "private-case-seven")["bytes_prompt"] = 97
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "avaliar-diff", "--mostrar-casos", "100", "--orcamento-bytes", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    _assert_decision(trial, code, report)
    assert all(row["line"] != 10 for row in report["case_details"])
    _assert_private(trial, out + err)


def test_diff_without_explicit_budget_keeps_details_and_change_selection_exact(trial, capsys):
    trial.baseline["orcamento_bytes"] = trial.candidate["orcamento_bytes"] = 100
    _arm(trial.baseline, "private-case-seven")["bytes_prompt"] = 97
    _arm(trial.candidate, "private-case-seven")["bytes_prompt"] = 98
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "avaliar-diff", "--mostrar-casos", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    _assert_decision(trial, code, report)
    assert "budget_bytes" not in report
    changed = (8, 9, 5, 2, 3, 6, 12) if trial.rejected else (2, 3, 6, 12)
    assert report["case_details"] == [EXPECTED[line] for line in changed]
    _assert_private(trial, out + err)


@pytest.mark.parametrize("language,action,flag,budget_flag,remaining", [
    ("en", "evaluate-diff", "--show-cases", "--budget-bytes", "remaining"),
    ("pt", "avaliar-diff", "--mostrar-casos", "--orcamento-bytes", "restante"),
])
def test_diff_text_names_prompt_bytes_and_remaining(trial, capsys, language, action, flag, budget_flag, remaining):
    trial.baseline["orcamento_bytes"] = trial.candidate["orcamento_bytes"] = 100
    _arm(trial.baseline, "private-case-seven")["bytes_prompt"] = 97
    _arm(trial.candidate, "private-case-seven")["bytes_prompt"] = 98
    with i18n.using(language):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                                 action, flag, "100", budget_flag, "100", output="text"))
    out, err = capsys.readouterr()
    assert code == (1 if trial.rejected else 0)
    assert trial.evaluate.call_count == 2
    assert all(term in out.lower() for term in ("prompt", "bytes", remaining))
    assert re.search(r"(?<!\d)97(?!\d)", out) and re.search(r"(?<!\d)98(?!\d)", out)
    _assert_private(trial, out + err)
