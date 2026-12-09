"""Keep the scope benchmark's labels consistent with the function boundary it measures."""
import json
from pathlib import Path

import pytest

from anaconda_harness.slicing import contract_source


@pytest.fixture
def whole_file_case():
    cases = Path(__file__).resolve().parents[1] / "benchmarks" / "casos_escopos.jsonl"
    with cases.open(encoding="utf-8") as stream:
        return next(case for case in map(json.loads, stream) if case["id"] == "antigo_057_arquivo_inteiro")


def test_whole_file_case_counts_the_module_rate_in_both_views(whole_file_case):
    source = whole_file_case["source"]
    for include_module in (False, True):
        lines, _, names = contract_source(source, "calcular", 1000, include_module=include_module)
        assert names == ["taxa"]
        assert (lines.get(1) == "taxa = 5") == include_module
    assert whole_file_case["expected"] == ["taxa"]


def test_rate_supplied_as_a_parameter_is_not_a_module_read(whole_file_case):
    source = whole_file_case["source"].replace("calcular(valores)", "calcular(valores, taxa)")
    assert source != whole_file_case["source"]
    _, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == []
