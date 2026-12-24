"""Human views of recorded offline results."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli, terminal, terminal_reports


@pytest.fixture
def benchmark():
    bins = [
        {"lower": index / 10, "upper": (index + 1) / 10, "upper_inclusive": index == 9,
         "count": 0, "mean_confidence": None, "observed_fraction": None}
        for index in range(10)
    ]
    bins[1].update(count=1, mean_confidence=0.1, observed_fraction=0.0)
    bins[9].update(count=1, mean_confidence=1.0, observed_fraction=1.0)
    return {
        "mode": "offline_import", "identity_status": "not_observed",
        "metadata": {"dataset": "cálculo e inventário", "note": "seguro\x1b[2J"},
        "groups": {
            "equipe\x1b[2J": {
                "tp": 1, "fp": 0, "fn": 1, "precision": 1.0, "recall": 0.5,
                "paired_controls": {"synthetic_check": "comparação preservada"},
                "calibration": {
                    "count": 2, "brier_score": 0.125, "ece": 0.25, "bins": bins,
                    "thresholds": [
                        {"threshold": 0, "tp": 1, "fp": 1, "fn": 0, "tn": 0,
                         "precision": 0.5, "recall": 1.0, "f1": 2 / 3},
                        {"threshold": 0.12345678901234566, "tp": 1, "fp": 0, "fn": 0, "tn": 1,
                         "precision": 1.0, "recall": 1.0, "f1": 1.0},
                        {"threshold": 1, "tp": 0, "fp": 0, "fn": 1, "tn": 1,
                         "precision": None, "recall": 0.0, "f1": 0.0},
                    ],
                },
            },
            "outra equipe": {"tp": 0, "fp": 0, "fn": 2, "precision": None, "recall": 0.0},
        },
    }


@pytest.mark.parametrize("cases", [False, True])
def test_benchmark_without_thresholds_keeps_the_existing_renderer(monkeypatch, cases):
    result = ({"corpus": "sintético", "cases": {"cálculo": {"source": "1+1"}}} if cases
              else {"mode": "offline_import", "groups": {"A": {"calibration": {"ece": 0.2}}}})
    calls = []
    monkeypatch.setattr(terminal_reports, "_fields", calls.append)
    terminal_reports._show_benchmark(result)
    assert calls == [result] and calls[0] is result


@pytest.mark.parametrize("rich", [False, True])
def test_threshold_benchmark_compacts_bins_and_preserves_information(benchmark, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")(width=100)
    original = deepcopy(benchmark)
    terminal_reports._show_benchmark(benchmark)
    output = capsys.readouterr().out
    assert benchmark == original
    for value in ("cálculo e inventário", "comparação preservada", "outra equipe", "0.125", "0.25",
                  "0.12345678901234566", "indisponível", "VP", "FP", "FN", "VN", "--benchmark"):
        assert value in output
    assert "recall 0.0" in output and "F1 0.0" in output
    assert "0.1, 0.2" in output and "0.9, 1.0" in output
    assert "0.2, 0.3" not in output
    assert "\\u001b" in output and "\x1b" not in output
    if not rich:
        assert len(output.splitlines()) < 45


def test_console_scores_are_readable_without_rounding_a_near_hit_to_certainty(benchmark, capsys):
    calibration = next(iter(benchmark["groups"].values()))["calibration"]
    calibration.update(brier_score=0.039999999999999994, ece=0.19999999999999998)
    calibration["thresholds"][1]["precision"] = 0.99999999
    terminal_reports._show_benchmark(benchmark)
    output = capsys.readouterr().out
    assert "0.04" in output and "0.2" in output and "0.666667" in output
    assert "0.039999999" not in output and "0.199999999" not in output
    assert "precisão 0.99999999" in output


@pytest.fixture
def minimum():
    return {
        "failure_id": "falha\x1b[2J", "original": ["a", "b", "c"], "reduced": ["a", "b"],
        "oracle": "recorded_outcomes", "oracle_queries": 2, "observations": 4,
        "one_minimal": False, "minimality": "unconfirmed", "minimum_observed_count": 2,
        "unresolved_neighbors": 9,
        "unresolved_neighbor_details": [{"remove": "a", "status": "absent"},
                                        {"remove": "b", "status": "unresolved"}],
        "unresolved_neighbor_details_omitted": 7,
    }


@pytest.mark.parametrize("rich", [False, True])
def test_minimum_explains_recorded_result_and_followups(minimum, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")(width=100)
    original = deepcopy(minimum)
    terminal_reports._show_minimum(minimum)
    output = capsys.readouterr().out
    assert minimum == original
    for value in ("falha", "2 de 3", "empate", "a", "b", "ausente", "inconclusivo", "7", "omitido"):
        assert value in output.lower()
    assert "Remoções verificadas" in output and "não" in output
    assert "\\u001b" in output and "\x1b" not in output


def test_minimum_shows_certified_empty_reproduction(minimum, capsys):
    minimum.update(reduced=[], one_minimal=True, minimality="one_minimal", minimum_observed_count=1,
                   unresolved_neighbors=0, unresolved_neighbor_details=[], unresolved_neighbor_details_omitted=0)
    terminal_reports._show_minimum(minimum)
    output = capsys.readouterr().out
    assert "0 de 3" in output and "nenhuma" in output.lower()
    assert "Remoções verificadas" in output and "sim" in output.lower()


@pytest.mark.parametrize("command", ["benchmark", "minimizar", "ochiai"])
def test_recorded_inputs_use_local_views_without_git_or_providers(tmp_path, capsys, monkeypatch, command):
    def reject(*args, **kwargs):
        pytest.fail("recorded inputs must not need Git, a provider or the network")

    monkeypatch.setattr("subprocess.Popen", reject)
    monkeypatch.setattr("socket.socket", reject)
    monkeypatch.setattr(terminal, "repository_root", reject)
    monkeypatch.setattr(repository_actions.codex, "review", reject)
    data, expected = {
        "benchmark": ({"cases": {"a": {"expected_findings": ["x"]}}, "groups": {"g": {"a": []}},
                       "calibration": {"observations": {"o": {"case": "a", "finding": "x"}},
                                       "groups": {"g": {"o": 0.5}}, "thresholds": [0.5]}}, "Limiar 0.5"),
        "minimizar": ({"conditions": ["taxa"], "failure_id": "soma",
                       "observations": [{"conditions": ["taxa"], "outcome": "fail", "failure_id": "soma"}]},
                      "Remover taxa"),
        "ochiai": ({"commit": "a" * 40, "tests": []}, "ranking"),
    }[command]
    path = tmp_path / "dados locais.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert cli.main([command, str(path)]) == 0
    out, err = capsys.readouterr()
    assert expected in out and not err


@pytest.mark.parametrize(("command", "filename", "help_words", "output_words"), [
    ("benchmark", "calibracao.json", ("casos de referência", "compar", "offline", "precisão", "recall", "f1", "limiar"),
     ("Limiar 0.5", "precisão", "recall", "F1")),
    ("minimizar", "minimizacao.json", ("menor", "reprodução", "registrada", "remoções", "pendentes"),
     ("total-incorreto", "Remoções verificadas", "Próximos testes")),
])
def test_help_and_real_checkout_examples_work_offline_without_profile(
        tmp_path, capsys, monkeypatch, command, filename, help_words, output_words):
    def reject(*args, **kwargs):
        pytest.fail("examples must not use Git, a provider or the network")

    monkeypatch.setattr("subprocess.Popen", reject)
    monkeypatch.setattr("socket.socket", reject)
    monkeypatch.setattr(terminal, "repository_root", reject)
    monkeypatch.setattr(repository_actions.codex, "review", reject)
    # Run the literal relative examples from a sandbox copy of the checked-out inputs.
    source = Path(__file__).resolve().parents[1] / "benchmarks" / filename
    local = tmp_path / "benchmarks" / filename
    local.parent.mkdir()
    local.write_bytes(source.read_bytes())
    monkeypatch.chdir(tmp_path)
    profile = tmp_path / ".anaconda"
    session = terminal.Session(repo=tmp_path, data_dir=profile)
    console_example = f"/{command} benchmarks/{filename}"
    shell_example = f"anaconda {command} benchmarks/{filename}"

    session.execute(f"/ajuda {command}")
    output = capsys.readouterr().out
    assert all(word in output.casefold() for word in help_words)
    assert console_example in output and shell_example in output
    assert not profile.exists()

    session.execute(console_example)
    output, error = capsys.readouterr()
    assert all(word in output for word in output_words) and not error
    assert not profile.exists()

    assert cli.main(shell_example.split()[1:]) == 0
    output, error = capsys.readouterr()
    assert all(word in output for word in output_words) and not error
    assert not profile.exists()
