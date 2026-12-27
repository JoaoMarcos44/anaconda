"""Pin a measured reference before a provider request or candidate execution."""
from copy import deepcopy
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, ledger, profile_cli, rsi
from tests.test_rsi import (CASE_SECRET, GENEROUS_BUDGET, SUITE_OK, ab, args_cycle,
                            call, diff_level, environment, journal)
from tests.test_rsi_focus import planning
from tests.test_rsi_local_preview import NEW_TEST_DIFF, PRODUCTION_DIFF, preview


PRIVATE_REFERENCE = "private-reference-fixture-9324"
DIFF = PRODUCTION_DIFF + NEW_TEST_DIFF


def measurement(complete=5):
    data = ab(complete, 0.85 if complete == 6 else 0.8, 0.5, 1000)
    reference = ab(3, 0.6, 0.4, 5000)
    for case, sample in zip(data["casos"], reference["casos"], strict=True):
        case["defeito"] = PRIVATE_REFERENCE
        case["bracos"]["arquivo_alvo"] = deepcopy(sample["bracos"]["anaconda"])
    data["agregados"]["por_linguagem"]["py"]["arquivo_alvo"] = deepcopy(
        reference["agregados"]["geral"]["anaconda"]
    )
    return data


def swap_references(data):
    changed = deepcopy(data)
    first, last = changed["casos"][0]["bracos"], changed["casos"][-1]["bracos"]
    first["arquivo_alvo"], last["arquivo_alvo"] = last["arquivo_alvo"], first["arquivo_alvo"]
    return changed


def measure_baseline(environment):
    repo, dev, _ = environment
    commit = rsi._head(repo)
    code, output, _, prompts = call(
        ["rsi", "base", "--repo", str(repo), "--dev-set", str(dev), "--format", "json"],
        [f"MEDIR {commit[:12]}"],
    )
    assert code == 0 and len(prompts) == 1
    result = json.loads(output)
    assert result["status"] == "measured" and result["commit"] == commit
    return result["reference_sha256"]


def local_args(environment, action="evaluate-diff"):
    repo, dev, profile = environment
    diff_file = repo.parent / "candidate.diff"
    diff_file.write_text(DIFF, encoding="utf-8", newline="")
    return ["rsi", action, "--repo", str(repo), "--scope", ".", "--target", "calc.py",
            "--dev-set", str(dev), "--ledger-dir", str(profile), "--diff-file", str(diff_file),
            "--require-red-green", "--format", "json"]


def diff_confirmation():
    return "EXECUTAR " + sha256(DIFF.encode("utf-8")).hexdigest()[:12]


@pytest.mark.parametrize("action,flag", [
    ("cycle", "--reference-sha256"), ("ciclo", "--referencias-sha256"),
    ("evaluate-diff", "--reference-sha256"), ("avaliar-diff", "--referencias-sha256"),
])
def test_base_pin_blocks_drift_before_any_candidate_work(environment, monkeypatch, action, flag):
    _, _, profile = environment
    original = measurement()
    changed = swap_references(original)
    assert changed["agregados"] == original["agregados"]
    assert rsi._reference_digest(changed) != rsi._reference_digest(original)
    evaluate = Mock(side_effect=[original, changed])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    with i18n.using("en"):
        pin = measure_baseline(environment)
        send = Mock(side_effect=AssertionError("unexpected provider request"))
        request = Mock(side_effect=AssertionError("unexpected proposal preparation"))
        attempt = Mock(side_effect=AssertionError("unexpected patch attempt"))
        suite = Mock(side_effect=AssertionError("unexpected candidate tests"))
        monkeypatch.setattr(rsi.implementation, "send", send)
        monkeypatch.setattr(rsi, "metrics_request", request)
        monkeypatch.setattr(rsi, "patch_attempt", attempt)
        monkeypatch.setattr(rsi, "_test_candidate", suite)
        if action in ("cycle", "ciclo"):
            args = args_cycle(environment, "--target", "calc.py", "--max-output", "1000",
                              "--max-cycles", "1", "--authorized", flag, pin.upper())
            args[1] = action
            code, output, error, prompts = call(args, ["RSI"])
        else:
            args = [*local_args(environment, action), flag, pin.upper()]
            # The JSON channel must remain empty until the final report. Observe the
            # actual consent prompt separately from the review printed on stderr.
            read = Mock(wraps=rsi.prompt_privacy.read_line)
            monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
            code, output, error, prompts = call(args, [diff_confirmation()])
            read.assert_called_once()
            assert diff_confirmation() in read.call_args.args[0]
            assert sha256(DIFF.encode("utf-8")).hexdigest() in error and pin in error
            assert prompts == [""]
            result = json.loads(output)
            assert result["reason"] == "reference_mismatch"
            assert "case_details" not in result and "baseline" not in result and "candidate" not in result
        assert code != 0 and len(prompts) == 1
        assert "reference" in (output + error).lower()
    assert evaluate.call_count == 2
    assert all(mock.call_count == 0 for mock in (send, request, attempt, suite))
    entries = journal(profile)
    assert [entry["tipo"] for entry in entries] == ["inicio", "abortado"]
    assert not ledger.patches(profile)
    exposed = output + error + json.dumps(entries)
    for private in (CASE_SECRET, PRIVATE_REFERENCE, rsi._reference_digest(changed)):
        assert private not in exposed


@pytest.mark.parametrize("pinned", [True, False], ids=["matching-pin", "no-pin"])
def test_python_cycle_runs_when_reference_matches_or_no_pin(environment, monkeypatch, pinned):
    repo, dev, profile = environment
    baseline, candidate = measurement(), measurement(6)
    evaluate = Mock(side_effect=[baseline, candidate])
    generate = Mock(return_value=rsi.Proposal(diff_level(complete=6, recall=0.85), 10, 0.01))
    approve = Mock(return_value=True)
    suite = Mock(return_value=[])
    monkeypatch.setattr(rsi, "_test_candidate", suite)
    options = {"reference_sha256": rsi._reference_digest(baseline).upper()} if pinned else {}
    report = rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate,
                               approve_patch=approve, budget=GENEROUS_BUDGET, data_dir=profile,
                               command_suite=SUITE_OK, **options)
    assert len(report.cycles) == 1 and report.cycles[0].state == "VALIDADO"
    assert evaluate.call_count == 2
    generate.assert_called_once()
    approve.assert_called_once()
    suite.assert_called_once()


def test_python_cycle_rejects_reference_drift_before_opening_attempt(environment, monkeypatch):
    repo, dev, profile = environment
    original = measurement()
    changed = swap_references(original)
    evaluate = Mock(return_value=changed)
    generate, approve = Mock(), Mock()
    attempt, suite = Mock(), Mock()
    monkeypatch.setattr(rsi, "patch_attempt", attempt)
    monkeypatch.setattr(rsi, "_test_candidate", suite)
    with pytest.raises(ValueError, match="reference") as caught:
        rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate, approve_patch=approve,
                          budget=GENEROUS_BUDGET, data_dir=profile, command_suite=SUITE_OK,
                          reference_sha256=rsi._reference_digest(original))
    assert CASE_SECRET not in str(caught.value) and PRIVATE_REFERENCE not in str(caught.value)
    evaluate.assert_called_once()
    assert all(mock.call_count == 0 for mock in (generate, approve, attempt, suite))
    assert [entry["tipo"] for entry in journal(profile)] == ["inicio", "abortado"]


@pytest.mark.parametrize("invalid", ["", "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n",
                                     "Ａ" * 64, True, 0, [], {}, b"a" * 64])
def test_python_cycle_rejects_invalid_reference_pin_before_start(environment, invalid):
    repo, dev, profile = environment
    evaluate, generate, approve = Mock(), Mock(), Mock()
    with pytest.raises(ValueError, match="64 hexadecimal digits"):
        rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate, approve_patch=approve,
                          budget=GENEROUS_BUDGET, data_dir=profile, command_suite=SUITE_OK,
                          reference_sha256=invalid)
    assert all(mock.call_count == 0 for mock in (evaluate, generate, approve))
    assert not profile.exists()


@pytest.mark.parametrize("pinned", [True, False], ids=["matching-pin", "no-pin-with-drift"])
def test_local_diff_runs_after_matching_pin_or_without_pin(environment, monkeypatch, pinned):
    baseline = measurement()
    current = baseline if pinned else swap_references(baseline)
    candidate = measurement(6) if pinned else swap_references(measurement(6))
    evaluate = Mock(side_effect=[baseline, current, candidate])
    suite, send = Mock(return_value=[]), Mock(side_effect=AssertionError("unexpected provider request"))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "_test_candidate", suite)
    monkeypatch.setattr(rsi.implementation, "send", send)
    with i18n.using("en"):
        pin = measure_baseline(environment)
        args = local_args(environment)
        if pinned:
            args += ["--reference-sha256", pin]
        code, output, _, prompts = call(args, [diff_confirmation()])
    assert code == 0 and len(prompts) == 1
    result = json.loads(output)
    assert result["status"] == "validated"
    if pinned:
        assert result["expected_reference_sha256"] == pin and result["reference_check"] == "verified"
    else:
        assert "expected_reference_sha256" not in result and "reference_check" not in result
    assert evaluate.call_count == 3
    suite.assert_called_once()
    send.assert_not_called()


def test_timeout_before_baseline_never_reports_a_verified_reference(environment, monkeypatch):
    pin = rsi._reference_digest(measurement())
    measure = Mock(side_effect=rsi._DeadlineReached())
    blocked = Mock(side_effect=AssertionError("the reference was never checked"))
    monkeypatch.setattr(rsi, "_measure_base", measure)
    monkeypatch.setattr(rsi, "_test_candidate", blocked)
    monkeypatch.setattr(rsi, "patch_attempt", blocked)
    code, output, _, _ = call([*local_args(environment), "--reference-sha256", pin], [diff_confirmation()])
    result = json.loads(output)
    assert code == 1 and result["status"] == "deadline" and result["baseline"] is None
    assert result["expected_reference_sha256"] == pin and result["reference_check"] == "pending"
    measure.assert_called_once()
    blocked.assert_not_called()


def test_matching_pin_does_not_exempt_the_candidate_from_the_same_reference(environment, monkeypatch):
    baseline, candidate = measurement(), swap_references(measurement(6))
    pin = rsi._reference_digest(baseline)
    evaluate = Mock(side_effect=[baseline, candidate])
    suite = Mock(return_value=[])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "_test_candidate", suite)
    code, output, error, _ = call([*local_args(environment), "--reference-sha256", pin], [diff_confirmation()])
    result = json.loads(output)
    assert code == 1 and result["status"] == "rejected" and result["reason"] == "scale_changed"
    assert result["candidate"] is None and result["delta"] is None and "case_details" not in result
    assert evaluate.call_count == 2
    suite.assert_called_once()
    for value in (PRIVATE_REFERENCE, CASE_SECRET, rsi._reference_digest(candidate)):
        assert value not in output + error + json.dumps(journal(environment[2]))


@pytest.mark.parametrize("action,flag", [
    ("cycle", "--reference-sha256"), ("ciclo", "--referencias-sha256"),
])
def test_cycle_preview_reports_reference_check_pending(planning, monkeypatch, capsys, action, flag):
    repo, profile, _, _ = planning
    dev = repo.parent / "dataset"
    dev.mkdir()
    (dev / "case.txt").write_text("fixture", encoding="utf-8")
    rsi.seal_dataset(dev)
    blocked = Mock(side_effect=AssertionError("preview must not measure"))
    monkeypatch.setattr(rsi, "evaluate_with_ab", blocked)
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    code = rsi.main_cli([action, "--repo", str(repo), "--scope", "pkg", "--dev-set", str(dev),
                         "--ledger-dir", str(profile), "--preview", "--format", "json", flag, "A" * 64])
    data = json.loads(capsys.readouterr().out)
    assert code == 0 and data["status"] == "preview"
    assert data["expected_reference_sha256"] == "a" * 64 and data["reference_check"] == "pending"
    blocked.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("change", ["budget", "reorder", "candidate-arm"])
def test_pin_includes_the_prompt_budget_but_omits_order_and_anaconda_scores(environment, monkeypatch, change):
    repo, dev, profile = environment
    original = measurement()
    original["orcamento_bytes"] = 32000
    current = measurement(6) if change == "candidate-arm" else deepcopy(original)
    current["orcamento_bytes"] = 2048 if change == "budget" else 32000
    if change == "reorder":
        current["casos"].reverse()
    evaluate = Mock(return_value=current)
    generate = Mock(return_value=rsi.Proposal(PRODUCTION_DIFF))
    approve = Mock(return_value=False)
    suite = Mock(side_effect=AssertionError("unexpected test run"))
    monkeypatch.setattr(rsi, "_test_candidate", suite)

    def cycle():
        return rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate,
                                 approve_patch=approve, budget=GENEROUS_BUDGET, data_dir=profile,
                                 command_suite=SUITE_OK, reference_sha256=rsi._reference_digest(original))

    if change == "budget":
        with pytest.raises(ValueError, match="reference"):
            cycle()
        generate.assert_not_called()
        approve.assert_not_called()
        assert not ledger.patches(profile)
    else:
        result, = cycle().cycles
        assert result.reasons == (rsi.REVIEW_REJECTED,)
        generate.assert_called_once()
        approve.assert_called_once()
    evaluate.assert_called_once()
    suite.assert_not_called()


@pytest.mark.parametrize("action,flag", [
    ("evaluate-diff", "--reference-sha256"), ("avaliar-diff", "--referencias-sha256"),
])
def test_diff_preview_reports_reference_check_pending(preview, action, flag):
    code, captured, _ = preview(DIFF.encode(), action=action, extra=(flag, "A" * 64))
    data = json.loads(captured.out)
    assert code == 0 and data["status"] == "preview"
    assert data["expected_reference_sha256"] == "a" * 64 and data["reference_check"] == "pending"


@pytest.mark.parametrize("language,flag,words", [
    ("en", "--reference-sha256", ("pending", "checked", "measure")),
    ("pt", "--referencias-sha256", ("pendente", "verific", "medir")),
])
def test_diff_preview_text_describes_a_pending_reference(preview, language, flag, words):
    with i18n.using(language):
        code, captured, _ = preview(PRODUCTION_DIFF.encode(), extra=("--format", "text", flag, "A" * 64))
    assert code == 0 and "a" * 64 in captured.out
    assert any(word in captured.out.lower() for word in words)


def test_unpinned_diff_preview_preserves_its_report(preview):
    code, captured, _ = preview(PRODUCTION_DIFF.encode())
    data = json.loads(captured.out)
    assert code == 0 and data["status"] == "preview"
    assert "expected_reference_sha256" not in data and "reference_check" not in data


@pytest.mark.parametrize("action,flag", [
    ("cycle", "--reference-sha256"), ("ciclo", "--referencias-sha256"),
    ("evaluate-diff", "--reference-sha256"), ("avaliar-diff", "--referencias-sha256"),
])
@pytest.mark.parametrize("invalid", ["", "0" * 63, "0" * 65, "g" * 64])
def test_invalid_reference_pin_stops_before_profile_or_measurement(tmp_path, monkeypatch, action, flag, invalid):
    blocked = Mock(side_effect=AssertionError("invalid pin must stop in argument parsing"))
    monkeypatch.setattr(profile_cli, "unlocked", blocked)
    monkeypatch.setattr(rsi, "_measure_base", blocked)
    args = [action, "--repo", str(tmp_path), "--dev-set", str(tmp_path), "--scope", ".",
            "--preview", flag, invalid]
    if "diff" in action:
        args += ["--diff-file", "missing.diff", "--target", "calc.py"]
    with pytest.raises(SystemExit) as caught:
        rsi.main_cli(args)
    assert caught.value.code == 2
    blocked.assert_not_called()


def test_cycle_reference_pin_requires_a_dataset_before_profile(planning, monkeypatch, capsys):
    repo, profile, _, _ = planning
    blocked = Mock(side_effect=AssertionError("profile must stay closed"))
    monkeypatch.setattr(profile_cli, "unlocked", blocked)
    code = rsi.main_cli(["cycle", "--preview", "--repo", str(repo), "--scope", "pkg",
                         "--ledger-dir", str(profile), "--format", "json", "--reference-sha256", "a" * 64])
    assert code != 0 and json.loads(capsys.readouterr().out)["status"] == "invalid"
    blocked.assert_not_called()
