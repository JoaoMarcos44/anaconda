"""Inspect saved measurements and revisit limits without starting a new experiment."""
from contextlib import ExitStack
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from anaconda_harness import experiment
from anaconda_harness.integrity import digest


def _read(capsys, *args, code=0, archived=False):
    with ExitStack() as stack:
        for name in ("socket.socket", "anaconda_harness.conversation.Prompt.submit"):
            stack.enter_context(patch(name, side_effect=AssertionError(name)))
        if archived:
            for name in ("subprocess.Popen", "anaconda_harness.experiment_tokens.token_counter",
                         "anaconda_harness.conversation.Conversation.preview"):
                stack.enter_context(patch(name, side_effect=AssertionError(name)))
        assert experiment.main(["purple-team", *args]) == code
    out, err = capsys.readouterr()
    if code == 1:
        assert not out and "ANACONDA" in err and "Traceback" not in err
        return err
    assert not err
    return out


def _store(path, value):
    saved = {k: v for k, v in value.items() if k != "report_sha256"}
    saved["report_sha256"] = digest(saved)
    path.write_text(json.dumps(saved), encoding="utf-8")
    return saved["report_sha256"]


@pytest.mark.parametrize("name", ["alias-switch", "two-callers"])
def test_reopen_single_scenario_reproduces_all_formats_without_git_or_counter(tmp_path, capsys, name):
    args = ["--scenario", name, "--budget-bytes", "2080", "--budget-bytes", "2208", "--count-tokens", "--strict"]
    code = 3 if name == "two-callers" else 0
    path = tmp_path / "result.json"
    original = _read(capsys, *args, code=code)
    path.write_text(original, encoding="utf-8")
    stamp = json.loads(original)["report_sha256"]
    saved = ["--from-report", str(path), "--report-sha256", stamp, "--strict"]
    for mode in ("json", "text", "html", "compact"):
        actual = _read(capsys, *saved, "--format", mode, code=code, archived=True)
        assert actual == (original if mode == "json" else _read(capsys, *args, "--format", mode, code=code))


def test_archived_comparison_repeats_pair_growth_without_any_fixture(tmp_path, capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    baseline = json.loads(reference.read_text(encoding="utf-8"))
    path = tmp_path / "new.json"
    args = ["--suite", "labels", "--breakdown"]
    path.write_text(_read(capsys, *args), encoding="utf-8")
    options = ["--baseline", str(reference), "--baseline-sha256", baseline["report_sha256"],
               "--max-pair-byte-growth", "155", "--strict"]
    expected = _read(capsys, *args, *options, code=3)
    recorded = _read(capsys, "--from-report", str(path), *options, archived=True, code=3)
    assert recorded == expected
    assert json.loads(recorded)["comparison"]["pairs_exceeded"]["prompt_3050"] == {"requested-label": ["prompt_bytes"]}


def test_archived_controls_reject_false_evidence_and_incompatible_settings(tmp_path, capsys):
    path = tmp_path / "saved.json"
    data = _read(capsys, "--scenario", "alias-switch", "--budget-bytes", "2400")
    path.write_text(data, encoding="utf-8")
    replay = ["--from-report", str(path)]
    for options in (["--suite", "core"], ["--count-tokens"], ["--budget-bytes", "2400"],
                    ["--report-sha256", "0" * 64], ["--breakdown"],
                    ["--max-token-growth", "0", "--baseline", str(path)]):
        _read(capsys, *replay, *options, code=1, archived=True)
    _read(capsys, "--report-sha256", "0" * 64, code=1, archived=True)
    for field, value in (("caller", False), ("prompt_bytes", 1), ("selected_lines", {"shop/app.py": [27]})):
        report = json.loads(data)
        report["evidence"]["controls"]["positive"]["previews"]["2400"][field] = value
        _store(path, report)
        _read(capsys, *replay, code=1, archived=True)
    report = json.loads(data)
    report["evidence"]["controls"]["positive"]["destinations"]["search"] = []
    _store(path, report)
    _read(capsys, *replay, code=1, archived=True)


def test_archived_estimates_cannot_enforce_measured_token_growth(tmp_path, capsys):
    path = tmp_path / "estimated.json"
    with patch("anaconda_harness.experiment_tokens.token_counter",
               return_value=(lambda s: len(s.encode()) // 4, "bytes/4")):
        result = _read(capsys, "--scenario", "alias-switch", "--count-tokens", "--breakdown")
    path.write_text(result, encoding="utf-8")
    replay = ["--from-report", str(path), "--baseline", str(path)]
    _read(capsys, *replay, "--max-pair-token-growth", "0", code=1, archived=True)
    result = json.loads(_read(capsys, *replay, "--max-pair-byte-growth", "0", archived=True))
    assert result["tokens_estimated"] and not result["comparison"]["pairs_exceeded"]
    _store(path, result)
    _read(capsys, "--from-report", str(path), code=1, archived=True)


def test_reference_cannot_report_growth_against_a_total_its_own_previews_disprove(tmp_path, capsys):
    path = tmp_path / "reference.json"
    args = ["--scenario", "alias-switch", "--budget-bytes", "2400"]
    raw = json.loads(_read(capsys, *args))
    raw["groups"]["prompt_2400"]["prompt_bytes"] -= 33
    _store(path, raw)
    _read(capsys, *args, "--baseline", str(path), "--max-byte-growth", "0", code=1, archived=True)


def test_a_shorter_negative_control_does_not_require_nonexistent_positive_proof(tmp_path, capsys):
    from dataclasses import replace
    from anaconda_harness.purple_scenarios import scenarios_for

    catalog = scenarios_for("exports")
    package = "shop/__init__.py"
    scenario = replace(catalog["assigned-export"], negative_extras=((package, "from .other import total as price\n"),))
    path = tmp_path / "reference.json"
    args = ["--suite", "exports", "--scenario", "assigned-export", "--budget-bytes", "2400"]
    with patch.dict(catalog, {"assigned-export": scenario}):
        raw = _read(capsys, *args, "--strict")
        controls = json.loads(raw)["evidence"]["controls"]
        for role, expected in (("positive", [1, 2]), ("negative", [1])):
            assert [row["line"] for row in controls[role]["required_lines"] if row["path"] == package] == expected
        path.write_text(raw, encoding="utf-8")
        assert _read(capsys, "--from-report", str(path), archived=True) == raw

    invalid = replace(scenario, proof=((package, 3),))
    with patch.dict(catalog, {"assigned-export": invalid}):
        _read(capsys, *args, archived=True, code=1)


def test_repeat_executes_exactly_the_saved_ids_and_can_focus_on_previous_failures(tmp_path, capsys):
    from anaconda_harness.experiment_data import fixture_repository

    path = tmp_path / "saved.json"
    args = ["--suite", "all", "--budget-bytes", "2080", "--budget-bytes", "2400", "--breakdown", "--strict"]
    original = _read(capsys, *args, "--scenario", "two-callers", "--scenario", "alias-switch", code=3)
    path.write_text(original, encoding="utf-8")
    source = json.loads(original)
    assert list(source["replay"]) == ["two-callers"]
    saved = ["--repeat", str(path), "--report-sha256", source["report_sha256"], "--strict"]
    direct = _read(capsys, *args, "--scenario", "two-callers", code=3)
    with patch("anaconda_harness.experiment_purple.fixture_repository", wraps=fixture_repository) as create:
        assert _read(capsys, *saved, code=3) == original
        assert create.call_count == 4
        create.reset_mock()
        assert _read(capsys, *saved, "--failed-only", code=3) == direct
        assert create.call_count == 2
        assert all(not call.args[0].parent.parent.exists() for call in create.call_args_list)
    assert path.read_text(encoding="utf-8") == original


def test_repeat_can_show_recoveries_without_reusing_historical_measurements(capsys):
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-65c2652.json"
    result = json.loads(_read(capsys, "--repeat", str(path), "--baseline", str(path), "--strict"))
    assert result["status"] == "passed"
    assert result["inputs_sha256"] == json.loads(path.read_text(encoding="utf-8"))["inputs_sha256"]
    assert result["comparison"]["changes"]["calls"]["recoveries"]["false_positives"] == [
        "import-conditional", "import-write",
    ]
    subset = json.loads(_read(capsys, "--repeat", str(path), "--failed-only", "--strict"))
    assert subset["status"] == "passed"
    assert subset["scenarios"] == [n for n in result["scenarios"] if n != "import-restore"]
    assert subset["groups"]["calls"]["tp"] == subset["groups"]["calls"]["tn"] == 7


def test_repeat_rejects_empty_selection_conflicts_and_inconsistent_controls_before_git(tmp_path, capsys):
    path = tmp_path / "saved.json"
    raw = json.loads(_read(capsys, "--scenario", "alias-switch"))
    _store(path, raw)
    repeat = ["--repeat", str(path)]
    for options in (["--failed-only"], ["--suite", "core"], ["--count-tokens"], ["--budget-bytes", "2400"],
                    ["--report-sha256", "0" * 64]):
        _read(capsys, *repeat, *options, code=1, archived=True)
    for args in (["--failed-only"], ["--failed-only", "--list"], ["--failed-only", "--from-report", str(path)]):
        _read(capsys, *args, code=1, archived=True)
    raw["replay"] = {"alias-switch": "unexpected text"}
    _store(path, raw)
    _read(capsys, *repeat, code=1, archived=True)
    raw["replay"] = {}
    raw["evidence"]["controls"]["positive"]["previews"]["2400"]["selected_lines"] = {}
    _store(path, raw)
    _read(capsys, *repeat, code=1, archived=True)


def test_repeat_preserves_the_saved_token_method_without_silent_fallback(tmp_path, capsys):
    path = tmp_path / "tokens.json"
    options = ["--scenario", "alias-switch", "--count-tokens", "--budget-bytes", "2400"]
    with patch("anaconda_harness.experiment_tokens.importlib.util.find_spec", return_value=None):
        estimated = _read(capsys, *options)
    assert json.loads(estimated)["tokens_estimated"]
    path.write_text(estimated, encoding="utf-8")
    with patch("anaconda_harness.experiment_tokens.token_counter", side_effect=AssertionError("reselect")):
        assert _read(capsys, "--repeat", str(path)) == estimated

    with patch("anaconda_harness.experiment_tokens.token_counter",
               return_value=(lambda s: len(s), "tiktoken:cl100k_base")):
        path.write_text(_read(capsys, *options), encoding="utf-8")
    with patch("anaconda_harness.experiment_tokens.token_counter", return_value=(len, "bytes/4")), \
            patch("subprocess.Popen", side_effect=AssertionError("process")):
        error = _read(capsys, "--repeat", str(path), code=1)
    assert "cl100k_base" in error


def test_repeat_checks_fixture_identity_on_a_full_rerun(tmp_path, capsys):
    from dataclasses import replace
    from anaconda_harness.purple_scenarios import scenarios_for

    path = tmp_path / "saved.json"
    path.write_text(_read(capsys, "--scenario", "alias-switch", "--scenario", "loop-shadow"), encoding="utf-8")
    cases = scenarios_for("core")
    updated = replace(cases["alias-switch"], positive=cases["alias-switch"].positive + "# updated\n")
    with patch.dict(cases, {"alias-switch": updated}):
        message = _read(capsys, "--repeat", str(path), code=1)
        assert "entradas" in message


def test_conflicting_sources_identities_and_limits_cannot_be_silently_replaced(tmp_path, capsys):
    path = tmp_path / "passing.json"
    report = _read(capsys, "--scenario", "alias-switch", "--budget-bytes", "2400")
    path.write_text(report, encoding="utf-8")
    stamp = json.loads(report)["report_sha256"]
    failed = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-65c2652.json"
    saved = ["--from-report", str(path)]
    baseline = ["--baseline", str(path)]
    for name, first, last, options in (
        ("--from-report", str(failed), str(path), []),
        ("--repeat", str(failed), str(path), []),
        ("--baseline", str(failed), str(path), saved),
        ("--report-sha256", "0" * 64, stamp, saved),
        ("--baseline-sha256", "0" * 64, stamp, saved + baseline),
        ("--max-byte-growth", "-1", "0", saved + baseline),
        ("--suite", "chains", "core", ["--scenario", "alias-switch"]),
    ):
        error = _read(capsys, *options, name, first, name, last, "--strict", code=1, archived=True)
        assert name in error and "incompatível" in error
    assert _read(capsys, *saved, *saved, "--strict", archived=True) == report


_ARCHIVE = ("--suite", "all", "--scenario", "alias-switch", "--scenario", "two-callers",
            "--budget-bytes", "2080", "--budget-bytes", "2400")


def test_archived_coordinates_reproduce_a_passing_and_a_failing_pair_without_rerunning(tmp_path, capsys):
    from anaconda_harness.experiment_data import fixture_repository

    path = tmp_path / "controls.json"
    args = [*_ARCHIVE, "--count-tokens", "--breakdown", "--strict"]
    ordinary = json.loads(_read(capsys, *args, code=3))
    with patch("anaconda_harness.experiment_purple.fixture_repository", wraps=fixture_repository) as create:
        text = _read(capsys, *args, "--keep-evidence", code=3)
    assert create.call_count == 4
    path.write_text(text, encoding="utf-8")
    archive = json.loads(text)
    assert set(archive) == set(ordinary) | {"observations"}
    assert all(archive[k] == ordinary[k] for k in ordinary if k != "report_sha256")
    rows = archive["observations"]["controls"]
    assert list(rows) == ordinary["scenarios"]
    for pair in rows.values():
        for row in pair.values():
            assert set(row) == {"commit", "destinations", "previews"}
            assert set(row["previews"]["2080"]) == {"selected_lines", "prompt_bytes", "prompt_tokens"}
    saved = ["--from-report", str(path), "--report-sha256", archive["report_sha256"], "--strict"]
    assert _read(capsys, *saved, code=3, archived=True) == text
    for name, code in (("alias-switch", 0), ("two-callers", 3)):
        direct = ["--suite", "all", "--scenario", name, "--budget-bytes", "2080", "--budget-bytes", "2400",
                  "--count-tokens", "--breakdown", "--strict"]
        for mode in ("json", "compact", "text", "html"):
            expected = _read(capsys, *direct, "--format", mode, code=code)
            assert _read(capsys, *saved, "--inspect", name, "--format", mode, code=code, archived=True) == expected
    assert _read(capsys, "--repeat", str(path), "--strict", code=3) == text
    assert path.read_text(encoding="utf-8") == text


def test_inspection_compares_the_same_pair_in_two_pinned_archives(tmp_path, capsys):
    old = tmp_path / "old.json"
    new = tmp_path / "new.json"
    args = [*_ARCHIVE, "--breakdown", "--keep-evidence"]
    old.write_text(_read(capsys, *args), encoding="utf-8")
    new.write_text(_read(capsys, *args, "--scenario", "loop-shadow"), encoding="utf-8")
    prior = json.loads(old.read_text(encoding="utf-8"))
    stamp = json.loads(new.read_text(encoding="utf-8"))["report_sha256"]
    options = ["--from-report", str(new), "--report-sha256", stamp, "--inspect", "alias-switch",
               "--baseline", str(old), "--baseline-sha256", prior["report_sha256"], "--max-pair-byte-growth", "0"]
    checked = json.loads(_read(capsys, *options, "--strict", archived=True))
    assert checked["scenarios"] == ["alias-switch"]
    assert checked["comparison"]["baseline_sha256"] == prior["report_sha256"]
    assert not checked["comparison"]["pairs_exceeded"]
    assert checked["comparison"]["pair_cost_delta"]["prompt_2080"] == {"alias-switch": {"prompt_bytes": 0}}
    _read(capsys, *options, "--inspect", "loop-shadow", code=1, archived=True)
    _read(capsys, "--from-report", str(new), "--inspect", "loop-shadow", "--baseline", str(old),
          code=1, archived=True)


def test_inspection_validates_even_the_unselected_pair_for_each_input(tmp_path, capsys):
    path = tmp_path / "bad.json"
    good = tmp_path / "good.json"
    original = _read(capsys, *_ARCHIVE, "--keep-evidence")
    good.write_text(original, encoding="utf-8")
    for field, value in (("prompt_bytes", 1), ("selected_lines", {"shop/app.py": [1, 1]}),
                         ("selected_lines", {"shop/app.py": [999]}), ("caller", True)):
        data = json.loads(original)
        data["observations"]["controls"]["two-callers"]["positive"]["previews"]["2400"][field] = value
        _store(path, data)
        for args in (["--from-report", str(path), "--inspect", "alias-switch"], ["--repeat", str(path)],
                     ["--from-report", str(good), "--inspect", "alias-switch", "--baseline", str(path)],
                     [*_ARCHIVE, "--baseline", str(path)]):
            assert "Evidência" in _read(capsys, *args, code=1, archived=True)
    for key in ("negative", "positive"):
        data = json.loads(original)
        del data["observations"]["controls"]["two-callers"][key]
        _store(path, data)
        _read(capsys, "--from-report", str(path), "--inspect", "alias-switch", code=1, archived=True)


def test_inspection_rejects_catalog_drift_outside_the_recorded_lines(tmp_path, capsys):
    from dataclasses import replace
    from anaconda_harness.purple_scenarios import scenarios_for

    path = tmp_path / "archive.json"
    args = ["--scenario", "alias-switch", "--scenario", "loop-shadow", "--keep-evidence"]
    path.write_text(_read(capsys, *args), encoding="utf-8")
    cases = scenarios_for("core")
    changed = replace(cases["loop-shadow"], negative=cases["loop-shadow"].negative + "# new fixture\n")
    with patch.dict(cases, {"loop-shadow": changed}):
        for source in (["--from-report", str(path), "--inspect", "alias-switch"], ["--repeat", str(path)]):
            _read(capsys, *source, code=1, archived=True)


def test_inspection_requires_recorded_observations_and_an_existing_id(tmp_path, capsys):
    path = tmp_path / "saved.json"
    saved = ["--from-report", str(path)]
    path.write_text(_read(capsys, *_ARCHIVE), encoding="utf-8")
    assert "--keep-evidence" in _read(capsys, *saved, "--inspect", "alias-switch", code=1, archived=True)
    for options in (["--list", "--keep-evidence"], ["--list", "--inspect", "alias-switch"],
                    ["--inspect", "alias-switch"], ["--repeat", str(path), "--inspect", "alias-switch"],
                    [*saved, "--keep-evidence"], ["--keep-evidence", "--baseline", str(path)],
                    *(["--format", mode, "--keep-evidence"] for mode in ("compact", "text", "html"))):
        _read(capsys, *options, code=1, archived=True)
    single = _read(capsys, "--scenario", "alias-switch")
    assert _read(capsys, "--scenario", "alias-switch", "--keep-evidence") == single
    path.write_text(single, encoding="utf-8")
    assert _read(capsys, *saved, "--inspect", "alias-switch", archived=True) == single
    _read(capsys, *saved, "--inspect", "loop-shadow", code=1, archived=True)
    _read(capsys, *saved, "--inspect", "alias-switch", "--report-sha256", "0" * 64, code=1, archived=True)


def test_failed_subset_of_an_archive_verifies_the_recreated_fixture_commits(tmp_path, capsys):
    from anaconda_harness.experiment_data import fixture_repository

    path = tmp_path / "controls.json"
    path.write_text(_read(capsys, *_ARCHIVE, "--keep-evidence"), encoding="utf-8")
    args = ["--repeat", str(path), "--failed-only"]

    def changed_commit(repo, files, message):
        return fixture_repository(repo, files, message + " new input")

    with patch("anaconda_harness.experiment_purple.fixture_repository", side_effect=changed_commit):
        assert "entradas" in _read(capsys, *args, code=1)
    assert json.loads(_read(capsys, *args))["scenarios"] == ["two-callers"]


def test_archived_failures_can_be_read_and_compared_without_replaying_the_successes(tmp_path, capsys):
    from anaconda_harness.experiment_data import fixture_repository

    args = ["--suite", "all", "--scenario", "inline-label", "--scenario", "return-used", "--breakdown",
            "--budget-bytes", "2210", "--budget-bytes", "2400", "--keep-evidence", "--strict"]
    current = tmp_path / "current.json"
    prior = tmp_path / "before.json"
    direct = _read(capsys, *args, code=3)
    current.write_text(_read(capsys, *args, "--scenario", "alias-switch", code=3), encoding="utf-8")
    # Another failure exists only in the reference. It must not affect this subset or its costs.
    prior.write_text(_read(capsys, *args, "--scenario", "requested-label", code=3), encoding="utf-8")
    original = json.loads(current.read_bytes())
    baseline = json.loads(prior.read_bytes())
    assert set(original["replay"]) == {"inline-label", "return-used"}
    assert set(baseline["replay"]) == set(original["replay"]) | {"requested-label"}
    options = [str(current), "--report-sha256", original["report_sha256"], "--failed-only", "--strict"]
    comparison = ["--baseline", str(prior), "--baseline-sha256", baseline["report_sha256"],
                  "--max-pair-byte-growth", "0", "--max-byte-growth", "0"]
    focused = _read(capsys, "--from-report", *options, code=3, archived=True)
    assert focused == direct
    assert json.loads(focused)["inputs_sha256"] != original["inputs_sha256"]
    seen = _read(capsys, "--from-report", *options, *comparison, code=3, archived=True)
    with patch("anaconda_harness.experiment_purple.fixture_repository", wraps=fixture_repository) as create:
        assert _read(capsys, "--repeat", *options, *comparison, code=3) == seen
    assert create.call_count == 4
    compared = json.loads(seen)["comparison"]
    assert compared["baseline_sha256"] == baseline["report_sha256"]
    assert not compared["changes"] and not compared["exceeded"] and not compared["pairs_exceeded"]
    for costs in compared["pair_cost_delta"].values():
        assert costs == {name: {"prompt_bytes": 0} for name in original["replay"]}


def test_archived_failure_filter_requires_the_original_evidence_and_validates_unselected_pairs(tmp_path, capsys):
    good = tmp_path / "good.json"
    bad = tmp_path / "bad.json"
    text = _read(capsys, *_ARCHIVE, "--keep-evidence", "--count-tokens")
    good.write_text(text, encoding="utf-8")
    saved = ["--from-report", str(good), "--failed-only"]
    one = _read(capsys, "--from-report", str(good), "--inspect", "two-callers", archived=True)
    assert _read(capsys, *saved, archived=True) == one
    _read(capsys, *saved, "--inspect", "alias-switch", code=1, archived=True)
    corrupted = json.loads(text)
    del corrupted["observations"]["controls"]["alias-switch"]["positive"]
    _store(bad, corrupted)
    for action in ("--from-report", "--repeat"):
        error = _read(capsys, action, str(good), "--failed-only", "--baseline", str(bad), code=1, archived=True)
        assert "Evidência" in error
    _read(capsys, "--from-report", str(bad), "--failed-only", code=1, archived=True)
    aggregate = json.loads(text)
    del aggregate["observations"]
    _store(bad, aggregate)
    error = _read(capsys, "--from-report", str(bad), "--failed-only", code=1, archived=True)
    assert "--keep-evidence" in error
    error = _read(capsys, "--repeat", str(good), "--failed-only", "--baseline", str(bad), code=1, archived=True)
    assert "--keep-evidence" in error
