"""Repeat the dynamic Python selection benchmarks with independent options."""
import json
from pathlib import Path
import runpy
import sys
import warnings

import pytest


BENCHMARKS = Path(__file__).resolve().parents[1] / "benchmarks"


@pytest.fixture
def measure(tmp_path, monkeypatch):
    def load(name):
        main = runpy.run_path(str(BENCHMARKS / f"{name}.py"))["main"]
        output = tmp_path / "out.json"

        def run(*options):
            monkeypatch.setattr(sys, "argv", [name, str(output), "--seed", "12096", "--n", "10", *options])
            main()
            return json.loads(output.read_text("utf-8"))

        return run

    previous = sys.gettrace()
    with warnings.catch_warnings():
        try:
            yield load
        finally:
            sys.settrace(previous)


@pytest.mark.parametrize("probability", ["0.85", "1"])
def test_extended_class_statements_stop_nesting_and_still_run(measure, probability):
    run = measure("fuzz_classe")
    try:
        sample = run("--ext", probability)
    except RecursionError:
        pytest.fail("extended statements recursively created more blocks at the depth limit")
    assert sample["summary"]["executed"] == 10
    assert not sample["errors"] and not sample["fn"]
    assert run("--ext", probability) == sample


def test_a_new_slice_measurement_does_not_inherit_extra_constructs(measure):
    run = measure("fuzz_fatias")
    first = run()
    extended = run("--extras", "curto,del,with")
    assert extended["summary"]["extras"] == ["curto", "del", "with"]
    assert run() == first


@pytest.mark.parametrize("name", ["fuzz_classe", "fuzz_fatias"])
def test_benchmarks_restore_tracing_and_warning_settings(measure, name):
    run = measure(name)
    filters = list(warnings.filters)

    def trace(*args):
        return None

    sys.settrace(trace)
    run()
    assert sys.gettrace() is trace
    assert warnings.filters == filters


@pytest.mark.parametrize("name,options", [
    ("fuzz_classe", ("--ext", "nan")), ("fuzz_classe", ("--ext", "1.01")),
    ("fuzz_classe", ("--ext", "-0.1")), ("fuzz_fatias", ("--extras", "wih")),
    ("fuzz_fatias", ("--sem", "whle")), ("fuzz_fatias", ("--sem", "assign,pass,aug,pair,raise")),
])
def test_unusable_grammar_options_are_reported_before_measurement(measure, name, options):
    with pytest.raises(SystemExit) as exit_code:
        measure(name)(*options)
    assert exit_code.value.code == 2
