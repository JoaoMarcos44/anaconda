"""The Python benchmark honors an explicit byte budget for every cohort."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


MAX_BUDGET = 2**31 - 1
COHORTS = [
    pytest.param([], {}, "cases", id="original"),
    pytest.param(["--methods"], {"methods": True}, "method_cases", id="methods"),
    pytest.param(["--returns"], {"returns": True}, "return_cases", id="returns"),
    pytest.param(["--awaited"], {"awaited": True}, "awaited_cases", id="awaited"),
]


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from benchmarks import medir_contexto_python

    return medir_contexto_python


@pytest.mark.parametrize("cli_options, api_options, factory", COHORTS)
@pytest.mark.parametrize("budget_options, expected", [
    ({}, 32_000),
    ({"budget_bytes": 1}, 1),
    ({"budget_bytes": 4096}, 4096),
    ({"budget_bytes": MAX_BUDGET}, MAX_BUDGET),
])
def test_measure_passes_and_reports_budget_for_every_case(
    probe, monkeypatch, cli_options, api_options, factory, budget_options, expected,
):
    measured = []

    def fake_measure_case(case, budget, count_tokens):
        measured.append((case.id, budget))
        scores = probe.ab.calculate_metrics(probe.ab.Selection(), case, count_tokens)
        return {"id": case.id, "linguagem": case.language, "defeito": case.defect,
                "bracos": {arm: dict(scores) for arm in probe.ab.ARMS}}

    monkeypatch.setattr(probe.ab, "measure_case", fake_measure_case)
    result = probe.measure(**api_options, **budget_options)

    ids = [case.id for case in getattr(probe, factory)()]
    assert measured == [(case_id, expected) for case_id in ids]
    assert [case["id"] for case in result["casos"]] == ids
    assert type(result["orcamento_bytes"]) is int
    assert result["orcamento_bytes"] == expected


@pytest.mark.parametrize("cli_options, api_options, factory", COHORTS)
@pytest.mark.parametrize("budget", [None, True, False, 1.0, "1", 0, -1, 2**31])
def test_measure_rejects_invalid_budgets_before_measuring(
    probe, monkeypatch, cli_options, api_options, factory, budget,
):
    blocked = Mock(side_effect=AssertionError("invalid budget started a measurement"))
    monkeypatch.setattr(probe.ab, "measure_case", blocked)

    with pytest.raises((TypeError, ValueError)):
        probe.measure(**api_options, budget_bytes=budget)
    blocked.assert_not_called()


@pytest.mark.parametrize("cli_options, api_options, factory", COHORTS)
@pytest.mark.parametrize("option, text, expected", [
    (None, None, 32_000),
    ("--budget-bytes", "1", 1),
    ("--orcamento-bytes", "1", 1),
    ("--budget-bytes", "4096", 4096),
    ("--orcamento-bytes", "4096", 4096),
    ("--budget-bytes", str(MAX_BUDGET), MAX_BUDGET),
    ("--orcamento-bytes", str(MAX_BUDGET), MAX_BUDGET),
    ("--budget-bytes", "0" * 9 + "1", 1),
    ("--orcamento-bytes", "0" * 9 + "1", 1),
])
def test_cli_passes_valid_budget_to_selected_cohort(
    probe, monkeypatch, capsys, cli_options, api_options, factory, option, text, expected,
):
    calls = []

    def fake_measure(*, methods=False, returns=False, awaited=False, budget_bytes=32_000):
        calls.append((methods, returns, awaited, budget_bytes))
        return {"orcamento_bytes": budget_bytes}

    monkeypatch.setattr(probe, "measure", fake_measure)
    args = cli_options + ([] if option is None else [option, text])
    assert probe.main(args) in (None, 0)
    assert json.loads(capsys.readouterr().out)["orcamento_bytes"] == expected
    assert calls == [(api_options.get("methods", False), api_options.get("returns", False),
                      api_options.get("awaited", False), expected)]


@pytest.mark.parametrize("option", ["--budget-bytes", "--orcamento-bytes"])
@pytest.mark.parametrize("value", [
    None, "", "0", "-1", "+1", "1.0", "1e3", "1_0", " 1", "1 ",
    "\u0661", "\uff11", str(2**31), "0" * 10 + "1", "9" * 100,
])
def test_cli_rejects_non_ascii_non_decimal_or_out_of_range_budget(probe, monkeypatch, option, value):
    blocked = Mock(side_effect=AssertionError("invalid budget started an operation"))
    monkeypatch.setattr(probe, "measure", blocked)
    monkeypatch.setattr(probe, "_export", blocked)
    args = [option] if value is None else [option, value]

    with pytest.raises(SystemExit) as error:
        probe.main(args)
    assert error.value.code == 2
    blocked.assert_not_called()


@pytest.mark.parametrize("cli_options, api_options, factory", COHORTS)
@pytest.mark.parametrize("option", ["--budget-bytes", "--orcamento-bytes"])
@pytest.mark.parametrize("value", ["32000", "4096"])
@pytest.mark.parametrize("destination_exists", [False, True])
def test_export_rejects_explicit_budget_without_touching_destination(
    probe, monkeypatch, tmp_path, cli_options, api_options, factory, option, value, destination_exists,
):
    blocked = Mock(side_effect=AssertionError("incompatible options started an operation"))
    monkeypatch.setattr(probe, "measure", blocked)
    monkeypatch.setattr(probe, "_export", blocked)
    destination = tmp_path / "dataset"
    if destination_exists:
        destination.mkdir()
        marker = destination / "existing.txt"
        marker.write_text("unchanged", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        probe.main(cli_options + ["--export", str(destination), option, value])
    assert error.value.code == 2
    blocked.assert_not_called()
    if destination_exists:
        assert list(destination.iterdir()) == [marker]
        assert marker.read_text(encoding="utf-8") == "unchanged"
    else:
        assert not destination.exists()


@pytest.mark.parametrize("cli_options, api_options, factory", COHORTS)
def test_export_remains_available_without_explicit_budget(
    probe, monkeypatch, tmp_path, capsys, cli_options, api_options, factory,
):
    exported = []

    def fake_export(folder, samples):
        exported.append((folder, [case.id for case in samples]))
        return {"status": "created"}

    monkeypatch.setattr(probe, "_export", fake_export)
    monkeypatch.setattr(probe, "measure", Mock(side_effect=AssertionError("export started measurement")))
    destination = tmp_path / "dataset"
    assert probe.main(cli_options + ["--export", str(destination)]) in (None, 0)
    assert json.loads(capsys.readouterr().out) == {"status": "created"}
    assert exported == [(destination, [case.id for case in getattr(probe, factory)()])]
