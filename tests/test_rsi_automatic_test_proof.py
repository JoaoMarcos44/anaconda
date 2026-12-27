"""New pytest files require the same real RED/GREEN proof in every RSI mode."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

from anaconda_harness import cli, i18n, ledger, rsi
from anaconda_harness.rsi_history import RunSummary
from tests.test_rsi import BASE, Fakes, GENEROUS_BUDGET, SUITE_OK, ab, args_cycle, call, diff_level, environment, git, journal
from tests.test_rsi_local_preview import NEW_TEST_DIFF, PRODUCTION_DIFF, preview
from tests.test_rsi_pairing import entry
from tests.test_rsi_red_green import NEW_TEST, SECOND_TEST, addition


OPTIONS = [
    pytest.param({}, id="option-omitted"),
    pytest.param({"require_red_green": False}, id="option-false"),
]
DEFAULT_SUITE = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests")


def _record_runs(monkeypatch):
    execute = rsi.execute
    calls = []

    def run(command, cwd, timeout_s, **kwargs):
        result = execute(command, cwd, timeout_s, **kwargs)
        level = json.loads((Path(cwd) / "nivel.json").read_text("utf-8"))["completos"]
        phase = "red" if kwargs.get("require_red") else "green" if kwargs.get("case_files") else "suite"
        if kwargs.get("collect_suite"):
            phase = "collection"
        calls.append((phase, tuple(command), dict(kwargs), level, result))
        return result

    monkeypatch.setattr(rsi, "execute", run)
    return calls


def _run_cycle(environment, diff, options, *, suite=None):
    repo, dev, profile = environment
    fake = Fakes(diff)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET,
                               data_dir=profile, command_suite=suite, **options)
    return report.cycles[0], fake


def _existing_suite_regresses_on_candidate(repo):
    (repo / "tests/test_base.py").write_text(
        "import json\nfrom pathlib import Path\n"
        "def test_existing_contract():\n"
        "    assert json.loads(Path('nivel.json').read_text())['completos'] == 5\n",
        encoding="utf-8",
    )
    git(repo, "add", "tests/test_base.py")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid",
        "commit", "-m", "Existing suite")


@pytest.mark.parametrize("options", OPTIONS)
@pytest.mark.parametrize("path", [NEW_TEST, "tests/automatic_proof_test.py"], ids=["prefix", "suffix"])
def test_new_pytest_files_automatically_prove_the_same_cases(environment, monkeypatch, options, path):
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff_level(complete=6, recall=0.85) + addition(path), options)

    assert cycle.state == "VALIDADO" and cycle.candidate is not None and cycle.reasons == ()
    assert len(fake.evaluations) == 2
    assert [call[0] for call in calls] == ["red", "green", "suite", "collection"]
    red, green, suite, collection = calls
    assert red[1] == green[1] == (*DEFAULT_SUITE[:-1], path)
    assert red[2].get("require_red") is True and not green[2].get("require_red")
    assert red[2]["case_files"] == green[2]["case_files"] == (path,)
    assert path in red[2]["must_pass"] and path in green[2]["must_pass"]
    assert red[3] == BASE["completos"] and green[3] == suite[3] == 6
    assert (red[4].code, green[4].code, suite[4].code) == (1, 0, 0)
    assert len(red[4].cases) == 1 and len(red[4].cases[0]) == 32
    assert red[4].cases == green[4].cases
    assert suite[1] == DEFAULT_SUITE and suite[2] == {"require_complete": True}
    assert collection[1] == DEFAULT_SUITE
    assert collection[2] == {"require_complete": True, "collect_suite": True, "added_tests": (path,)}
    assert collection[3] == BASE["completos"] and collection[4].code == 0
    assert len(collection[4].suite.collected) == 1 and len(suite[4].suite.collected) == 2
    assert collection[4].suite.collected < suite[4].suite.collected
    assert not collection[4].suite.skipped and not suite[4].suite.skipped
    start = journal(environment[2])[0]
    assert start["dados"]["provar_novos_testes"] is True and start["dados"]["exigir_red_green"] is False
    assert ledger.patch_record(environment[2], cycle.patch_id)["desfechos"]["provar_novos_testes"] is True
    summary = RunSummary(None, 1)
    summary.add(start)
    assert summary.result()["prove_new_tests"] is True


@pytest.mark.parametrize("value", [False, None, 0, 1, "true", [True]])
def test_legacy_or_invalid_proof_metadata_is_not_evidence(value):
    summary = RunSummary(None, 1)
    summary.add(entry(0, "inicio", {"provar_novos_testes": value}))
    assert "prove_new_tests" not in summary.result()


@pytest.mark.parametrize("language", ["en", "pt"])
def test_automatic_proof_is_visible_before_consent(environment, preview, language):
    diff = (PRODUCTION_DIFF + NEW_TEST_DIFF).encode()
    args = args_cycle(environment, "--preview", "--max-output", "1000")
    with i18n.using(language):
        code, captured, _ = preview(diff)
        data = json.loads(captured.out)
        assert code == 0 and data["prove_new_tests"] is True and data["require_red_green"] is False
        code, captured, _ = preview(diff, extra=("--format", "text"))
        assert code == 0 and "RED/GREEN" in captured.out
        code, output, error, prompts = call([*args, "--format", "json"])
        assert code == 0 and not error and not prompts and json.loads(output)["prove_new_tests"] is True
        code, output, error, prompts = call([*args, "--format", "text"])
        assert code == 0 and not error and not prompts and "RED/GREEN" in output


@pytest.mark.parametrize("options", OPTIONS)
@pytest.mark.parametrize("case,reason,phases", [
    ("already-passes", rsi.RED_UNPROVEN, ["red"]),
    ("collection-error", rsi.RED_UNPROVEN, ["red"]),
    ("still-fails", rsi.GREEN_UNPROVEN, ["red", "green"]),
    ("changed-parameters", rsi.TEST_CASES_CHANGED, ["red", "green"]),
])
def test_unproven_real_pytest_never_reaches_candidate_measurement(environment, monkeypatch, options,
                                                                  case, reason, phases):
    test = addition(NEW_TEST, change_parameter=case == "changed-parameters")
    if case == "already-passes":
        test = test.replace(" == 6", " >= 5")
    elif case == "still-fails":
        test = test.replace(" == 6", " == 7")
    elif case == "collection-error":
        test = test.replace("+import json\n", "+import module_not_present_in_the_fixture\n")
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff_level(complete=6, recall=0.85) + test, options, suite=SUITE_OK)

    assert cycle.state == "REJEITADO" and cycle.candidate is None and cycle.reasons == (reason,)
    assert len(fake.evaluations) == 1
    assert [call[0] for call in calls] == phases
    assert calls[0][3] == BASE["completos"]
    if len(calls) == 2:
        assert calls[0][4].code == 1 and calls[1][3] == 6
    if case == "changed-parameters":
        assert calls[1][4].code == 0 and calls[0][4].cases != calls[1][4].cases


@pytest.mark.parametrize("options", OPTIONS)
def test_automatic_proof_compares_cases_in_every_new_file(environment, monkeypatch, options):
    diff = (diff_level(complete=6, recall=0.85) + addition(NEW_TEST)
            + addition(SECOND_TEST, "test_other_case", change_parameter=True))
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff, options, suite=SUITE_OK)

    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.TEST_CASES_CHANGED,)
    assert cycle.candidate is None and len(fake.evaluations) == 1
    assert [call[0] for call in calls] == ["red", "green"]
    assert all(set(call[2]["case_files"]) == {NEW_TEST, SECOND_TEST} for call in calls)
    assert all(set(call[2]["must_pass"]) == {NEW_TEST, SECOND_TEST} for call in calls)
    assert calls[0][4].code == 1 and calls[1][4].code == 0
    assert len(calls[0][4].cases) == len(calls[1][4].cases) == 2
    red_cases = dict(zip(calls[0][2]["case_files"], calls[0][4].cases))
    green_cases = dict(zip(calls[1][2]["case_files"], calls[1][4].cases))
    assert red_cases[NEW_TEST] == green_cases[NEW_TEST]
    assert red_cases[SECOND_TEST] != green_cases[SECOND_TEST]


@pytest.mark.parametrize("options", OPTIONS)
def test_automatic_green_does_not_bypass_the_full_existing_suite(environment, monkeypatch, options):
    _existing_suite_regresses_on_candidate(environment[0])
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff_level(complete=6, recall=0.85) + addition(NEW_TEST), options)

    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.SUITE_FAILED,)
    assert cycle.candidate is None and len(fake.evaluations) == 1
    assert [call[0] for call in calls] == ["red", "green", "suite"]
    assert (calls[0][4].code, calls[1][4].code) == (1, 0)
    assert calls[2][1] == DEFAULT_SUITE and calls[2][2] == {"require_complete": True}
    assert calls[2][4].code != 0


@pytest.mark.parametrize("options", OPTIONS)
@pytest.mark.parametrize("regression", [False, True], ids=["suite-passes", "suite-fails"])
def test_production_only_patch_still_runs_the_full_suite(environment, monkeypatch, options, regression):
    if regression:
        _existing_suite_regresses_on_candidate(environment[0])
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff_level(complete=6, recall=0.85), options)

    assert cycle.state == ("REJEITADO" if regression else "VALIDADO")
    assert cycle.reasons == ((rsi.SUITE_FAILED,) if regression else ())
    assert (cycle.candidate is None) is regression
    assert len(fake.evaluations) == (1 if regression else 2)
    assert [call[0] for call in calls] == (["suite"] if regression else ["suite", "collection"])
    assert calls[0][1] == DEFAULT_SUITE and calls[0][2] == {"require_complete": True}
    assert (calls[0][4].code != 0) is regression
    if not regression:
        assert calls[1][1] == DEFAULT_SUITE and calls[1][2] == {"require_complete": True, "collect_suite": True}
        assert calls[1][3] == BASE["completos"] and calls[1][4].code == 0
        assert calls[0][4].suite == calls[1][4].suite and len(calls[1][4].suite.collected) == 1


def test_explicit_proof_option_still_requires_a_new_pytest_file(environment, monkeypatch):
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff_level(complete=6, recall=0.85), {"require_red_green": True})

    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.NEW_TEST_REQUIRED,)
    assert cycle.candidate is None and len(fake.evaluations) == 1 and calls == []


@pytest.mark.parametrize("already_passes", [False, True], ids=["valid-proof", "red-already-passes"])
def test_local_cli_without_flag_requires_real_proof(environment, monkeypatch, capsys, already_passes):
    repo, dev, profile = environment
    test = NEW_TEST_DIFF
    if already_passes:
        test = test.replace("assert soma(1, 2) == 4", "assert soma(1, 2) in (3, 4)")
    diff = PRODUCTION_DIFF + test
    path = repo.parent / "candidate.diff"
    path.write_bytes(diff.encode("utf-8"))
    digest = sha256(diff.encode("utf-8")).hexdigest()
    evaluations = []

    def evaluate(_evaluator, worktree, _dev_set):
        candidate = "+ 1" in (Path(worktree) / "calc.py").read_text("utf-8")
        evaluations.append(candidate)
        return ab(6 if candidate else 5, 0.85 if candidate else 0.8, 0.5, 1000)

    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", lambda _: "EXECUTAR " + digest[:12])
    calls = _record_runs(monkeypatch)
    args = ["rsi", "evaluate-diff", "--repo", str(repo), "--scope", ".", "--target", "calc.py",
            "--dev-set", str(dev), "--ledger-dir", str(profile), "--diff-file", str(path), "--format", "json"]
    code = cli.main(args)
    out, _ = capsys.readouterr()
    data = json.loads(out)

    assert code == (1 if already_passes else 0)
    assert data["status"] == ("rejected" if already_passes else "validated")
    assert data["prove_new_tests"] is True and data["require_red_green"] is False
    assert evaluations == ([False] if already_passes else [False, True])
    assert [call[0] for call in calls] == (
        ["red"] if already_passes else ["red", "green", "suite", "collection"])
    if already_passes:
        assert data["reason"] == "red_unproven"
