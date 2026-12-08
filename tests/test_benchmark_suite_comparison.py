"""The RSI evaluator compares the nominated revisions using independent pytest logs."""
import hashlib
import json
from pathlib import Path
import runpy

import pytest


main = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/compare_pytest.py"))["main"]
OLD, REFERENCE, CANDIDATE = "1" * 40, "2" * 40, "3" * 40
BASE_TEST = "tests/test_recibo.py"
NEW_TEST = "tests/test_historico.py"
FAILED = BASE_TEST + "::test_selecao"


def receipt(folder, name, commit, *, failed=False, tests=(BASE_TEST,), log=None, summary=None):
    if summary is None:
        summary = "1 failed, 2 passed in 0.42s" if failed else "3 passed in 0.42s"
    if log is None:
        log = (f"FAILED {FAILED} - AssertionError\n" if failed else "") + summary + "\n"
    path = folder / (name + ".json")
    raw = log.encode()
    path.with_suffix(".log").write_bytes(raw)
    path.write_text(json.dumps({"tests": list(tests), "commit": commit, "exit_code": int(failed),
                                "log_sha256": hashlib.sha256(raw).hexdigest(),
                                "elapsed_s": 0.42, "summary": summary}), encoding="utf-8")
    return path


def compare(left, left_sha, right, right_sha):
    return main(["--reference", left_sha, "--candidate", right_sha, str(left), str(right)])


def test_latest_reference_exposes_reintroduced_failure_and_only_new_modules(tmp_path, capsys):
    old = receipt(tmp_path, "original", OLD, failed=True)
    reference = receipt(tmp_path, "validado", REFERENCE, tests=(BASE_TEST, NEW_TEST))
    candidate = receipt(tmp_path, "candidato", CANDIDATE, failed=True, tests=(BASE_TEST, NEW_TEST))
    assert compare(old, OLD, candidate, CANDIDATE) == 0
    historical = json.loads(capsys.readouterr().out)
    assert historical["added_test_modules"] == [NEW_TEST] and historical["shared_failures"] == [FAILED]
    assert compare(reference, REFERENCE, candidate, CANDIDATE) == 1
    incremental = json.loads(capsys.readouterr().out)
    assert incremental["reference"]["commit"] == REFERENCE and incremental["candidate"]["commit"] == CANDIDATE
    assert incremental["new_failures"] == [FAILED] and incremental["added_test_modules"] == []
    assert compare(old, OLD, reference, REFERENCE) == 0
    fixed = json.loads(capsys.readouterr().out)
    assert fixed["resolved_failures"] == [FAILED] and fixed["new_failures"] == []


@pytest.mark.parametrize("problem", ["reference_sha", "candidate_sha", "missing_module", "changed_log", "partial"])
def test_incomparable_runs_produce_no_approval(tmp_path, capsys, problem):
    base = receipt(tmp_path, "base", REFERENCE, tests=(BASE_TEST, NEW_TEST))
    modules = (BASE_TEST,) if problem == "missing_module" else (BASE_TEST, NEW_TEST)
    candidate = receipt(tmp_path, "candidato", CANDIDATE, tests=modules,
                        log="stopping after 1 failures\n3 passed in 0.42s\n" if problem == "partial" else None)
    if problem == "changed_log":
        candidate.with_suffix(".log").write_text("3 passed in 0.10s\n", encoding="utf-8")
    assert compare(base, OLD if problem == "reference_sha" else REFERENCE,
                   candidate, OLD if problem == "candidate_sha" else CANDIDATE) == 2
    output = capsys.readouterr()
    assert output.out == "" and "inconclusiva" in output.err


def test_historical_windows_log_keeps_both_hashes(tmp_path, capsys):
    left = receipt(tmp_path, "base", REFERENCE)
    right = receipt(tmp_path, "candidato", CANDIDATE, log="3 passed in 0.42s\r\n")
    path = right.with_suffix(".log")
    path.write_bytes(b"3 passed in 0.42s\r\r\n")
    assert compare(left, REFERENCE, right, CANDIDATE) == 0
    observed = json.loads(capsys.readouterr().out)["candidate"]
    assert observed["hash_representation"] == "before_windows_newline_translation"
    assert observed["stored_log_sha256"] != observed["declared_log_sha256"]


def test_all_failures_are_compared_in_both_directions(tmp_path, capsys):
    left = receipt(tmp_path, "base", REFERENCE, summary="1 passed in 0.42s")
    right = receipt(tmp_path, "candidato", CANDIDATE, failed=True, summary="1 failed in 0.42s")
    assert compare(left, REFERENCE, right, CANDIDATE) == 1
    assert json.loads(capsys.readouterr().out)["new_failures"] == [FAILED]
    assert compare(right, CANDIDATE, left, REFERENCE) == 0
    assert json.loads(capsys.readouterr().out)["resolved_failures"] == [FAILED]


@pytest.mark.parametrize("partial", ["base", "candidato"])
def test_deselected_cases_make_either_run_inconclusive(tmp_path, capsys, partial):
    summary = "2 passed, 1 deselected in 0.42s"
    left = receipt(tmp_path, "base", REFERENCE, summary=summary if partial == "base" else None)
    right = receipt(tmp_path, "candidato", CANDIDATE, summary=summary if partial == "candidato" else None)
    assert compare(left, REFERENCE, right, CANDIDATE) == 2
    output = capsys.readouterr()
    assert output.out == "" and "inconclusiva" in output.err
