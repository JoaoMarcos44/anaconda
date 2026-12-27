"""The offline comparison must measure the same ordered inputs on both checkouts."""
from pathlib import Path


def test_probe_uses_the_original_cases_and_line_labels(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from benchmarks.medir_contexto_python import cases

    samples = list(cases())
    by_id = {case.id: case for case in samples}
    assert len(samples) == len(by_id) == 19
    for case in samples:
        assert case.target_file in case.files
        assert case.language == "python" and case.essential
        for path, number in case.essential:
            assert 1 <= number <= len(case.files[path].splitlines())

    # Keep the original over-inclusive label even when the parameter shadows the import.
    shadowed = by_id["export-3"]
    assert "def checkout(price)" in shadowed.files["shop/app.py"]
    assert shadowed.essential == {("shop/app.py", 1), ("shop/app.py", 2)}
    for idx in (0, 2, 4):
        assert by_id[f"export-{idx}"].essential == shadowed.essential | {
            ("shop/__init__.py", 1), ("shop/calc.py", 1),
        }
    assert len(by_id["helper-0"].essential) == 7
    assert len(by_id["helper-1"].essential) == 5
    assert all(len(by_id[f"indep-{idx}"].essential) == 5 for idx in range(6))
