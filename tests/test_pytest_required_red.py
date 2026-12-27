"""Strict RSI RED requires a completed failure in a required pytest case."""
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import sandbox_git


FAIL = "def test_failure():\n    assert False\n"
PASS = "def test_success():\n    assert True\n"
BROKEN = "def test_broken(:\n"
PARAMETERS = (
    "import pytest\n"
    "@pytest.mark.parametrize('value', [0, 1], ids=['first', 'second'])\n"
    "def test_check(value):\n    assert value == 1\n"
)


def run(folder, files, *, required=("test_cases.py",), case_files=None, targets=None, flags=(), strict=True):
    for name, source in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
               *flags, *(targets if targets is not None else files)]
    options = {"must_pass": required, "case_files": required if case_files is None else case_files}
    if strict:
        options["require_red"] = True
    result = sandbox_git.execute_reviewed(command, folder, 60, **options)
    assert not result.timed_out
    return result


def test_required_call_failure_with_completed_cases_produces_receipts(tmp_path):
    marker = "synthetic_parameter_value_73"
    source = (
        "import pytest\n"
        f"@pytest.mark.parametrize('value', [(False, '{marker}'), (True, 'other')], ids=['first', 'second'])\n"
        "def test_check(value):\n    assert value[0]\n"
    )
    files = {"test_cases.py": source, "test_more.py": PASS}
    result = run(tmp_path, files, required=tuple(files), case_files=tuple(reversed(files)))
    assert result.code == 1
    assert len(result.cases) == 2
    assert all(type(receipt) is bytes and len(receipt) == 32 for receipt in result.cases)
    assert marker.encode() not in b"".join(result.cases)
    assert not list(tmp_path.glob(".anaconda-cases-*"))


def test_all_passing_required_cases_are_not_red(tmp_path):
    result = run(tmp_path, {"test_cases.py": PASS})
    assert result.code == sandbox_git.UNPROVEN_CODE


def test_failure_outside_required_cases_is_not_red(tmp_path):
    result = run(tmp_path, {"test_cases.py": PASS, "test_other.py": FAIL})
    assert result.code == sandbox_git.UNPROVEN_CODE


@pytest.mark.parametrize("continued", [False, True], ids=["collection-exit-2", "continued-exit-1"])
def test_any_collection_error_prevents_strict_red(tmp_path, continued):
    if continued:
        # The required call really fails, but an unrelated module also fails collection.
        files = {"test_cases.py": FAIL, "test_broken.py": BROKEN}
        result = run(tmp_path, files, flags=("--continue-on-collection-errors",))
    else:
        result = run(tmp_path, {"test_cases.py": BROKEN})
    assert result.code == sandbox_git.UNPROVEN_CODE


def test_collection_error_without_strict_red_keeps_legacy_code_and_receipt(tmp_path):
    result = run(tmp_path, {"test_cases.py": BROKEN}, strict=False)
    assert result.code == 2 and result.cases == (None,)


def test_explicit_false_keeps_legacy_collection_error(tmp_path):
    (tmp_path / "test_cases.py").write_text(BROKEN, encoding="utf-8")
    result = sandbox_git.execute_reviewed(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_cases.py"],
        tmp_path, 60, must_pass=("test_cases.py",), case_files=("test_cases.py",), require_red=False)
    assert (result.code, result.cases, result.timed_out) == (2, (None,), False)


@pytest.mark.parametrize("phase", ["setup", "teardown"])
def test_setup_or_teardown_failure_alone_does_not_prove_a_call_failure(tmp_path, phase):
    if phase == "setup":
        fixture = "    assert False\n"
    else:
        fixture = "    yield\n    assert False\n"
    source = "import pytest\n@pytest.fixture\ndef resource():\n" + fixture + "def test_check(resource):\n    pass\n"
    result = run(tmp_path, {"test_cases.py": source})
    assert result.code == sandbox_git.UNPROVEN_CODE


def test_skipped_required_case_invalidates_another_required_call_failure(tmp_path):
    source = FAIL + "\nimport pytest\n@pytest.mark.skip(reason='not executed')\ndef test_skipped():\n    pass\n"
    result = run(tmp_path, {"test_cases.py": source})
    assert result.code == sandbox_git.UNPROVEN_CODE


@pytest.mark.parametrize("flags", [("-x",), ("-k", "first")], ids=["stopped-early", "deselected"])
def test_every_required_parameter_must_finish_even_after_a_real_failure(tmp_path, flags):
    result = run(tmp_path, {"test_cases.py": PARAMETERS}, flags=flags)
    assert result.code == sandbox_git.UNPROVEN_CODE


def test_unverifiable_parameter_cannot_prove_red(tmp_path):
    source = (
        "import pytest\n"
        "class Opaque:\n    pass\n"
        "@pytest.mark.parametrize('value', [Opaque()], ids=['opaque'])\n"
        "def test_check(value):\n    assert False\n"
    )
    result = run(tmp_path, {"test_cases.py": source})
    assert result.code == sandbox_git.UNPROVEN_CODE


def test_strict_red_requires_receipts_for_actual_files(tmp_path):
    result = run(tmp_path, {"tests/test_cases.py": PARAMETERS}, required=("tests",), targets=("tests",))
    assert result.code == sandbox_git.UNPROVEN_CODE


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_require_red_requires_an_actual_boolean_before_launch(tmp_path, monkeypatch, value):
    launch = Mock(side_effect=AssertionError("unexpected process"))
    monkeypatch.setattr(sandbox_git, "_execute_isolated", launch)
    with pytest.raises(ValueError, match="require_red"):
        sandbox_git.execute_reviewed([sys.executable, "-m", "pytest"], tmp_path, 60, require_red=value)
    launch.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("command,required,cases", [
    ("other", ("test_a.py",), ("test_a.py",)),
    ("pytest", (), ()),
    ("pytest", ("test_a.py",), ()),
    ("pytest", (), ("test_a.py",)),
    ("pytest", ("test_a.py", "test_b.py"), ("test_a.py",)),
    ("pytest", ("test_a.py",), ("test_b.py",)),
    ("pytest", ("test_a.py::test_name",), ("test_a.py::test_name",)),
])
def test_strict_red_requires_pytest_and_equal_nonempty_targets_before_launch(
        tmp_path, monkeypatch, command, required, cases):
    launch = Mock(side_effect=AssertionError("unexpected process"))
    monkeypatch.setattr(sandbox_git, "_execute_isolated", launch)
    cmd = ([sys.executable, "-m", "pytest"] if command == "pytest" else [sys.executable, "-c", "pass"])
    with pytest.raises(ValueError, match="require_red"):
        sandbox_git.execute_reviewed(cmd, tmp_path, 60, must_pass=required, case_files=cases, require_red=True)
    launch.assert_not_called()
    assert not list(tmp_path.iterdir())
