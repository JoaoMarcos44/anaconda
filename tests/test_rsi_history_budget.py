"""Keep measured prompt budgets safe and comparable in verified RSI history."""
import json

import pytest

from anaconda_harness import cli, i18n, rsi
from tests.test_rsi import GENEROUS_BUDGET, SUITE_OK, ab, environment, journal as read_journal
from tests.test_rsi_compare import REFERENCE, base, compare, entry, journal, replace_data
from tests.test_rsi_history import collect


MAX_BUDGET = 2**31 - 1
PRIVATE = "synthetic-private-evaluator-budget"
MISSING = object()


def records(left=MISSING, right=MISSING):
    entries = journal()[:8]
    if left is not MISSING:
        entries = replace_data(entries, 1, orcamento_bytes=left)
    if right is not MISSING:
        entries = replace_data(entries, 5, orcamento_bytes=right)
    return entries


def write_records(profile, entries):
    for item in entries:
        rsi.record(profile, item["tipo"], item["dados"])


def status(profile, *options):
    return cli.main(["rsi", "status", "--ledger-dir", str(profile), *options])


@pytest.mark.parametrize("value, expected", [
    (1, 1), (MAX_BUDGET, MAX_BUDGET),
    pytest.param(MISSING, None, id="missing"),
    (None, None), (True, None), (1.0, None), (0, None),
    (2**31, None), (PRIVATE, None),
])
def test_baseline_journals_only_a_valid_measured_budget(environment, value, expected):
    repo, dev, profile = environment

    def evaluate(_evaluator, _worktree, _dev):
        data = ab(5, 0.8, 0.5, 1000)
        data["diagnostic"] = PRIVATE
        if value is not MISSING:
            data["orcamento_bytes"] = value
        return data

    def no_generation(_request):
        pytest.fail("the reserved provider budget must stop the cycle")

    report = rsi.execute_cycle(
        repo, dev, generate_patch=no_generation, evaluate=evaluate,
        approve_patch=lambda _diff, _sha: False, budget=GENEROUS_BUDGET,
        data_dir=profile, command_suite=SUITE_OK,
        reserve_tokens=GENEROUS_BUDGET.max_tokens + 1,
    )

    entries = read_journal(profile)
    [base] = [entry["dados"] for entry in entries if entry["tipo"] == "base"]
    assert report.stop == "max_tokens_previsto"
    if expected is None:
        assert "orcamento_bytes" not in base
    else:
        assert type(base["orcamento_bytes"]) is int
        assert base["orcamento_bytes"] == expected
    assert PRIVATE not in json.dumps(entries)


@pytest.mark.parametrize("budget", [1, MAX_BUDGET])
def test_valid_budget_belongs_to_each_selected_measurement(budget):
    entries = records(budget, budget)
    for sequence in (0, 1, 2):
        result = compare(entries, sequence, 6)
        assert result["from"]["budget_bytes"] == budget
        assert result["to"]["budget_bytes"] == budget
        assert type(result["from"]["budget_bytes"]) is int
        assert "delta" in result
    assert collect(entries, start=0)["budget_bytes"] == budget


@pytest.mark.parametrize("invalid", [
    None, True, False, 1.0, 0, -1, 2**31, PRIVATE, [PRIVATE], {"value": PRIVATE},
])
def test_invalid_history_budget_is_omitted_without_exposing_evaluator_text(invalid):
    entries = records(invalid, 4096)
    entries = replace_data(entries, 1, diagnostic=PRIVATE)

    summary = collect(entries, start=0)
    comparison = compare(entries, 2, 6)

    assert "budget_bytes" not in summary
    assert "budget_bytes" not in comparison["from"]
    assert comparison["to"]["budget_bytes"] == 4096
    assert "delta" in comparison
    reverse = compare(entries, 6, 2)
    assert reverse["from"]["budget_bytes"] == 4096
    assert "budget_bytes" not in reverse["to"] and "delta" in reverse
    assert PRIVATE not in json.dumps([summary, comparison])


def test_invalid_or_missing_budget_does_not_reuse_a_previous_baseline():
    entries = [entry(0, "inicio"), base(1, orcamento_bytes=4096),
               base(2, orcamento_bytes=PRIVATE), entry(3, "inicio"), base(4)]
    first = collect(entries, start=0)
    second = collect(entries, start=3)
    assert "budget_bytes" not in first and "budget_bytes" not in second
    assert PRIVATE not in json.dumps([first, second])


@pytest.mark.parametrize("error, expected", [
    ("PromptBudgetMismatch", "PromptBudgetMismatch"),
    ("PromptBudgetMismatch: " + PRIVATE, "Exception"),
])
def test_aborted_baseline_only_exposes_the_known_budget_error(error, expected):
    result = collect([entry(0, "inicio"), entry(1, "abortado", {"erro": error})])
    assert result["error"] == expected
    assert "budget_bytes" not in result and PRIVATE not in json.dumps(result)


@pytest.mark.parametrize("left, right", [
    (MISSING, MISSING), (MISSING, 4096), (4096, MISSING), (4096, 4096),
])
def test_legacy_and_matching_budgets_remain_comparable(left, right):
    result = compare(records(left, right), 0, 6)
    assert "delta" in result
    for side, budget in (("from", left), ("to", right)):
        if budget is MISSING:
            assert "budget_bytes" not in result[side]
        else:
            assert result[side]["budget_bytes"] == budget


def test_legacy_runs_still_require_the_reference_identity():
    entries = replace_data(records(MISSING, 4096), 5, referencias_sha256="f" * 64)
    assert compare(entries, 0, 6) == {"reason": "reference_mismatch"}


@pytest.mark.parametrize("reference", [REFERENCE, "f" * 64], ids=["same-hash", "different-hash"])
def test_different_valid_budgets_take_precedence_over_reference_mismatch(reference):
    entries = replace_data(records(4096, 8192), 5, referencias_sha256=reference)
    assert compare(entries, 0, 6) == {"reason": "budget_mismatch"}
    assert compare(entries, 6, 0) == {"reason": "budget_mismatch"}


@pytest.mark.parametrize("field, reason", [
    ("manifesto_sha256", "manifest_mismatch"),
    ("avaliador_sha256", "evaluator_mismatch"),
])
def test_manifest_and_evaluator_mismatches_take_precedence_over_budget(field, reason):
    entries = replace_data(records(4096, 8192), 5, **{field: "f" * 64})
    assert compare(entries, 0, 6) == {"reason": reason}


def test_status_json_exposes_budget_for_run_and_comparison_endpoints(tmp_path, capsys):
    budget = 917
    write_records(tmp_path, records(budget, budget))

    assert status(tmp_path, "--run", "0", "--format", "json") == 0
    out, err = capsys.readouterr()
    assert not err
    run = json.loads(out)["run"]
    assert type(run["budget_bytes"]) is int and run["budget_bytes"] == budget

    assert status(tmp_path, "--compare", "2", "6", "--format", "json") == 0
    out, err = capsys.readouterr()
    assert not err
    comparison = json.loads(out)["comparison"]
    assert comparison["from"]["budget_bytes"] == budget
    assert comparison["to"]["budget_bytes"] == budget


@pytest.mark.parametrize("language", ["pt", "en"])
def test_status_text_shows_budget_in_run_and_comparison(tmp_path, capsys, language):
    budget = 917
    labels = ("orçamento", "limite") if language == "pt" else ("budget", "limit")
    write_records(tmp_path, records(budget, budget))
    with i18n.using(language):
        assert status(tmp_path, "--run", "0") == 0
        out, err = capsys.readouterr()
        assert not err
        budget_lines = [line.lower() for line in out.splitlines() if str(budget) in line and "bytes" in line.lower()]
        assert any(any(label in line for label in labels) for line in budget_lines)

        assert status(tmp_path, "--compare", "2", "6") == 0
        out, err = capsys.readouterr()
        assert not err
        budget_lines = [line for line in out.splitlines() if str(budget) in line and "bytes" in line.lower()]
        assert len(budget_lines) == 2
        assert all(any(label in line.lower() for label in labels) for line in budget_lines)


@pytest.mark.parametrize("language", ["pt", "en"])
def test_status_never_renders_an_invalid_evaluator_budget(tmp_path, capsys, language):
    write_records(tmp_path, records(PRIVATE, 4096))
    with i18n.using(language):
        for options in (("--run", "0"), ("--compare", "2", "6")):
            assert status(tmp_path, *options, "--format", "json") == 0
            out, err = capsys.readouterr()
            assert not err and PRIVATE not in out
            data = json.loads(out)
            item = data["run"] if options[0] == "--run" else data["comparison"]["from"]
            assert "budget_bytes" not in item
            if options[0] == "--compare":
                assert data["comparison"]["to"]["budget_bytes"] == 4096
            assert status(tmp_path, *options) == 0
            out, err = capsys.readouterr()
            assert not err and PRIVATE not in out


@pytest.mark.parametrize("language", ["pt", "en"])
def test_status_reports_budget_mismatch_without_a_delta(tmp_path, capsys, language):
    write_records(tmp_path, records(4096, 8192))
    labels = ("orçamento", "limite") if language == "pt" else ("budget", "limit")
    with i18n.using(language):
        assert status(tmp_path, "--compare", "0", "6", "--format", "json") == 1
        out, err = capsys.readouterr()
        assert not err
        data = json.loads(out)
        assert data["status"] == "incomparable" and data["reason"] == "budget_mismatch"
        assert data["message"] and "comparison" not in data and "delta" not in data
        assert any(label in data["message"].lower() for label in labels)
        assert status(tmp_path, "--compare", "0", "6") == 1
        out, err = capsys.readouterr()
        assert not err and any(label in out.lower() for label in labels)
