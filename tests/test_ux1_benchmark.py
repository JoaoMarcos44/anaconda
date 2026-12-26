"""The published UX1 measurement owns its sandbox and fails honestly."""
import importlib.util
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

from anaconda_harness.snapshot import _environment


_benchmark_spec = importlib.util.spec_from_file_location(
    "ux1_case_resume_benchmark",
    Path(__file__).resolve().parents[1] / "benchmarks" / "ux1_case_resume.py",
)
ux1_case_resume = importlib.util.module_from_spec(_benchmark_spec)
_benchmark_spec.loader.exec_module(ux1_case_resume)


@pytest.mark.parametrize("language", ["pt", "en"])
def test_published_module_runs_from_root_and_preserves_neighbors(tmp_path, language):
    source = Path(ux1_case_resume.__file__).resolve().parents[1]
    root = tmp_path / "published-root"
    root.mkdir()
    shutil.copytree(source / "anaconda_harness", root / "anaconda_harness",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (root / "benchmarks").mkdir()
    shutil.copy2(source / "benchmarks/ux1_case_resume.py", root / "benchmarks/ux1_case_resume.py")
    for name in ("seed-profile", ".tmp-ux1-preexisting"):
        (root / name).mkdir()
        (root / name / "keep.txt").write_text("preservar", encoding="utf-8")
    before = {path.name for path in root.iterdir()}
    env = _environment()
    env.update(PYTHONPATH=str(root), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
               ANACONDA_LANG=language)
    result = subprocess.run([sys.executable, "-B", "-m", "benchmarks.ux1_case_resume"], cwd=root,
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=45)
    assert result.returncode == 0, result.stderr
    measured = json.loads(result.stdout)
    assert set(measured["journeys"]) == {"tui-two-step", "tui-by-id", "cli-case-id"}
    assert measured["successful_journeys_same_outcome"] is True
    for route in measured["journeys"].values():
        assert route["result"] == "ok" and route["case_status"] == "active"
        assert route["revision_delta"] == 1
        assert route["details_hint"]
        assert route["already_active"]["revision_delta"] == 0
        for summary in (route, route["already_active"]):
            assert summary["localized_hypothesis"] and summary["localized_next_action"]
    assert {path.name for path in root.iterdir()} == before
    for name in ("seed-profile", ".tmp-ux1-preexisting"):
        assert (root / name / "keep.txt").read_text(encoding="utf-8") == "preservar"


def test_measurement_cleans_its_sandbox_after_error(tmp_path, monkeypatch):
    working = tmp_path / ".tmp-ux1-error-root"
    working.mkdir()
    source_root = Path(ux1_case_resume.__file__).resolve().parents[1]
    before_source = {path.name for path in source_root.iterdir()}
    before_working = {path.name for path in working.iterdir()}

    def fail(repo, *args):
        repo.mkdir()
        (repo / "partial.txt").write_text("synthetic partial output", encoding="utf-8")
        raise RuntimeError("synthetic measurement failure")

    monkeypatch.chdir(working)
    monkeypatch.setattr(ux1_case_resume, "fixture_repository", fail)
    with pytest.raises(RuntimeError, match="synthetic measurement failure"):
        ux1_case_resume.main()
    assert {path.name for path in source_root.iterdir()} == before_source
    assert {path.name for path in working.iterdir()} == before_working


def test_measurement_with_no_successful_journey_is_not_success(tmp_path, monkeypatch, capsys):
    working = tmp_path / ".tmp-ux1-empty-root"
    working.mkdir()

    def fail(*args, **kwargs):
        raise ValueError("synthetic journey failure")

    monkeypatch.chdir(working)
    monkeypatch.setattr(ux1_case_resume.Session, "execute", fail)
    monkeypatch.setattr(ux1_case_resume.cli, "main", lambda *args: 1)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(ux1_case_resume.__file__, run_name="__main__")
    assert result.value.code == 1
    measurement = json.loads(capsys.readouterr().out)
    assert measurement["successful_journeys_same_outcome"] is False
    assert all(row["result"] != "ok" for row in measurement["journeys"].values())
