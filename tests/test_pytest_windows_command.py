"""Run large pytest selections through the Windows process launcher."""
import sys
import tempfile
from pathlib import Path

import pytest

from anaconda_harness import sandbox_git


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows command-line limit")


def _command(targets):
    return [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets]


def _assert_no_temporary_files(root, test_files):
    expected = {Path("tests"), Path("executed.txt"), *(Path(path) for path in test_files)}
    stems = {Path(path).stem for path in test_files}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if relative == Path("tests/__pycache__"):
            continue
        if relative.parent == Path("tests/__pycache__"):
            assert path.suffix == ".pyc" and any(path.name.startswith(stem + ".") for stem in stems)
            continue
        assert relative in expected, f"unexpected temporary path: {relative}"


@pytest.mark.parametrize("count,padding", [(55, 0), (180, 180)], ids=["55-cases", "over-32767"])
@pytest.mark.parametrize("last_result,code", [
    ("passed", 0), ("failed", 1), ("skipped", sandbox_git.UNPROVEN_CODE),
])
def test_large_selection_runs_every_requested_case(tmp_path, count, padding, last_result, code):
    tests = tmp_path / "tests"
    tests.mkdir()
    source = (
        "from pathlib import Path\nimport pytest\n"
        f"@pytest.mark.parametrize('value', range({count}), "
        f"ids=[f'case{{i:03d}}' + 'a' * {padding} for i in range({count})])\n"
        "def test_calculate_total(value):\n"
        "    with Path('executed.txt').open('a', encoding='utf-8') as stream:\n"
        "        stream.write(str(value) + '\\n')\n"
        f"    if value == {count - 1}:\n"
        f"        if {last_result!r} == 'failed':\n"
        "            pytest.fail('last selected case failed')\n"
        f"        if {last_result!r} == 'skipped':\n"
        "            pytest.skip('last selected case skipped')\n"
    )
    (tests / "test_orders.py").write_text(source, encoding="utf-8")
    targets = tuple(f"tests/test_orders.py::test_calculate_total[case{i:03d}{'a' * padding}]"
                    for i in range(count))
    if padding:
        # The selected arguments alone exceed the Windows limit, independent of the runner.
        assert sum(len(target) + 1 for target in targets) > 32767
    result = sandbox_git.execute_reviewed(_command(targets), tmp_path, 120, must_pass=targets)
    assert (result.code, result.timed_out) == (code, False), result.output
    executed = (tmp_path / "executed.txt").read_text(encoding="utf-8").splitlines()
    assert sorted(map(int, executed)) == list(range(count))
    _assert_no_temporary_files(tmp_path, ("tests/test_orders.py",))


def test_receipts_cover_32_long_paths_in_the_requested_order(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    files = tuple(f"tests/test_{i:02d}_{'a' * 60}.py" for i in range(32))
    for i, name in enumerate(files):
        source = (
            "from pathlib import Path\n"
            f"def test_{i:02d}():\n"
            "    with Path('executed.txt').open('a', encoding='utf-8') as stream:\n"
            f"        stream.write('{i}\\n')\n"
        )
        (tmp_path / name).write_text(source, encoding="utf-8")

    first = sandbox_git.execute_reviewed(_command(files), tmp_path, 120, must_pass=files, case_files=files)
    assert (first.code, first.timed_out) == (0, False), first.output
    assert len(first.cases) == 32 and all(type(case) is bytes and len(case) == 32 for case in first.cases)
    assert len(set(first.cases)) == 32
    _assert_no_temporary_files(tmp_path, files)

    second = sandbox_git.execute_reviewed(
        _command(files), tmp_path, 120, must_pass=files, case_files=tuple(reversed(files)))
    assert (second.code, second.timed_out) == (0, False), second.output
    assert second.cases == first.cases[::-1]
    executed = (tmp_path / "executed.txt").read_text(encoding="utf-8").splitlines()
    assert sorted(map(int, executed)) == sorted(list(range(32)) * 2)
    _assert_no_temporary_files(tmp_path, files)


def test_unicode_path_and_quoted_parameter_remain_one_selection(tmp_path):
    relative = "cotação diária/test_price.py"
    selector = relative + '::test_price[quoted "cost" per item]'
    path = tmp_path / relative
    path.parent.mkdir()
    path.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', [1, 2], ids=['other', 'quoted \"cost\" per item'])\n"
        "def test_price(value):\n"
        "    assert value == 2\n", encoding="utf-8")
    result = sandbox_git.execute_reviewed(_command([selector]), tmp_path, 60, must_pass=(selector,))
    assert (result.code, result.timed_out) == (0, False), result.output


def test_interrupted_launch_cleans_up_the_checkout_and_temporary_directory(tmp_path, monkeypatch):
    checkout, scratch = tmp_path / "checkout", tmp_path / "scratch"
    checkout.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(sandbox_git, "_execute_isolated", interrupt)
    files = ("test_prices.py",)
    with pytest.raises(KeyboardInterrupt):
        sandbox_git.execute_reviewed(_command(files), checkout, 60, must_pass=files, case_files=files)
    assert not list(checkout.iterdir()) and not list(scratch.iterdir())
