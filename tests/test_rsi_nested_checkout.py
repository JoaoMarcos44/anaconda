"""Suite identities must not depend on a disposable checkout's directory name."""
from pathlib import Path
import sys
import tempfile

import pytest

from anaconda_harness import sandbox_git


FIRST_ID = "first::group/left\\leaf"
SECOND_ID = "second::group/right\\leaf"
COMMAND = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
CONFIGS = [
    pytest.param(("pytest.ini", "[pytest]\npython_files = test_*.py\n",
                  "[pytest]\npython_files = parent_only_*.py\n"), id="pytest-ini"),
    pytest.param(("pyproject.toml", "[tool.pytest.ini_options]\npython_files = ['test_*.py']\n",
                  "[tool.pytest.ini_options]\npython_files = ['parent_only_*.py']\n"), id="pyproject"),
]
ROOT_REPORTER = """\
from pathlib import Path

def pytest_collection_modifyitems(config, items):
    root = Path(config.rootpath).resolve()
    checkout = Path.cwd().resolve()
    (checkout / '.pytest-root-relation').write_text(
        'checkout' if root == checkout else 'ancestor', encoding='utf-8')
"""


def _source(first_id=FIRST_ID, first_value=1):
    return (
        "import pytest\n\n"
        f"@pytest.mark.parametrize('value', [{first_value!r}, 2], ids={[first_id, SECOND_ID]!r})\n"
        "def test_existing(value):\n"
        "    assert value in (1, 2, 3)\n"
    )


@pytest.fixture(params=CONFIGS)
def parent_config(tmp_path, request):
    name, content, restrictive = request.param
    (tmp_path / name).write_text(content, encoding="utf-8")
    return tmp_path, name, restrictive


def _checkouts(parent):
    original = Path(tempfile.mkdtemp(prefix="baseline-worktree-", dir=parent))
    candidate = Path(tempfile.mkdtemp(prefix="candidate snapshot-", dir=parent))
    for checkout in (original, candidate):
        (checkout / "tests").mkdir()
        (checkout / "tests/test_base.py").write_text(_source(), encoding="utf-8")
        (checkout / "conftest.py").write_text(ROOT_REPORTER, encoding="utf-8")
    return original, candidate


def _suite(checkout, *, collect):
    result = sandbox_git.execute_reviewed(COMMAND, checkout, 60, require_complete=True, collect_suite=collect)
    assert result.code == 0 and not result.timed_out, result.output
    assert result.suite is not None, result.output
    assert len(result.suite.collected) == 2 and not result.suite.skipped
    return result.suite


def _assert_root(checkout, expected):
    assert (checkout / ".pytest-root-relation").read_text(encoding="utf-8") == expected


def test_ancestor_config_keeps_the_same_suite_across_checkouts(parent_config):
    parent, _, _ = parent_config
    original, candidate = _checkouts(parent)
    baseline = _suite(original, collect=True)

    # Bubblewrap exposes the checkout as /work and hides the host's ancestor config.
    expected_root = "checkout" if sys.platform == "linux" else "ancestor"
    for checkout in (original, candidate):
        for collect in (True, False):
            observed = _suite(checkout, collect=collect)
            assert observed.preserves(baseline) and baseline.preserves(observed)
            _assert_root(checkout, expected_root)
    repeated = _suite(candidate, collect=True)
    assert repeated.preserves(baseline) and baseline.preserves(repeated)


@pytest.mark.parametrize("change,overlap", [
    pytest.param("module", 0, id="moved-module"),
    pytest.param("id", 1, id="different-parameter-id"),
    pytest.param("value", 1, id="different-parameter-same-id"),
])
def test_ancestor_config_still_distinguishes_changed_cases(parent_config, change, overlap):
    parent, _, _ = parent_config
    original, candidate = _checkouts(parent)
    baseline = _suite(original, collect=True)
    unchanged = _suite(candidate, collect=True)
    assert unchanged.preserves(baseline) and baseline.preserves(unchanged)

    source = candidate / "tests/test_base.py"
    if change == "module":
        source.rename(candidate / "tests/test_moved.py")
    elif change == "id":
        source.write_text(_source(first_id="first::group/other\\leaf"), encoding="utf-8")
    else:
        source.write_text(_source(first_value=3), encoding="utf-8")

    for collect in (True, False):
        changed = _suite(candidate, collect=collect)
        assert not changed.preserves(baseline)
        assert len(changed.collected & baseline.collected) == overlap


def test_checkout_config_takes_precedence_over_ancestor(parent_config):
    parent, name, restrictive = parent_config
    (parent / name).write_text(restrictive, encoding="utf-8")
    original, candidate = _checkouts(parent)
    for checkout in (original, candidate):
        (checkout / "pytest.ini").write_text("[pytest]\npython_files = test_*.py\n", encoding="utf-8")

    baseline = _suite(original, collect=True)
    for checkout in (original, candidate):
        observed = _suite(checkout, collect=False)
        assert observed.preserves(baseline) and baseline.preserves(observed)
        _assert_root(checkout, "checkout")
