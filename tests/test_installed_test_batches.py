"""Partition and run installed-package tests in bounded batches."""
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


CHECKOUT = Path(__file__).resolve().parents[1]
HELPER = runpy.run_path(str(CHECKOUT / "tools" / "run_installed_tests.py"))
batches = HELPER["batches"]
run = HELPER["run"]
PYTEST_COMMAND = [
    sys.executable, "-m", "pytest", "-q", "--import-mode=importlib", "-p", "no:cacheprovider",
]


def test_single_partition_sorts_a_generator_and_keeps_the_final_short_batch():
    paths = [Path(f"test_{index:02}.py") for index in range(7)]

    assert batches(iter(reversed(paths)), 1, 1) == [
        tuple(paths[:3]), tuple(paths[3:6]), tuple(paths[6:]),
    ]


@pytest.mark.parametrize(("count", "sizes"), [(1, [1]), (2, [2]), (3, [3]), (4, [3, 1]), (6, [3, 3])])
def test_batch_size_boundaries(count, sizes):
    paths = [Path(f"test_{index:02}.py") for index in range(count)]
    result = batches(iter(paths), 1, 1)

    assert [len(batch) for batch in result] == sizes
    assert [path for batch in result for path in batch] == paths


def test_three_partitions_receive_whole_batches_in_round_robin_order():
    paths = [Path(f"test_{index:02}.py") for index in range(20)]
    expected = [
        [tuple(paths[0:3]), tuple(paths[9:12]), tuple(paths[18:20])],
        [tuple(paths[3:6]), tuple(paths[12:15])],
        [tuple(paths[6:9]), tuple(paths[15:18])],
    ]

    for part, wanted in enumerate(expected, 1):
        assert batches(iter(reversed(paths)), part, 3) == wanted
        assert batches(iter(paths), part, 3) == wanted


def test_last_partition_can_receive_an_incomplete_batch():
    paths = [Path(f"test_{index:02}.py") for index in range(8)]

    assert batches(iter(reversed(paths)), 3, 3) == [tuple(paths[6:8])]


@pytest.mark.parametrize(("part", "parts"), [
    (0, 1), (-1, 1), (2, 1), (1, 0), (1, -1),
    (1.0, 1), (1, 1.5), (True, 1), (1, True),
    ("1", 1), (1, "1"), (None, 1), (1, None),
])
def test_invalid_partition_parameters_raise_value_error(part, parts):
    with pytest.raises(ValueError):
        batches([Path("test_one.py")], part, parts)


def test_empty_input_raises_value_error():
    with pytest.raises(ValueError):
        batches(iter(()), 1, 1)


@pytest.mark.parametrize("part", [2, 3])
def test_empty_partition_raises_value_error(part):
    with pytest.raises(ValueError):
        batches([Path("test_one.py")], part, 3)


@pytest.mark.parametrize("parts", [1, 3])
def test_real_checkout_has_complete_disjoint_deterministic_coverage(parts):
    paths = sorted((CHECKOUT / "tests").glob("test_*.py"))
    assert paths

    assigned = [batches(iter(reversed(paths)), part, parts) for part in range(1, parts + 1)]
    repeated = [batches(iter(paths), part, parts) for part in range(1, parts + 1)]
    selected = [path for partition in assigned for batch in partition for path in batch]

    assert assigned == repeated
    assert all(isinstance(batch, tuple) and 1 <= len(batch) <= 3
               for partition in assigned for batch in partition)
    assert len(selected) == len(set(selected))
    assert sorted(selected) == paths


@pytest.fixture
def checkout(tmp_path):
    root = (tmp_path / "checkout with spaces").resolve()
    test_dir = root / "tests"
    test_dir.mkdir(parents=True)
    paths = [test_dir / f"test_{index:02}.py" for index in range(20)]
    for path in paths:
        path.touch()
    (test_dir / "helper.py").touch()
    (test_dir / "test_other.txt").touch()
    (root / "test_outside.py").touch()
    nested = test_dir / "nested"
    nested.mkdir()
    (nested / "test_nested.py").touch()
    return root, paths


@pytest.mark.parametrize(("part", "parts", "groups"), [
    (1, 1, ((0, 1, 2), (3, 4, 5), (6, 7, 8), (9, 10, 11),
            (12, 13, 14), (15, 16, 17), (18, 19))),
    (1, 3, ((0, 1, 2), (9, 10, 11), (18, 19))),
    (2, 3, ((3, 4, 5), (12, 13, 14))),
    (3, 3, ((6, 7, 8), (15, 16, 17))),
])
def test_run_invokes_pytest_from_outside_the_checkout(
    checkout, tmp_path, monkeypatch, part, parts, groups,
):
    root, paths = checkout
    outside = tmp_path / "external working directory"
    outside.mkdir()
    monkeypatch.chdir(outside)
    runner = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", runner)

    run(root, part, parts)

    assert runner.call_count == len(groups)
    for call, indices in zip(runner.call_args_list, groups):
        command = call.args[0]
        assert list(command[:len(PYTEST_COMMAND)]) == PYTEST_COMMAND
        module_paths = [Path(path) for path in command[len(PYTEST_COMMAND):]]
        assert all(path.is_absolute() for path in module_paths)
        assert module_paths == [paths[index] for index in indices]
        assert call.kwargs.get("cwd") is None or Path(call.kwargs["cwd"]).resolve() == outside.resolve()
        assert call.kwargs.get("check") is not True


@pytest.mark.parametrize("statuses", [(1, 0, 0), (0, 0, 5), (1, 0, 5)])
def test_run_attempts_every_batch_before_reporting_failure(checkout, monkeypatch, statuses):
    root, _ = checkout
    runner = Mock(side_effect=[SimpleNamespace(returncode=status) for status in statuses])
    monkeypatch.setattr(subprocess, "run", runner)

    with pytest.raises(SystemExit) as error:
        run(root, 1, 3)

    assert error.value.code not in (None, 0)
    assert runner.call_count == len(statuses)
    assert all(call.kwargs.get("check") is not True for call in runner.call_args_list)


@pytest.mark.parametrize(("file_count", "part", "parts"), [(0, 1, 1), (1, 2, 2), (1, 0, 1)])
def test_run_rejects_empty_or_invalid_partitions_without_starting_pytest(
    tmp_path, monkeypatch, file_count, part, parts,
):
    test_dir = tmp_path / "tests"
    test_dir.mkdir()
    for index in range(file_count):
        (test_dir / f"test_{index}.py").touch()
    runner = Mock()
    monkeypatch.setattr(subprocess, "run", runner)

    with pytest.raises(ValueError):
        run(tmp_path, part, parts)

    runner.assert_not_called()


def test_run_covers_the_real_checkout_once_across_three_parts(tmp_path, monkeypatch):
    expected = sorted((CHECKOUT / "tests").glob("test_*.py"))
    assert expected
    monkeypatch.chdir(tmp_path)
    runner = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", runner)

    for part in range(1, 4):
        run(CHECKOUT, part, 3)

    selected = []
    for call in runner.call_args_list:
        command = call.args[0]
        assert list(command[:len(PYTEST_COMMAND)]) == PYTEST_COMMAND
        module_paths = [Path(path) for path in command[len(PYTEST_COMMAND):]]
        assert 1 <= len(module_paths) <= 3
        assert all(path.is_absolute() for path in module_paths)
        assert call.kwargs.get("cwd") is None or Path(call.kwargs["cwd"]).resolve() == tmp_path.resolve()
        assert call.kwargs.get("check") is not True
        selected.extend(module_paths)
    assert len(selected) == len(set(selected))
    assert sorted(selected) == expected
