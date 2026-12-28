"""A Windows checkout can have a short or redirected temporary parent."""
import sys

import pytest

from anaconda_harness import sandbox_git
from tests.test_pytest_required_red import run


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows directory junction")


@pytest.fixture
def checkouts(tmp_path):
    import _winapi

    target = tmp_path / "physical directory"
    target.mkdir()
    alias = tmp_path / "alias"
    _winapi.CreateJunction(str(target), str(alias))
    assert alias.is_junction() and alias.resolve() == target.resolve()
    before, after = tmp_path / "baseline", alias / "candidate"
    before.mkdir()
    after.mkdir()
    return before, after


_SOURCE = """\
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePath
import pytest

class Color(Enum):
    RED = 1
    BLUE = 2

@dataclass(frozen=True, slots=True)
class Entry:
    number: int

@pytest.mark.parametrize('item', [pytest.param({value}, id='stable')])
def test_case(item):
    Path('executed').touch()
    assert {fixed} and item is not None
"""


@pytest.mark.parametrize("value,changed", [
    ("Color.RED", "Color.BLUE"),
    ("Entry(7)", "Entry(8)"),
    ("Path.cwd() / 'data'", "Path.cwd() / 'other'"),
    ("Path.cwd().resolve() / 'data'", "Path.cwd().resolve() / 'other'"),
    ("PurePath(Path.cwd().resolve() / 'data')", "Path.cwd().resolve() / 'data'"),
    ("Path.cwd() / 'data'", "Path.cwd().resolve() / 'Data'"),
    ("Path.cwd() / 'data'", "Path.cwd() / 'sub' / '..' / 'data'"),
])
def test_aliased_checkout_preserves_only_the_same_typed_case(checkouts, value, changed):
    before, after = checkouts

    def observe(folder, expression, fixed):
        source = _SOURCE.format(value=expression, fixed=fixed)
        return run(folder, {"test_cases.py": source}, strict=not fixed)

    red = observe(before, value, False)
    green = observe(after, value, True)
    other = observe(after, changed, True)
    assert (before / "executed").is_file() and (after / "executed").is_file()
    assert (red.code, green.code, other.code) == (1, 0, 0), (red.output, green.output, other.output)
    for checked in (red, green, other):
        assert len(checked.cases) == 1 and type(checked.cases[0]) is bytes and len(checked.cases[0]) == 32
    assert red.cases == green.cases
    assert other.cases != green.cases


def test_collection_and_execution_agree_on_local_class_in_aliased_checkout(checkouts):
    before, after = checkouts
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_cases.py"]
    source = _SOURCE.format(value="(Entry(12), Color.RED)", fixed=True)
    for folder in checkouts:
        (folder / "test_cases.py").write_text(source, encoding="utf-8")
    baseline = sandbox_git.execute_reviewed(command, before, 60, require_complete=True, collect_suite=True)
    collected = sandbox_git.execute_reviewed(command, after, 60, require_complete=True, collect_suite=True)
    assert not any((folder / "executed").exists() for folder in checkouts)
    candidate = sandbox_git.execute_reviewed(command, after, 60, require_complete=True)
    for result in (baseline, collected, candidate):
        assert not result.timed_out and result.code == 0, result.output
        assert result.suite is not None and len(result.suite.collected) == 1 and not result.suite.skipped
    assert candidate.suite == collected.suite == baseline.suite
    assert (after / "executed").is_file()


def test_an_alias_does_not_make_an_ambiguous_class_declaration_comparable(checkouts):
    _, after = checkouts
    source = _SOURCE.format(value="Entry(7)", fixed=True)
    source = source.replace("class Color(Enum):", "class Entry: pass\n\nclass Color(Enum):")
    observed = run(after, {"test_cases.py": source}, strict=False)
    assert (after / "executed").is_file()
    assert observed.code == 0 and observed.cases == (b"",), observed.output
    suite = sandbox_git.execute_reviewed(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_cases.py"],
        after, 60, require_complete=True)
    assert not suite.timed_out and suite.code == sandbox_git.UNPROVEN_CODE and suite.suite is None
