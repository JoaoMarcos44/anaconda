"""Export the Python context cohorts without running the benchmark."""
from pathlib import Path

import pytest

from anaconda_harness.rsi_cases import check_cases


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from benchmarks import medir_contexto_python

    def unexpected_measurement(*args, **kwargs):
        pytest.fail("export started a benchmark measurement")

    monkeypatch.setattr(medir_contexto_python, "measure", unexpected_measurement)
    monkeypatch.setattr(medir_contexto_python.ab, "measure", unexpected_measurement)
    monkeypatch.setattr(medir_contexto_python.ab, "measure_case", unexpected_measurement)
    return medir_contexto_python


def arguments(folder, methods=False):
    return ["--export", str(folder), *(["--methods"] if methods else [])]


def files_under(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes()
            for path in folder.rglob("*") if path.is_file()}


def assert_refused(probe, args):
    try:
        status = probe.main(args)
    except SystemExit as error:
        assert error.code not in (None, 0)
    except (OSError, ValueError):
        pass
    else:
        assert isinstance(status, int) and status != 0


@pytest.mark.parametrize(
    ("methods", "case_count", "file_count", "line_count"),
    [(False, 19, 33, 78), (True, 8, 24, 36)],
)
def test_export_round_trips_the_selected_matrix_and_is_deterministic(
    probe, tmp_path, methods, case_count, file_count, line_count,
):
    first = tmp_path / "primeiro conjunto ç"
    second = tmp_path / "segundo conjunto ç"

    assert probe.main(arguments(first, methods)) in (None, 0)
    assert probe.main(arguments(second, methods)) in (None, 0)

    expected = list(probe.method_cases() if methods else probe.cases())
    loaded = probe.ab.load_cases(first)
    assert len(expected) == len(loaded) == case_count
    assert len({case.id for case in loaded}) == case_count
    assert loaded == expected
    assert [list(case.files) for case in loaded] == [list(case.files) for case in expected]
    assert check_cases(first) == {
        "cases": case_count, "files": file_count, "languages": 1,
        "essential_lines": line_count, "relevant_lines": line_count,
    }

    first_files = files_under(first)
    assert first_files == files_under(second)
    assert set(first_files) == {"casos.jsonl", "gabarito.jsonl"} | {
        f"casos/{case.id}/{name}" for case in expected for name in case.files
    }
    for case in expected:
        for name, source in case.files.items():
            assert first_files[f"casos/{case.id}/{name}"] == source.encode("utf-8")
    assert not (first / "MANIFESTO.sha256").exists()
    assert not (second / "MANIFESTO.sha256").exists()


@pytest.mark.parametrize("kind", ["empty", "nonempty", "file"])
def test_existing_destination_is_refused_and_preserved(probe, tmp_path, kind):
    destination = tmp_path / "destino"
    if kind == "file":
        destination.write_bytes(b"existing file\n")
        before = destination.read_bytes()
    else:
        destination.mkdir()
        if kind == "nonempty":
            (destination / "existing.txt").write_bytes(b"existing content\n")
            (destination / "nested").mkdir()
            (destination / "nested" / "keep.txt").write_bytes(b"nested content\n")
        before = files_under(destination)

    assert_refused(probe, arguments(destination))

    if kind == "file":
        assert destination.is_file() and destination.read_bytes() == before
    else:
        assert destination.is_dir() and files_under(destination) == before
        if kind == "nonempty":
            assert (destination / "nested").is_dir()


def test_missing_parent_is_not_created(probe, tmp_path):
    parent = tmp_path / "missing"
    assert_refused(probe, arguments(parent / "dataset", methods=True))
    assert not parent.exists()


def test_export_stays_separate_from_the_source_checkout(probe, tmp_path, monkeypatch):
    checkout = tmp_path / "repo"
    scripts = checkout / "benchmarks"
    scripts.mkdir(parents=True)
    monkeypatch.setattr(probe, "__file__", str(scripts / "medir_contexto_python.py"))
    assert_refused(probe, arguments(checkout / "dataset"))
    assert not (checkout / "dataset").exists()


def test_interrupted_export_removes_only_its_own_files(probe, tmp_path, monkeypatch):
    destination = tmp_path / "export"
    original = Path.open

    def interrupted(path, mode="r", *args, **kwargs):
        if path == destination / "gabarito.jsonl" and mode == "x":
            (destination / "other.txt").write_bytes(b"foreign")
            raise KeyboardInterrupt()
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", interrupted)
    with pytest.raises(KeyboardInterrupt):
        probe.main(arguments(destination))
    assert files_under(destination) == {"other.txt": b"foreign"}
    assert not (destination / "casos").exists()
