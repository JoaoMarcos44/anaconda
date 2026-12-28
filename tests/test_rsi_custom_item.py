"""Custom pytest items keep their source locations and input values in suite receipts."""
import sys

import pytest

from anaconda_harness import sandbox_git


COLLECTOR = """\
from types import SimpleNamespace
import pytest
from _pytest.scope import Scope


def pytest_collect_file(file_path, parent):
    if file_path.name == "values.case":
        return Cases.from_parent(parent, path=file_path)


class Cases(pytest.File):
    def collect(self):
        yield Example.from_parent(self, name="sample")


class Example(pytest.Item):
    cls = None

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.line, value = map(int, self.path.read_text(encoding="utf-8").split())
        # pytest 9.2 orders collected items using the scope of every parameter.
        self.callspec = SimpleNamespace(
            params={"value": value}, indices={"value": 0}, _arg2scope={"value": Scope.Function},
        )

    def reportinfo(self):
        return self.path, self.line, "sample"

    def runtest(self):
        assert self.callspec.params["value"] > 0
"""


@pytest.mark.parametrize("candidate, equivalent", [
    ("3 5", True),
    ("03 05", True),
    ("4 5", False),
    ("3 6", False),
    ("4 6", False),
])
def test_custom_item_identity_includes_location_and_parameters(tmp_path, candidate, equivalent):
    suites = []
    for name, data in (("base", "3 5"), ("candidate", candidate)):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "conftest.py").write_text(COLLECTOR, encoding="utf-8")
        (folder / "values.case").write_text(data, encoding="utf-8")
        result = sandbox_git.execute_reviewed(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir=.",
             "--confcutdir=.", "values.case"], folder, 60, require_complete=True, collect_suite=name == "base",
        )
        assert result.code == 0 and not result.timed_out, result.output
        assert result.suite is not None and len(result.suite.collected) == 1 and not result.suite.skipped
        suites.append(result.suite)
    assert suites[1].preserves(suites[0]) is equivalent
