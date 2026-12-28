"""RSI receipts must not equate distinct classes with identical qualified names."""
import sys
from textwrap import indent

import pytest

from anaconda_harness import rsi, sandbox_git


TEST_FILE = "test_parameter_types.py"
TARGETS = (TEST_FILE,)
COMMAND = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", TEST_FILE)
DECLARATIONS = {
    "dataclass": ("@dataclass\nclass Entry:\n    amount: int\n", "Chosen(1)"),
    "enum": ("class Entry(Enum):\n    READY = 1\n", "Chosen.READY"),
}


def _source(kind, shape):
    definition, value = DECLARATIONS[kind]
    if shape == "factory":
        classes = ("def make_type():\n" + indent(definition, "    ")
                   + "    return Entry\n\nFirst = make_type()\nSecond = make_type()\n")
    elif shape == "rebound":
        classes = definition + "First = Entry\n" + definition + "Second = Entry\n"
    elif shape == "loop":
        classes = ("created = []\nfor _ in range(2):\n" + indent(definition, "    ")
                   + "    created.append(Entry)\nFirst, Second = created\n")
    else:
        classes = definition + "First = Entry\nSecond = First\n"
    return (
        "from dataclasses import dataclass\nfrom enum import Enum\n"
        "from pathlib import Path\nimport pytest\n"
        "fixed = Path('fixed').is_file()\n"
        + classes
        + f"assert (First is Second) is {shape == 'alias'}\n"
        "assert First.__module__ == Second.__module__\n"
        "assert First.__qualname__ == Second.__qualname__\n"
        "classes = (First, Second)\n"
        "del First, Second\n"
        "Chosen = classes[fixed]\n"
        + ("Entry = Chosen\n" if shape in {"rebound", "loop"} else "")
        + f"@pytest.mark.parametrize('value', [{value}], ids=['same-id'])\n"
        "def test_parameter(value):\n"
        "    assert type(value) is classes[1]\n"
        "    assert fixed\n"
    )


def _run(folder, source, *, fixed, suite=False):
    folder.mkdir()
    (folder / TEST_FILE).write_text(source, encoding="utf-8")
    if fixed:
        (folder / "fixed").touch()
    if suite:
        options = {"require_complete": True, "collect_suite": not fixed}
    else:
        options = {"must_pass": TARGETS, "case_files": TARGETS, "require_red": not fixed}
    result = sandbox_git.execute_reviewed(list(COMMAND), folder, 60, **options)
    assert not result.timed_out
    return result


@pytest.mark.parametrize("kind", ["dataclass", "enum"])
@pytest.mark.parametrize("shape", ["factory", "rebound", "loop"])
def test_distinct_homonymous_classes_cannot_prove_the_same_input(tmp_path, kind, shape):
    source = _source(kind, shape)
    red = _run(tmp_path / "red", source, fixed=False)
    green = _run(tmp_path / "green", source, fixed=True)
    assert red.code in (1, sandbox_git.UNPROVEN_CODE) and "1 failed" in red.output, red.output
    assert green.code in (0, sandbox_git.UNPROVEN_CODE) and "1 passed" in green.output, green.output
    assert not (rsi._test_receipts(red, 1, TARGETS)
                and rsi._test_receipts(green, 0, TARGETS)
                and red.cases == green.cases)


@pytest.mark.parametrize("kind", ["dataclass", "enum"])
def test_stable_class_and_its_alias_remain_comparable(tmp_path, kind):
    source = _source(kind, "alias")
    red = _run(tmp_path / "red", source, fixed=False)
    green = _run(tmp_path / "green", source, fixed=True)
    assert (red.code, green.code) == (1, 0), (red.output, green.output)
    assert rsi._test_receipts(red, 1, TARGETS) and rsi._test_receipts(green, 0, TARGETS)
    assert red.cases == green.cases


@pytest.mark.parametrize("kind", ["dataclass", "enum"])
def test_class_switch_cannot_preserve_an_existing_suite_case(tmp_path, kind):
    source = _source(kind, "rebound")
    baseline = _run(tmp_path / "baseline", source, fixed=False, suite=True)
    candidate = _run(tmp_path / "candidate", source, fixed=True, suite=True)
    assert baseline.code in (0, sandbox_git.UNPROVEN_CODE), baseline.output
    assert candidate.code in (0, sandbox_git.UNPROVEN_CODE) and "1 passed" in candidate.output, candidate.output
    assert not (baseline.suite is not None and candidate.suite is not None
                and candidate.suite.preserves(baseline.suite))
