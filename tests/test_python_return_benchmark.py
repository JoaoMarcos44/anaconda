"""Keep the returned-dependency benchmark separate and its labels reproducible."""
from collections import Counter
import json
from pathlib import Path

import pytest

from anaconda_harness.rsi_cases import check_cases


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from benchmarks import medir_contexto_python

    return medir_contexto_python


def test_return_cases_have_separate_balanced_and_valid_oracles(probe):
    cases = list(probe.return_cases())
    again = list(probe.return_cases())
    assert cases == again
    assert [list(case.files) for case in cases] == [list(case.files) for case in again]

    ids = {case.id for case in cases}
    assert len(cases) == len(ids) == 12
    old_ids = {case.id for case in probe.cases()}
    method_ids = {case.id for case in probe.method_cases()}
    assert old_ids.isdisjoint(method_ids)
    assert ids.isdisjoint(old_ids | method_ids)

    counts = Counter()
    for case in cases:
        assert case.id.startswith(("chain-", "guard-"))
        positive, control = "-yes-" in case.id, "-no-" in case.id
        assert positive != control
        group = case.id.split("-", 1)[0]
        counts[group, "yes" if positive else "no"] += 1

        assert case.language == "python"
        assert case.target_file in case.files and case.target_symbol and case.query
        assert case.essential
        required_paths = {path for path, _ in case.essential}
        assert case.target_file in required_paths
        for path, number in case.essential | case.relevant:
            assert path in case.files
            assert type(number) is int and 1 <= number <= len(case.files[path].splitlines())

        if group == "chain":
            if positive:
                assert len(required_paths) == 3
            else:
                assert len(required_paths) <= 2
        else:
            assert set(case.files) == required_paths == {case.target_file}

    assert counts == {(group, label): 3 for group in ("chain", "guard") for label in ("yes", "no")}


def test_guard_oracles_mark_the_local_dependency_only_for_positives(probe):
    for case in probe.return_cases():
        if not case.id.startswith("guard-"):
            continue
        lines = case.files[case.target_file].splitlines()
        essential = [lines[number - 1].strip() for path, number in case.essential if path == case.target_file]
        if "-yes-" in case.id:
            assert any(line.startswith("if ") for line in essential)
            assert any("return scale(" in line for line in essential)
            assert any(line.startswith("def scale(") for line in essential)
            assert any(line.startswith("RATE") for line in essential)
        else:
            assert not any(line.startswith("def scale(") or "RATE" in line for line in essential)


@pytest.mark.parametrize(
    ("options", "factory"),
    [([], "cases"), (["--methods"], "method_cases"), (["--returns"], "return_cases")],
)
def test_cli_measures_only_the_selected_cohort(probe, monkeypatch, capsys, options, factory):
    measured = []

    def fake_measure_case(case, budget, count_tokens):
        measured.append(case.id)
        scores = probe.ab.calculate_metrics(probe.ab.Selection(), case, count_tokens)
        return {"id": case.id, "linguagem": case.language, "defeito": case.defect,
                "bracos": {arm: dict(scores) for arm in probe.ab.ARMS}}

    monkeypatch.setattr(probe.ab, "measure_case", fake_measure_case)
    assert probe.main(options) in (None, 0)

    expected = [case.id for case in getattr(probe, factory)()]
    assert measured == expected
    assert [case["id"] for case in json.loads(capsys.readouterr().out)["casos"]] == expected


def test_return_export_round_trips_the_oracles_without_measurement(probe, tmp_path, monkeypatch):
    def unexpected_measurement(*args, **kwargs):
        pytest.fail("export started a benchmark measurement")

    monkeypatch.setattr(probe, "measure", unexpected_measurement)
    monkeypatch.setattr(probe.ab, "measure_case", unexpected_measurement)
    destination = tmp_path / "retornos"
    assert probe.main(["--returns", "--export", str(destination)]) in (None, 0)

    expected = list(probe.return_cases())
    loaded = probe.ab.load_cases(destination)
    assert loaded == expected
    assert [list(case.files) for case in loaded] == [list(case.files) for case in expected]
    assert check_cases(destination) == {
        "cases": len(expected),
        "files": sum(len(case.files) for case in expected),
        "languages": len({case.language for case in expected}),
        "essential_lines": sum(len(case.essential) for case in expected),
        "relevant_lines": sum(len(case.essential | case.relevant) for case in expected),
    }


@pytest.mark.parametrize("with_export", [False, True])
def test_return_and_method_modes_are_incompatible(probe, tmp_path, monkeypatch, with_export):
    def unexpected_operation(*args, **kwargs):
        pytest.fail("incompatible modes started an operation")

    monkeypatch.setattr(probe, "measure", unexpected_operation)
    monkeypatch.setattr(probe, "_export", unexpected_operation)
    destination = tmp_path / "retornos"
    options = ["--returns", "--methods"]
    if with_export:
        options += ["--export", str(destination)]
    try:
        status = probe.main(options)
    except SystemExit as error:
        assert error.code not in (None, 0)
    except ValueError:
        pass
    else:
        assert isinstance(status, int) and status != 0
    assert not destination.exists()
