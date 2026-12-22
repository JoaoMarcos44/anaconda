"""Strict comparison of assertion sites and call outcome evidence."""
import json
import os
from pathlib import Path
import re
import runpy
import stat
from types import SimpleNamespace

import pytest

from tests.benchmark_support import CANDIDATE, FAILED, PASSED, REFERENCE, compare, main, output, receipt
from tests.benchmark_support import oracle as oracle, real_pytest_run as real_pytest_run


def test_strict_comparison_requires_phase_evidence_for_both_arms(tmp_path, oracle, capsys):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle)
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
                 "--require-phase-evidence", str(left), str(right)]) == 2
    assert "fase" in capsys.readouterr().err


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("shared_assertion_40", "shared_exception", 2),
    ("shared_assertion_40", "shared_assertion_41", 0),
    ("shared_pass", "shared_exception", 1),
])
def test_strict_comparison_distinguishes_shared_call_failures(real_pytest_run, capsys, before, after, expected):
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode=before)
    right, new, _ = run("candidate", CANDIDATE, mode=after)
    module = real_pytest_run["module"].name
    target = f"{module}::test_parametrizado[alvo]"
    required = f"{module}::test_sentinela"
    assert old["outcomes"][required] == "failed" and new["outcomes"][required] == "passed"
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", "--require-distinct-revisions", "--require-resolved", required,
                 str(left), str(right)]) == expected
    result = output(capsys)
    assert result["resolved_failures"] == [required]
    assert result["new_failures"] == ([target] if expected == 1 else [])
    assert result["unconfirmed_call_failures"] == ([target] if expected == 2 else [])
    assert "private synthetic exception message" not in json.dumps(result)
    assert "private assertion message" not in json.dumps(result)
    assert "private synthetic exception message" not in json.dumps(new)
    assert "private assertion message" not in json.dumps(old)


def test_strict_comparison_cannot_confirm_custom_shared_exceptions(real_pytest_run, capsys):
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode="shared_custom_exception")
    right, new, _ = run("candidate", CANDIDATE, mode="shared_custom_exception")
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", str(left), str(right)]) == 2
    result = output(capsys)
    assert result["unconfirmed_call_failures"] == [target]
    for payload in (old, new, result):
        assert "PrivateSyntheticException" not in json.dumps(payload)
        assert "private synthetic exception message" not in json.dumps(payload)


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("site_total", "site_currency", 2),
    ("site_total", "site_total_41", 0),
    ("site_pass", "site_currency", 1),
])
def test_strict_shared_assertion_must_identify_the_same_site(real_pytest_run, capsys, before, after, expected):
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode=before)
    right, new, _ = run("candidate", CANDIDATE, mode=after)
    module = real_pytest_run["module"].name
    target = module + "::test_parametrizado[alvo]"
    required = module + "::test_sentinela"
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", "--require-distinct-revisions", "--require-resolved", required,
                 str(left), str(right)]) == expected
    result = output(capsys)
    assert result["resolved_failures"] == [required]
    assert result["new_failures"] == ([target] if expected == 1 else [])
    assert result["unconfirmed_call_failures"] == ([target] if expected == 2 else [])
    for payload in (old, new, result):
        text = json.dumps(payload)
        assert "private currency assertion" not in text
        assert "private total assertion" not in text


@pytest.mark.parametrize("missing", ["reference", "candidate", "both"])
@pytest.mark.parametrize("regression", [False, True])
def test_strict_shared_assertions_require_site_evidence_but_normal_accepts_legacy(
    tmp_path, oracle, capsys, missing, regression,
):
    passing = {"setup": "passed", "call": "passed", "teardown": "passed"}
    failing = {"setup": "passed", "call": "failed", "teardown": "passed"}
    old_details = {"phase_outcomes": {FAILED: failing, PASSED: passing}, "call_failure_kinds": {FAILED: "assertion"}}
    new_details = {"phase_outcomes": {FAILED: failing, PASSED: failing if regression else passing},
                   "call_failure_kinds": {FAILED: "assertion", **({PASSED: "assertion"} if regression else {})}}
    if missing == "candidate":
        old_details["assertion_site_digests"] = {FAILED: "a" * 64}
    if missing == "reference":
        new_details["assertion_site_digests"] = {FAILED: "a" * 64, **({PASSED: "b" * 64} if regression else {})}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed", PASSED: "passed"},
                   sidecar_overrides=old_details)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle,
                    outcomes={FAILED: "failed", PASSED: "failed" if regression else "passed"},
                    sidecar_overrides=new_details)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == (1 if regression else 0)
    output(capsys)
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
                 "--require-phase-evidence", str(left), str(right)]) == (1 if regression else 2)
    assert output(capsys)["unconfirmed_call_failures"] == [FAILED]


@pytest.mark.parametrize("sites", [None, {}, {FAILED: "raw source"}, {FAILED: False},
                                   {FAILED: "a" * 64, PASSED: "b" * 64}])
def test_rejects_malformed_assertion_site_digests(tmp_path, oracle, sites):
    phases = {FAILED: {"setup": "passed", "call": "failed", "teardown": "passed"}}
    base = {"phase_outcomes": phases, "call_failure_kinds": {FAILED: "assertion"}}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed"}, sidecar_overrides=base)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes={FAILED: "failed"},
                    sidecar_overrides={**base, "assertion_site_digests": sites})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_assertion_site_fingerprint_ignores_blank_lines_but_not_changed_structure(tmp_path):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = tmp_path.resolve()
    source = root / "example.py"
    cache = {}
    source.write_text("def check():\n    assert amount_a == 50\n", encoding="utf-8")
    original = fingerprint(root, str(source), 2, cache)
    assert re.fullmatch(r"[a-f0-9]{64}", original)
    source.write_text("\n\ndef check():\n\n    assert amount_a == 50\n", encoding="utf-8")
    assert fingerprint(root, str(source), 5, cache) == original
    source.write_text("def check():\n    assert amount_a == 50\n", encoding="utf-8")
    observed = source.stat()
    source.write_text("def check():\n    assert amount_b == 50\n", encoding="utf-8")
    os.utime(source, ns=(observed.st_atime_ns, observed.st_mtime_ns))
    assert fingerprint(root, str(source), 2, cache) != original
    other = root / "different.py"
    other.write_bytes(source.read_bytes())
    assert fingerprint(root, str(other), 2, cache) != fingerprint(root, str(source), 2, cache)


def test_assertion_site_fingerprint_rejects_ambiguous_or_unavailable_source(tmp_path, monkeypatch):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = (tmp_path / "root").resolve()
    root.mkdir()
    source = root / "example.py"
    outside = tmp_path / "outside.py"
    outside.write_text("assert value\n", encoding="utf-8")
    cache = {}
    original_open = os.open

    def confined_open(path, *args, **kwargs):
        assert Path(path).resolve().is_relative_to(root)
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", confined_open)
        assert fingerprint(root, str(outside), 1, cache) is None
        assert fingerprint(root, "../outside.py", 1, cache) is None
        assert fingerprint(root, "<string>", 1, cache) is None
        link = root / "external.py"
        try:
            link.symlink_to(outside)
        except OSError:
            pass
        else:
            assert fingerprint(root, str(link), 1, cache) is None
        source.write_text("assert one; assert two\n", encoding="utf-8")
        assert fingerprint(root, str(source), 1, cache) is None
        source.write_text("raise AssertionError(); assert other\n", encoding="utf-8")
        assert fingerprint(root, str(source), 1, cache) is None
        source.write_text("this is not valid Python !\n", encoding="utf-8")
        assert fingerprint(root, str(source), 1, cache) is None
        source.write_bytes(b" " * (256 * 1024 + 1))
        assert fingerprint(root, str(source), 1, cache) is None


@pytest.mark.parametrize(("file_mode", "size"), [(stat.S_IFIFO, 1), (stat.S_IFREG, 256 * 1024 + 1)])
def test_assertion_site_rejects_special_or_oversized_file_before_open(tmp_path, monkeypatch, file_mode, size):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = tmp_path.resolve()
    source = root / "example.py"
    source.write_text("assert value\n", encoding="utf-8")
    original_stat = Path.stat

    def simulated_stat(path, *args, **kwargs):
        if path == source:
            return SimpleNamespace(st_mode=file_mode, st_size=size)
        return original_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", simulated_stat)
        patch.setattr(os, "open", lambda *args, **kwargs: pytest.fail("unexpected special-file open"))
        assert fingerprint(root, str(source), 1, {}) is None


@pytest.mark.parametrize("case", ["regular", "not_regular", "too_large", "fstat_error", "fdopen_error", "read_error"])
def test_assertion_site_uses_safe_flags_and_closes_descriptor(tmp_path, monkeypatch, case):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = tmp_path.resolve()
    source = root / "example.py"
    source.write_text("assert value\n", encoding="utf-8")
    original_open, original_fstat, original_fdopen = os.open, os.fstat, os.fdopen
    opened = []
    simulated_nonblock = not hasattr(os, "O_NONBLOCK")
    nonblock_flag = getattr(os, "O_NONBLOCK", 1 << 29)

    def tracked_open(path, flags, *args, **kwargs):
        actual_flags = flags & ~nonblock_flag if simulated_nonblock else flags
        fd = original_open(path, actual_flags, *args, **kwargs)
        opened.append((fd, flags))
        return fd

    def simulated_fstat(fd):
        if opened and fd == opened[-1][0]:
            if case == "not_regular":
                return SimpleNamespace(st_mode=stat.S_IFIFO, st_size=0)
            if case == "too_large":
                return SimpleNamespace(st_mode=stat.S_IFREG, st_size=256 * 1024 + 1)
            if case == "fstat_error":
                raise OSError("synthetic fstat error")
        return original_fstat(fd)

    class FailedRead:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def read(self, size):
            raise OSError("synthetic read error")

    def simulated_fdopen(fd, *args, **kwargs):
        if case == "fdopen_error":
            raise OSError("synthetic fdopen error")
        stream = original_fdopen(fd, *args, **kwargs)
        return FailedRead(stream) if case == "read_error" else stream

    with monkeypatch.context() as patch:
        if simulated_nonblock:
            patch.setattr(os, "O_NONBLOCK", nonblock_flag, raising=False)
        patch.setattr(os, "open", tracked_open)
        patch.setattr(os, "fstat", simulated_fstat)
        patch.setattr(os, "fdopen", simulated_fdopen)
        result = fingerprint(root, str(source), 1, {})
    assert (result is not None) == (case == "regular")
    assert len(opened) == 1
    fd, flags = opened[0]
    assert flags & nonblock_flag == nonblock_flag
    assert flags & getattr(os, "O_BINARY", 0) == getattr(os, "O_BINARY", 0)
    assert flags & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)
    with pytest.raises(OSError):
        original_fstat(fd)


@pytest.mark.parametrize(("before", "after", "old_kind", "new_kind", "expected"), [
    ("pytest_subtest_only", "pytest_subtest_only", "subtests", "subtests", 0),
    ("pytest_subtest_only", "pytest_subtest_assertion", "subtests", "assertion", 2),
    ("pytest_subtest_only", "pytest_subtest_exception", "subtests", None, 2),
    ("pytest_subtest_assertion", "pytest_subtest_exception", "assertion", None, 2),
])
def test_strict_call_kinds_distinguish_subtest_aggregate_and_parent_exception(
    real_pytest_run, capsys, before, after, old_kind, new_kind, expected,
):
    if int(pytest.__version__.split(".", 1)[0]) < 9:
        pytest.skip("pytest 9 provides built-in subtests")
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode=before)
    right, new, _ = run("candidate", CANDIDATE, mode=after)
    target = real_pytest_run["module"].name + "::test_sentinela"
    assert old["call_failure_kinds"][target] == old_kind
    assert new["call_failure_kinds"][target] == new_kind
    assert old["subtest_outcomes"][target] == new["subtest_outcomes"][target] == ["failed"]
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", str(left), str(right)]) == expected
    result = output(capsys)
    assert result["unconfirmed_call_failures"] == ([target] if expected else [])
    for payload in (old, new, result):
        assert "private subtest message" not in json.dumps(payload)
        assert "private parent assertion" not in json.dumps(payload)
        assert "private parent exception" not in json.dumps(payload)


@pytest.mark.parametrize("missing", ["reference", "candidate", "both"])
@pytest.mark.parametrize("regression", [False, True])
def test_strict_shared_call_failures_require_evidence_but_normal_accepts_legacy(tmp_path, oracle, capsys,
                                                                                  missing, regression):
    passing = {"setup": "passed", "call": "passed", "teardown": "passed"}
    failing = {"setup": "passed", "call": "failed", "teardown": "passed"}
    old_details = {"phase_outcomes": {FAILED: failing, PASSED: passing}}
    new_details = {"phase_outcomes": {FAILED: failing, PASSED: failing if regression else passing}}
    if missing == "candidate":
        old_details["call_failure_kinds"] = {FAILED: "assertion"}
    if missing == "reference":
        new_details["call_failure_kinds"] = {FAILED: "assertion", **({PASSED: "assertion"} if regression else {})}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed", PASSED: "passed"},
                   sidecar_overrides=old_details)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle,
                    outcomes={FAILED: "failed", PASSED: "failed" if regression else "passed"},
                    sidecar_overrides=new_details)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == (1 if regression else 0)
    output(capsys)
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
                 "--require-phase-evidence", str(left), str(right)]) == (1 if regression else 2)
    assert output(capsys)["unconfirmed_call_failures"] == [FAILED]


@pytest.mark.parametrize("kinds", [None, {}, {FAILED: "private message"}, {FAILED: 1},
                                   {FAILED: "assertion", PASSED: "assertion"}, {FAILED: "subtests"}])
def test_rejects_malformed_call_failure_kinds(tmp_path, oracle, kinds):
    phases = {FAILED: {"setup": "passed", "call": "failed", "teardown": "passed"}}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed"},
                   sidecar_overrides={"phase_outcomes": phases})
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes={FAILED: "failed"},
                    sidecar_overrides={"phase_outcomes": phases, "call_failure_kinds": kinds})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2
