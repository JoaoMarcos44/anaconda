"""A reviewed patch must exercise each requested case in a complete pytest session."""
import json
import sys

import pytest

from anaconda_harness import implementation, patch_kind, sandbox_git
from anaconda_harness.experiment_data import fixture_repository


_CHANGE = """diff --git a/calc.py b/calc.py
--- a/calc.py
+++ b/calc.py
@@ -1 +1 @@
-VALUE = 1
+VALUE = 2
"""
_NEW = "tests/test_new.py"
_RED = "from calc import VALUE\n\ndef test_value():\n    assert VALUE == 2\n"
_OK = "def test_ok():\n    assert 2 + 2 == 4\n"
_SKIP = "import pytest\n\ndef test_skip():\n    pytest.skip('not run')\n"
_UNPROVEN = sandbox_git.UNPROVEN_CODE


def _addition(path, source):
    lines = source.splitlines()
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines))


def _review(folder, source=None, *, tests=(), existing=None, change=_CHANGE, kind=patch_kind.CHANGE):
    repo = folder / "repo"
    fixture_repository(repo, {"calc.py": "VALUE = 1\n", "tests/__init__.py": "", **(existing or {})}, "Base")
    added = {_NEW: source} if isinstance(source, str) else source or {}
    diff = change + "".join(_addition(path, contents) for path, contents in added.items())
    reasons, checks = implementation._verify_in_worktree(
        repo, implementation._head(repo), tests, diff, list(added), kind=kind)
    # The comparison of test identities is local to a review. No extra field in the stored receipts.
    assert set(checks) <= {"testes_base", "testes"}
    for run in checks.values():
        assert set(run) == {"codigo", "saida", "comando", "tempo", "estourou_prazo"}
        assert run["estourou_prazo"] is False
    json.dumps(checks)
    return reasons, {name: run["codigo"] for name, run in checks.items()}


@pytest.mark.parametrize("abort", [
    "raise KeyboardInterrupt",
    "pytest.exit('stopped', returncode=2)",
    "pytest.exit('stopped', returncode=1)",
    "def test_abort():\n        raise KeyboardInterrupt",
    "def test_abort():\n        pytest.exit('stopped', returncode=1)",
    "def setup_module():\n        raise RuntimeError('fixture did not start')",
])
def test_a_halted_session_or_setup_error_is_not_red(tmp_path, abort):
    source = "import pytest\nfrom calc import VALUE\nif VALUE == 1:\n    " + abort + "\n" + _OK
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


@pytest.mark.parametrize("decoration", [
    "pytest.mark.skip(reason='no evidence')", "pytest.mark.xfail(reason='xpass')",
    "pytest.mark.xfail(reason='strict xpass', strict=True)",
])
def test_red_does_not_accept_an_incomplete_second_case(tmp_path, decoration):
    source = _RED + f"\nimport pytest\nif VALUE == 1:\n    @{decoration}\n    def test_other():\n        assert True\n"
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


@pytest.mark.parametrize("existing", [
    _SKIP, _OK + _SKIP, "", "import pytest\npytest.skip('module', allow_module_level=True)\n",
    _OK + "import pytest\n@pytest.mark.xfail\ndef test_expected():\n    assert False\n",
    _OK + "import pytest\n@pytest.mark.xfail\ndef test_unexpected():\n    assert True\n",
])
@pytest.mark.parametrize("source", [None, _RED], ids=["explicit", "explicit-and-new"])
def test_every_explicit_target_must_pass_even_alongside_another_success(tmp_path, existing, source):
    files = {"tests/test_old.py": existing, "tests/test_ok.py": _OK}
    reasons, codes = _review(tmp_path, source, tests=tuple(files), existing=files)
    expected = {"testes_base": 1} if source else {}
    assert codes == {**expected, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


def test_missing_new_module_is_a_real_collection_error(tmp_path):
    source = "from discount import percent\n\ndef test_percent():\n    assert percent(5) == 50\n"
    module = _addition("discount.py", "def percent(x):\n    return x * 10\n")
    reasons, codes = _review(tmp_path, source, change=module)
    assert (reasons, codes) == ([], {"testes_base": 2, "testes": 0})


@pytest.mark.parametrize("source", [
    "from calc import VALUE\nimport pytest\n"
    "@pytest.mark.parametrize('x', [2], ids=[str(VALUE)])\n"
    "def test_value(x):\n    assert VALUE == x\n",
    "from calc import VALUE\nif VALUE == 1:\n    def test_old():\n        assert VALUE == 2\n" + _OK,
    "from calc import VALUE\nif VALUE == 1:\n    def test_old():\n        assert VALUE == 2\n"
    "else:\n    def test_new():\n        assert VALUE == 2\n",
])
def test_green_cannot_replace_the_failing_case_even_at_equal_counts(tmp_path, source):
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": 1, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


def test_a_real_collection_error_never_excuses_a_changed_case_in_another_file(tmp_path):
    files = {_NEW: "from discount import rate\n\ndef test_rate():\n    assert rate == 3\n",
             "tests/test_more.py": "from calc import VALUE\nif VALUE == 1:\n    def test_old():\n        assert False\n" + _OK}
    reasons, codes = _review(tmp_path, files, change=_CHANGE + _addition("discount.py", "rate = 3\n"))
    assert codes == {"testes_base": 2, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


@pytest.mark.parametrize("source, base_code", [
    (_RED, 1),
    ("from calc import VALUE\nif VALUE == 1:\n    raise ImportError('broken')\n" + _OK, 2),
    ("from calc import VALUE\nimport pytest\n@pytest.mark.skipif(VALUE == 1, reason='abstain')\n" + _OK, _UNPROVEN),
])
def test_a_refactor_requires_a_proven_green_base(tmp_path, source, base_code):
    reasons, codes = _review(tmp_path, source, kind=patch_kind.SAME)
    assert codes == {"testes_base": base_code}
    assert len(reasons) == 1 and "base" in reasons[0] and "GREEN" in reasons[0]


@pytest.mark.parametrize("code, accepted", [(1, False), (2, False), (False, False), (0, True)])
def test_a_refactor_allows_repair_only_after_a_green_base(code, accepted):
    record = {"pedido": patch_kind.SAME,
              "testes_base": {"codigo": code, "estourou_prazo": False},
              "testes": {"codigo": 1, "estourou_prazo": False}}
    assert implementation.failed_on_base_and_candidate(record) is accepted


@pytest.mark.parametrize("source, kind, expected", [
    (_OK, patch_kind.TESTS, {"testes": 0}),
    (_OK, patch_kind.SAME, {"testes_base": 0, "testes": 0}),
    (_RED, patch_kind.CHANGE, {"testes_base": 1, "testes": 0}),
    ("from calc import VALUE\nimport pytest\n@pytest.mark.parametrize('x', [1, 2][::1 if VALUE == 1 else -1])\n"
     "def test_order(x):\n    assert VALUE >= x\n", patch_kind.CHANGE, {"testes_base": 1, "testes": 0}),
])
def test_complete_review_preserves_normal_results_and_collection_reordering(tmp_path, source, kind, expected):
    reasons, codes = _review(tmp_path, source, change="" if kind == patch_kind.TESTS else _CHANGE, kind=kind)
    assert (reasons, codes) == ([], expected)


def _run(folder, *targets, required):
    result = sandbox_git.execute_reviewed(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets],
        folder, 60, must_pass=required)
    assert result.timed_out is False
    return result.code


@pytest.mark.parametrize("required, expected", [
    ("tests", 0), ("tests/", 0), ("tests/test_calc.py", 0),
    ("tests/test_calc.py::TestCalc", 0), ("tests/test_calc.py::TestCalc::test_pair", 0),
    ("tests/test_calc.py::TestCalc::test_pair[one]", 0),
    ("tests/test_calc.py::TestCalc::test_pair[two]", _UNPROVEN),
    ("tests/test_calc.py::TestCalc::test_p", _UNPROVEN),
    ("tests/test_calc.py::TestCa", _UNPROVEN), ("test", _UNPROVEN),
])
def test_a_required_path_can_be_a_directory_class_method_or_exact_parameter(tmp_path, required, expected):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_calc.py").write_text(
        "import pytest\nclass TestCalc:\n    @pytest.mark.parametrize('x', [1,2], ids=['one','two'])\n"
        "    def test_pair(self, x):\n        assert x > 0\n", encoding="utf-8")
    assert _run(tmp_path, "tests/test_calc.py::TestCalc::test_pair[one]", required=(required,)) == expected


@pytest.mark.parametrize("second", [
    _SKIP, "import pytest\npytest.skip('module', allow_module_level=True)\n",
    "def test_other():\n    assert 4 == 4\n",
])
def test_explicit_directory_rejects_a_skipped_module_or_deselected_case(tmp_path, second):
    files = {"tests/test_good.py": _OK, "tests/test_other.py": second}
    if "test_other" in second:
        files["pytest.ini"] = "[pytest]\naddopts = -k test_ok\n"
    reasons, codes = _review(tmp_path, tests=("tests",), existing=files)
    assert codes == {"testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


def test_only_the_requested_parameter_must_pass(tmp_path):
    files = {"tests/test_calc.py": "import pytest\n@pytest.mark.parametrize('x', [1,2], ids=['one','two'])\n"
                                  "def test_pair(x):\n    if x == 2:\n        pytest.skip('two')\n    assert x == 1\n"}
    selector = "tests/test_calc.py::test_pair[one]"
    reasons, codes = _review(tmp_path, tests=(selector,), existing=files)
    assert (reasons, codes) == ([], {"testes": 0})


def test_no_tests_collected_keeps_the_pytest_exit_code(tmp_path):
    reasons, codes = _review(tmp_path, "# no cases\n")
    assert codes == {"testes_base": 5}
    assert len(reasons) == 1 and "RED" in reasons[0]


@pytest.mark.parametrize("code", [1, 2])
def test_session_stop_in_existing_project_hook_is_not_a_test_failure(tmp_path, code):
    existing = {"tests/conftest.py": "import pytest\nfrom calc import VALUE\n"
                                    "def pytest_collection_modifyitems(items):\n    if VALUE == 1:\n"
                                    f"        pytest.exit('collection stopped', returncode={code})\n"}
    reasons, codes = _review(tmp_path, _OK, existing=existing)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


def test_session_stop_after_collection_error_still_invalidates_red(tmp_path):
    files = {_NEW: "from discount import rate\ndef test_rate():\n    assert rate == 3\n",
             "tests/test_other.py": "from calc import VALUE\nif VALUE == 1:\n    raise KeyboardInterrupt\n" + _OK}
    reasons, codes = _review(tmp_path, files, change=_CHANGE + _addition("discount.py", "rate = 3\n"))
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


@pytest.mark.parametrize("extra", [
    "def pytest_runtest_teardown(item):\n    raise RuntimeError('teardown failed')\n",
    "def pytest_runtest_teardown(item):\n    import pytest\n    pytest.exit('aborted', returncode=0)\n",
    "def pytest_collection_modifyitems(items):\n    items.pop()\n",
])
def test_session_changing_exit_status_cannot_cover_incomplete_required_tests(tmp_path, extra):
    existing = {"tests/test_old.py": _OK + "def test_another():\n    assert True\n",
                "tests/conftest.py": extra + "def pytest_sessionfinish(session):\n    session.exitstatus = 0\n"}
    reasons, codes = _review(tmp_path, tests=("tests/test_old.py",), existing=existing)
    assert codes == {"testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


@pytest.mark.parametrize("option", ["-k test_value", "-x"])
def test_session_selecting_only_the_first_failing_case_cannot_prove_red(tmp_path, option):
    existing = {"pytest.ini": f"[pytest]\naddopts = {option}\n"}
    reasons, codes = _review(tmp_path, _RED + _OK, existing=existing)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


def test_session_with_overlapping_directory_and_new_target_still_proves_complete_cases(tmp_path):
    reasons, codes = _review(tmp_path, _RED + _OK, tests=("tests",), existing={"tests/test_old.py": _OK})
    assert (reasons, codes) == ([], {"testes_base": 1, "testes": 0})


def test_session_with_named_new_selector_must_run_the_rest_of_the_new_file(tmp_path):
    reasons, codes = _review(tmp_path, _RED + _OK, tests=(_NEW + "::test_value",))
    assert (reasons, codes) == ([], {"testes_base": 1, "testes": 0})


def test_session_with_only_a_selected_case_allows_unrequired_sibling_skip(tmp_path):
    (tmp_path / "test_cases.py").write_text(_OK + _SKIP, encoding="utf-8")
    assert _run(tmp_path, "test_cases.py", required=("test_cases.py::test_ok",)) == 0


def test_session_with_all_parameters_required_rejects_a_deselected_one(tmp_path):
    (tmp_path / "test_cases.py").write_text(
        "import pytest\n@pytest.mark.parametrize('x',[1,2],ids=['one','two'])\n"
        "def test_cases(x):\n    assert x > 0\n", encoding="utf-8")
    assert _run(tmp_path, "test_cases.py", "-k", "one", required=("test_cases.py::test_cases",)) == _UNPROVEN

@pytest.mark.parametrize("abort", ["pytest.exit('stop', returncode=1)", "pytest.xfail('not collected')"])
def test_receipt_rejects_control_exceptions_wrapped_as_collection_failures(tmp_path, abort):
    existing = {"tests/support.py": f"import pytest\nfrom calc import VALUE\nif VALUE == 1:\n    {abort}\n"}
    reasons, codes = _review(tmp_path, "import tests.support\n" + _OK, existing=existing)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


def test_receipt_rejects_a_system_exit_caught_by_pytest_as_a_test_failure(tmp_path):
    source = "from calc import VALUE\ndef test_value():\n    if VALUE == 1:\n        raise SystemExit(1)\n    assert VALUE == 2\n"
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


@pytest.mark.parametrize("corruption", [None, b"", bytes(32), b"x" * 31, b"x" * 33])
def test_receipt_is_binary_bounded_ephemeral_and_independent_of_stdout(tmp_path, monkeypatch, corruption):
    name = "test_evidence.py"
    marker = "synthetic_parameter_0123456789"
    (tmp_path / name).write_text(
        f"import pytest\n@pytest.mark.parametrize('x',[1],ids=['{marker}'])\n"
        "def test_value(x):\n    print('Z' * 80000)\n    assert x == 1\n", encoding="utf-8")
    launch = sandbox_git._execute_isolated
    evidence = []

    def check(*args, **kwargs):
        result = launch(*args, **kwargs)
        path, = [p for p in tmp_path.iterdir() if p.is_file() and p.name != name]
        data = path.read_bytes()
        assert len(data) == 32 and marker.encode() not in data
        evidence.append(path)
        if corruption is not None:
            path.write_bytes(corruption)
        return result

    monkeypatch.setattr(sandbox_git, "_execute_isolated", check)
    result = sandbox_git.execute_reviewed(
        [sys.executable, "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider", name],
        tmp_path, 60, must_pass=(name,), case_files=(name,))
    assert result.code == (0 if corruption is None else _UNPROVEN)
    assert not result.timed_out and "saída truncada" in result.output
    assert len(evidence) == 1 and not evidence[0].exists()


def test_receipt_is_only_available_for_bounded_required_files(tmp_path):
    command = [sys.executable, "-m", "pytest"]
    with pytest.raises(ValueError, match="case_files"):
        sandbox_git.execute_reviewed(command, tmp_path, 60, must_pass=("test_a.py",), case_files=("test_b.py",))
    large = tuple(f"test_{index}.py" for index in range(1000))
    with pytest.raises(ValueError, match="case_files"):
        sandbox_git.execute_reviewed(command, tmp_path, 60, must_pass=large, case_files=large)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("when", ["base", "candidate"])
def test_session_finish_must_return_even_if_the_interruption_repeats_the_real_exit_code(tmp_path, when):
    value = 1 if when == "base" else 2
    existing = {"tests/conftest.py": "from calc import VALUE\nimport pytest\n"
                                    "def pytest_sessionfinish(session, exitstatus):\n"
                                    f"    if VALUE == {value}:\n        pytest.exit('incomplete', returncode=exitstatus)\n"}
    reasons, codes = _review(tmp_path, _RED, existing=existing)
    expected = {"testes_base": _UNPROVEN} if when == "base" else {"testes_base": 1, "testes": _UNPROVEN}
    assert codes == expected
    assert len(reasons) == 1 and ("RED" if when == "base" else "GREEN") in reasons[0]


def test_session_finish_abort_cannot_seal_or_apply_an_unverified_patch(tmp_path, monkeypatch):
    repo, data = tmp_path / "repo", tmp_path / "data"
    hook = ("from calc import VALUE\nimport pytest\ndef pytest_sessionfinish(session):\n"
            "    if VALUE == 2:\n        pytest.exit('unfinished', returncode=0)\n")
    files = {"calc.py": "VALUE = 1\n", "tests/__init__.py": "", "tests/conftest.py": hook}
    commit = fixture_repository(repo, files, "Base")
    prepared = implementation.prepare(repo, ".", data, "corrija o valor em calc.py", target_paths=("calc.py",))
    text = json.dumps({"justificativa": "Corrige o valor", "arquivos_tocados": ["calc.py", _NEW],
                       "testes_novos": [_NEW], "riscos": [], "patch": _CHANGE + _addition(_NEW, _RED)})
    monkeypatch.setattr(implementation, "send", lambda *args, **kwargs: implementation.Reply(text, {}, {}))
    result = implementation.implement(prepared, provider="codex", model="fixture", blue=False, data_dir=data)
    assert result.state == "VALIDADO", result.reasons
    reasons, checks = implementation.verify_after_review(data, repo, result.patch_id, test_only=True)
    assert checks["testes_base"]["codigo"] == 1 and checks["testes"]["codigo"] == _UNPROVEN
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]
    record = implementation.patch_record(data, result.patch_id)
    assert record["estado"] == "REJEITADO" and record["motivo"] == reasons[0]
    assert "ultima_verificacao" not in record["desfechos"] and "_cases" not in record["desfechos"]
    assert not implementation.failed_on_base_and_candidate(record["desfechos"])
    with pytest.raises(ValueError, match="foi rejeitado"):
        implementation.apply(data, repo, result.patch_id)
    assert implementation._head(repo) == commit and not (repo / _NEW).exists()
    assert (repo / "calc.py").read_text(encoding="utf-8") == files["calc.py"]


@pytest.mark.parametrize("kind, assertion, base_code", [
    (patch_kind.CHANGE, "VALUE == 2", 1), (patch_kind.SAME, "VALUE > 0", 0),
])
def test_changing_the_collected_name_alone_cannot_prove_the_same_case(tmp_path, kind, assertion, base_code):
    collector = (
        "import pytest\nfrom calc import VALUE\n"
        "@pytest.hookimpl(tryfirst=True)\n"
        "def pytest_pycollect_makeitem(collector, name, obj):\n"
        "    if name == 'test_case':\n"
        "        return pytest.Function.from_parent(collector, name='test_case_' + str(VALUE), callobj=obj)\n")
    source = f"from calc import VALUE\ndef test_case():\n    assert {assertion}\n"
    reasons, codes = _review(tmp_path, source, existing={"tests/conftest.py": collector}, kind=kind)
    assert codes == {"testes_base": base_code, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


@pytest.mark.parametrize("phase, source", [
    ("call", "def test_value():\n    assert 4 == 5\n"),
    ("call", _SKIP),
    ("setup", _OK + "def setup_module():\n    raise RuntimeError('setup')\n"),
    ("teardown", _OK + "def teardown_module():\n    raise RuntimeError('teardown')\n"),
])
def test_a_report_rewritten_to_pass_cannot_hide_the_original_exception(tmp_path, phase, source):
    hook = ("import pytest\n@pytest.hookimpl(wrapper=True)\n"
            "def pytest_runtest_makereport(item, call):\n    report = yield\n"
            f"    if call.when == '{phase}':\n        report.outcome = 'passed'\n    return report\n")
    existing = {"tests/conftest.py": hook, "tests/test_old.py": source}
    reasons, codes = _review(tmp_path, existing=existing, tests=("tests/test_old.py",))
    assert codes == {"testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]

@pytest.mark.parametrize("mode", ["--collect-only", "--setup-only", "--setup-plan"])
def test_collection_or_fixture_planning_cannot_count_as_executing_a_requested_test(tmp_path, mode):
    target = "tests/test_existing.py"
    files = {target: _OK, "pytest.ini": f"[pytest]\naddopts = {mode}\n"}
    reasons, codes = _review(tmp_path, existing=files, tests=(target,))
    # Collecting or inspecting fixtures does not prove a generic suite passed either.
    assert _run(tmp_path / "repo", target, required=()) == _UNPROVEN
    assert codes == {"testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]

def test_unittest_failure_received_during_reporting_is_real_red(tmp_path):
    source = ("import unittest\nfrom calc import VALUE\nclass TestValue(unittest.TestCase):\n"
              "    def test_value(self):\n        self.assertEqual(VALUE, 2)\n")
    reasons, codes = _review(tmp_path, source)
    assert (reasons, codes) == ([], {"testes_base": 1, "testes": 0})


@pytest.mark.parametrize("marker", [
    "    if VALUE == 1:\n        test_value = unittest.expectedFailure(test_value)\n",
    "if VALUE == 1:\n    TestValue = unittest.expectedFailure(TestValue)\n",
])
def test_unittest_unexpected_success_is_not_a_genuine_failure(tmp_path, marker):
    source = ("import unittest\nfrom calc import VALUE\nclass TestValue(unittest.TestCase):\n"
              "    def test_value(self):\n        self.assertIn(VALUE, (1, 2))\n" + marker)
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]

_OUTER = "import pytest\nfrom calc import VALUE\n@pytest.hookimpl(wrapper=True, tryfirst=True)\n"


@pytest.mark.parametrize("body", [
    "def pytest_sessionfinish(session, exitstatus):\n    result = yield\n    pytest.exit('late', returncode=0)\n",
    "def pytest_runtest_makereport(item, call):\n    report = yield\n"
    "    if call.when == 'call':\n        report.outcome = 'passed'\n    return report\n",
    "def pytest_runtest_makereport(item, call):\n    call.excinfo = None\n    return (yield)\n",
])
def test_outer_project_hook_cannot_report_success_after_the_inner_hooks_return(tmp_path, body):
    target = "tests/test_old.py"
    source = _OK if "sessionfinish" in body else "def test_old():\n    assert 3 == 4\n"
    existing = {"tests/conftest.py": _OUTER + body, target: source}
    reasons, codes = _review(tmp_path, existing=existing, tests=(target,))
    assert codes == {"testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


@pytest.mark.parametrize("body, source", [
    ("def pytest_sessionfinish(session, exitstatus):\n    result = yield\n"
     "    if VALUE == 1:\n        pytest.exit('late', returncode=exitstatus)\n    return result\n", _RED),
    ("def pytest_runtest_makereport(item, call):\n    report = yield\n"
     "    if VALUE == 1 and call.when == 'call':\n        report.outcome = 'failed'\n"
     "        report.longrepr = 'no exception'\n    return report\n", _OK),
])
def test_outer_project_hook_cannot_create_a_false_red(tmp_path, body, source):
    reasons, codes = _review(tmp_path, source, existing={"tests/conftest.py": _OUTER + body})
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "sem RED" in reasons[0]


def test_outer_project_hook_can_return_the_real_reports_without_changing_them(tmp_path):
    hooks = (_OUTER + "def pytest_runtest_makereport(item, call):\n    return (yield)\n"
             "@pytest.hookimpl(wrapper=True, tryfirst=True)\n"
             "def pytest_sessionfinish(session, exitstatus):\n    return (yield)\n")
    reasons, codes = _review(tmp_path, _RED, existing={"tests/conftest.py": hooks})
    assert (reasons, codes) == ([], {"testes_base": 1, "testes": 0})


def test_unittest_subtest_failure_is_real_red(tmp_path):
    source = ("from calc import VALUE\nimport unittest\nclass TestValue(unittest.TestCase):\n"
              "    def test_value(self):\n        with self.subTest(kind='entry'):\n            self.assertEqual(VALUE, 2)\n")
    reasons, codes = _review(tmp_path, source)
    assert (reasons, codes) == ([], {"testes_base": 1, "testes": 0})


def test_native_subtest_failure_is_real_red_but_an_unavailable_fixture_is_not(tmp_path):
    source = "from calc import VALUE\ndef test_value(subtests):\n    with subtests.test(kind='entry'):\n        assert VALUE == 2\n"
    reasons, codes = _review(tmp_path, source)
    if pytest.version_tuple[0] >= 9:
        assert (reasons, codes) == ([], {"testes_base": 1, "testes": 0})
    else:
        # The reviewed runner disables external plugin autoload. pytest 8 has no built-in subtests.
        assert codes == {"testes_base": _UNPROVEN}
        assert len(reasons) == 1 and "sem RED" in reasons[0]
