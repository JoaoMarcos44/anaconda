"""Benchmark receipts, test oracles and isolated pytest runs for comparison tests."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import runpy
import sys

import pytest


main = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/compare_pytest.py"))["main"]
OLD, REFERENCE, CANDIDATE = "1" * 40, "2" * 40, "3" * 40
BASE_TEST = "tests/test_recibo.py"
NEW_TEST = "tests/test_historico.py"
FAILED = BASE_TEST + "::test_selecao"
PASSED = BASE_TEST + "::test_validacao"
EXTRA = BASE_TEST + "::test_extra"
NEW_ID = NEW_TEST + "::test_historico"
COLLECTOR_SHA = hashlib.sha256(b"independent collector fixture v1\n").hexdigest()
FILES = {
    BASE_TEST: hashlib.sha256(b"def test_selecao():\n    assert 1 == 1\n").hexdigest(),
    NEW_TEST: hashlib.sha256(b"def test_historico():\n    assert True\n").hexdigest(),
}
FAILURE_STATES = {"failed", "error", "xpassed_strict"}


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def make_oracle(folder, data=None):
    path = folder / "oracle.json"
    if data is None:
        data = {"version": 1, "collector_sha256": COLLECTOR_SHA, "files": FILES}
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode("utf-8"))
    return path


@pytest.fixture
def oracle(tmp_path):
    return make_oracle(tmp_path)


def pytest_summary(outcomes):
    counts = Counter("failed" if state == "xpassed_strict" else state for state in outcomes.values())
    parts = []
    for state in ("failed", "error", "passed", "skipped", "xfailed", "xpassed"):
        if counts[state]:
            label = "errors" if state == "error" and counts[state] != 1 else state
            parts.append(f"{counts[state]} {label}")
    return ", ".join(parts) + " in 0.42s"


def receipt(
    folder,
    name,
    commit,
    oracle_path,
    *,
    outcomes=None,
    tests=(BASE_TEST,),
    summary=None,
    prefix="",
    reported=None,
    marker="before",
    newline="\n",
    sidecar_overrides=None,
    drop_sidecar_fields=(),
    metadata_overrides=None,
    raw_sidecar=None,
):
    if outcomes is None:
        outcomes = {FAILED: "passed", PASSED: "passed", EXTRA: "passed"}
    outcomes = dict(outcomes)
    exit_code = int(any(state in FAILURE_STATES for state in outcomes.values()))
    sidecar = {
        "version": 1,
        "commit": commit,
        "oracle_sha256": sha256(oracle_path.read_bytes()),
        "collector_sha256": COLLECTOR_SHA,
        "files": dict(FILES),
        "collected": list(outcomes),
        "outcomes": outcomes,
        "parameter_digests": {},
        "complete": True,
        "exit_code": exit_code,
    }
    if sidecar_overrides:
        sidecar.update(sidecar_overrides)
    for field in drop_sidecar_fields:
        sidecar.pop(field)

    path = folder / (name + ".json")
    sidecar_raw = raw_sidecar if raw_sidecar is not None else (json.dumps(sidecar, indent=2) + "\n").encode("utf-8")
    path.with_suffix(".outcomes.json").write_bytes(sidecar_raw)
    marker_line = "ANACONDA_RSI_OUTCOMES_SHA256 " + sha256(sidecar_raw)
    if marker == "wrong":
        marker_line = "ANACONDA_RSI_OUTCOMES_SHA256 " + "0" * 64

    if reported is None:
        reported = [(nodeid, state) for nodeid, state in outcomes.items() if state in FAILURE_STATES]
    report_lines = []
    for nodeid, state in reported:
        if state == "error":
            report_lines.append(f"ERROR {nodeid} - RuntimeError: fixture")
        elif state == "xpassed_strict":
            report_lines.append(f"FAILED {nodeid} - [XPASS(strict)] fixture")
        else:
            report_lines.append(f"FAILED {nodeid} - AssertionError: fixture")

    if summary is None:
        summary = pytest_summary(outcomes)
    lines = []
    if prefix:
        lines.append(prefix)
    if marker in ("before", "wrong"):
        lines.append(marker_line)
    if report_lines:
        lines.append("======== short test summary info ========")
        lines.extend(report_lines)
    lines.append(summary)
    if marker == "after":
        lines.append(marker_line)
    log_raw = (newline.join(lines) + newline).encode("utf-8")
    path.with_suffix(".log").write_bytes(log_raw)
    metadata = {
        "tests": list(tests),
        "commit": commit,
        "exit_code": exit_code,
        "log_sha256": sha256(log_raw),
        "elapsed_s": 0.42,
        "summary": summary,
    }
    if metadata_overrides:
        metadata.update(metadata_overrides)
    path.write_bytes((json.dumps(metadata, indent=2) + "\n").encode("utf-8"))
    return path


def compare(left, left_sha, right, right_sha, oracle_path):
    return main([
        "--reference", left_sha, "--candidate", right_sha,
        "--oracle", str(oracle_path), str(left), str(right),
    ])


def output(capsys):
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def real_pytest_run(tmp_path, monkeypatch):
    """Build actual pytest evidence while keeping the oracle and test code fixed."""
    module = tmp_path / "test_rsi_live_contract.py"
    module.write_bytes(b'''import json
from pathlib import Path
import unittest

import pytest


def state():
    return json.loads((Path(__file__).parent / "synthetic_state.json").read_text(encoding="utf-8"))


@pytest.fixture
def lifecycle(request):
    mode = state()["mode"] if request.node.callspec.params["case"] == "alvo" else "pass"
    if mode == "setup_error":
        raise RuntimeError("synthetic setup error")
    if mode == "setup_skip":
        pytest.skip("synthetic setup skip")
    if mode == "setup_xfail":
        pytest.xfail("synthetic setup limitation")
    yield
    if mode in ("teardown_error", "fail_teardown_error", "skip_teardown_error"):
        raise RuntimeError("synthetic teardown error")
    if mode == "teardown_skip":
        pytest.skip("synthetic teardown skip")
    if mode == "teardown_xfail":
        pytest.xfail("synthetic teardown limitation")


@pytest.mark.parametrize("case", state()["cases"], ids=[pytest.HIDDEN_PARAM] if state()["hide_id"] else state()["ids"])
def test_parametrizado(case, lifecycle):
    if case != "alvo":
        return
    mode = state()["mode"]
    if mode in ("skip", "skip_teardown_error"):
        pytest.skip("synthetic skip")
    if mode == "shared_exception":
        raise RuntimeError("private synthetic exception message")
    if mode == "shared_custom_exception":
        class PrivateSyntheticException(RuntimeError):
            pass
        raise PrivateSyntheticException("private synthetic exception message")
    if mode in ("shared_assertion_40", "shared_assertion_41"):
        assert (40 if mode == "shared_assertion_40" else 41) == 50, "private assertion message"
    if mode in ("site_total", "site_total_41", "site_currency"):
        currency = "USD" if mode == "site_currency" else "BRL"
        total = 41 if mode == "site_total_41" else 40
        assert currency == "BRL", "private currency assertion"
        assert total == 50, "private total assertion"
    assert mode != "fail" and mode != "fail_teardown_error", "synthetic failure"


def test_sentinela(request):
    mode = state()["mode"]
    if mode.startswith("pytest_subtest_"):
        with request.getfixturevalue("subtests").test(label="stable"):
            assert False, "private subtest message"
        if mode == "pytest_subtest_assertion":
            raise AssertionError("private parent assertion")
        if mode == "pytest_subtest_exception":
            raise RuntimeError("private parent exception")
    assert mode not in ("strict_xpass_additional", "shared_assertion_40", "shared_pass", "site_total", "site_pass"), "independent assertion failure"


class TestPai(unittest.TestCase):
    def test_unittest(self):
        data = state()
        if data["prices"] is not None:
            expected = {"freight": 15, "discount": 4, "tax": 6, "insurance": 8}
            for name, amount in data["prices"]:
                label = name if data["distinct_prices"] else "price in cents"
                with self.subTest(label=label):
                    if amount is None:
                        self.skipTest("synthetic price unavailable")
                    self.assertEqual(amount, expected[name])
            return
        subtest = data["subtest"]
        if isinstance(subtest, str):
            subtest = {} if subtest == "absent" else {"etiqueta_estavel": subtest}
        rows = subtest.items() if isinstance(subtest, dict) else subtest
        for label, state_name in rows:
            with self.subTest(label=label):
                if state_name == "skip":
                    self.skipTest("synthetic skipped subtest")
                self.assertEqual(state_name, "pass")
        self.assertNotEqual(data["mode"], "unittest_call_failure")
''')
    ini = tmp_path / "pytest.ini"
    ini.write_bytes(b"[pytest]\n")
    collector_path = Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"
    manifest = {
        "version": 1,
        "collector_sha256": sha256(collector_path.read_bytes()),
        "files": {
            module.name: sha256(module.read_bytes()),
            ini.name: sha256(ini.read_bytes()),
        },
    }
    oracle = tmp_path / "real_oracle.json"
    oracle.write_bytes((json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
    original_oracle = oracle.read_bytes()
    state_file = tmp_path / "synthetic_state.json"

    def forget_test_module():
        for name, loaded in tuple(sys.modules.items()):
            module_file = getattr(loaded, "__dict__", {}).get("__file__")
            if (
                isinstance(module_file, str)
                and Path(module_file).name == module.name
                and Path(module_file).resolve() == module.resolve()
            ):
                sys.modules.pop(name, None)

    def run(name, commit, *, mode="pass", cases=("alvo", "outro"), ids=None, hide_id=False, subtest="absent", prices=None,
            distinct_prices=False, extra_args=(), plugins=()):
        state_file.write_bytes(json.dumps({
            "mode": mode, "cases": list(cases), "ids": ids, "hide_id": hide_id, "subtest": subtest,
            "prices": prices, "distinct_prices": distinct_prices,
        }).encode("utf-8"))
        spec = importlib.util.spec_from_file_location("_rsi_live_collector", collector_path)
        assert spec is not None and spec.loader is not None
        collector = importlib.util.module_from_spec(spec)
        stream = io.StringIO()
        record = tmp_path / (name + ".json")
        log = record.with_suffix(".log")
        pytest_log = tmp_path / (name + ".pytest-logging.log")
        sidecar = record.with_suffix(".outcomes.json")
        args = [
            str(module),
            "--rootdir", str(tmp_path),
            "--confcutdir", str(tmp_path),
            "-c", str(ini),
            "--log-file", str(pytest_log),
            "-p", "no:cacheprovider",
            "--import-mode=importlib",
            "--capture=sys",
            "-q",
            "-rfE",
            "--color=no",
            "--rsi-outcomes", str(sidecar),
            "--rsi-revision", commit,
            "--rsi-oracle", str(oracle),
            *extra_args,
        ]
        forget_test_module()
        current_test = os.environ.get("PYTEST_CURRENT_TEST")
        try:
            with monkeypatch.context() as env, redirect_stdout(stream), redirect_stderr(stream):
                env.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
                env.delenv("PYTEST_ADDOPTS", raising=False)
                env.delenv("PYTEST_PLUGINS", raising=False)
                if current_test is not None:
                    env.setenv("PYTEST_CURRENT_TEST", current_test)
                env.setitem(sys.modules, spec.name, collector)
                spec.loader.exec_module(collector)
                code = int(pytest.main(args, plugins=[collector, *plugins]))
        finally:
            forget_test_module()

        terminal = stream.getvalue()
        nonempty_lines = [line for line in terminal.splitlines() if line.strip()]
        assert nonempty_lines, terminal
        summary = nonempty_lines[-1]
        elapsed = re.search(r"\bin ([0-9.]+)s\b", summary)
        assert elapsed is not None
        sidecar_bytes = sidecar.read_bytes()
        marker = "ANACONDA_RSI_OUTCOMES_SHA256 " + sha256(sidecar_bytes)
        assert marker in terminal.splitlines()
        log_bytes = terminal.encode("utf-8")
        log.write_bytes(log_bytes)
        record.write_bytes((json.dumps({
            "tests": [module.name],
            "commit": commit,
            "exit_code": code,
            "log_sha256": sha256(log_bytes),
            "elapsed_s": float(elapsed.group(1)),
            "summary": summary,
        }, indent=2) + "\n").encode("utf-8"))
        assert oracle.read_bytes() == original_oracle
        return record, json.loads(sidecar_bytes), code

    return {"run": run, "oracle": oracle, "module": module}
