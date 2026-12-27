"""A helper may have no collected items. A failed or incomplete collection is not a helper."""
from io import BytesIO
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import sandbox_git


COMMAND = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
MODULE = "tests/check_contract.py"
SUPPORT = "tests/check_support.py"
DISCOVER = {"require_complete": True, "collect_suite": True, "discover_files": (SUPPORT, MODULE)}


def _collect(root, source):
    (root / "tests").mkdir(exist_ok=True)
    (root / "pytest.ini").write_text("[pytest]\npython_files = check_*.py\n", encoding="utf-8")
    (root / SUPPORT).write_text("def helper(): return 42\n", encoding="utf-8")
    (root / MODULE).write_text(source, encoding="utf-8")
    result = sandbox_git.execute_reviewed(COMMAND, root, 60, **DISCOVER)
    assert not result.timed_out and not list(root.glob(".anaconda-cases-*"))
    assert not (root / "executed").exists()
    return result


def test_discovery_proves_only_collected_modules_and_compares_typed_inputs(tmp_path):
    def proof(value):
        source = ("from pathlib import Path\nimport pytest\n"
                  f"@pytest.mark.parametrize('item', [{value}], ids=['private-case-id'])\n"
                  "def test_contract(item):\n    Path('executed').touch()\n")
        result = _collect(tmp_path, source)
        assert result.code == 0 and result.suite is None
        helper, receipt = result.cases
        assert helper is None and type(receipt) is bytes and len(receipt) == 32
        assert b"private-case-id" not in receipt
        return receipt

    original = proof("1")
    assert proof("1") == original
    assert proof("True") != original


def test_an_entirely_empty_collection_reports_empty_modules(tmp_path):
    result = _collect(tmp_path, "def helper(): return 1\n")
    assert result.code == 0 and result.cases == (None, None)


@pytest.mark.parametrize("source", [
    "def test_broken(:\n",
    "import pytest\npytest.skip('module unavailable', allow_module_level=True)\n",
    "import pytest\npytest.exit('unfinished', returncode=0)\n",
    "import pytest\n@pytest.mark.parametrize('item', [object()])\ndef test_unknown(item): pass\n",
])
def test_unverified_modules_cannot_be_classified_as_helpers(tmp_path, source):
    result = _collect(tmp_path, source)
    assert result.code != 0 and not result.cases and result.suite is None


@pytest.mark.parametrize("override", [
    {"collect_suite": False},
    {"added_tests": (MODULE,)},
    {"discover_files": MODULE},
    {"discover_files": (MODULE, MODULE)},
    {"discover_files": ("",)},
    {"discover_files": (MODULE + "::test_contract",)},
    {"discover_files": tuple(f"tests/check_{n}.py" for n in range(33))},
])
def test_discovery_requires_a_bounded_unambiguous_collection_before_launch(tmp_path, monkeypatch, override):
    launch = Mock(side_effect=AssertionError("invalid collection started"))
    monkeypatch.setattr(sandbox_git, "_execute_isolated", launch)
    with pytest.raises(ValueError, match="discover_files"):
        sandbox_git.execute_reviewed(COMMAND, tmp_path, 60, **(DISCOVER | override))
    launch.assert_not_called()


@pytest.mark.parametrize("count, payload", [
    (0, b""), (True, b"a" * 32), (33, b"a" * (33 * 32)),
    (1, bytes(32)), (2, b"a" * 63), (2, b"a" * 65),
], ids=["empty", "boolean", "too-many-files", "zero-digest", "truncated", "trailing-data"])
def test_invalid_case_receipts_never_prove_discovery(count, payload):
    from anaconda_harness.rsi_suite_evidence import read_cases

    assert read_cases(BytesIO(payload), count) is None


def test_the_receipt_preserves_order_and_distinguishes_absent_and_unknown_cases():
    from anaconda_harness.rsi_suite_evidence import read_cases

    records = b"a" * 32 + bytes([1]) * 32 + bytes([2]) * 32 + b"a" * 32
    assert read_cases(BytesIO(records), 4) == (b"a" * 32, None, b"", b"a" * 32)
