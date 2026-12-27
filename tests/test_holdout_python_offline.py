"""Exercise the holdout CLI with local Git objects and inert synthetic source."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "verificar_holdout_python.py"
SLUG = "local/exemplo"


@pytest.fixture(scope="module")
def objects(tmp_path_factory):
    git = shutil.which("git")
    if git is None:
        pytest.skip("Git is required for local object fixtures")
    root = tmp_path_factory.mktemp("holdout-objects")
    home, temporary, template = (root / name for name in ("home", "temp", "template"))
    for path in (home, temporary, template):
        path.mkdir()
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if key in os.environ}
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home), "LOCALAPPDATA": str(home),
        "TEMP": str(temporary), "TMP": str(temporary), "XDG_CACHE_HOME": str(home), "ANACONDA_HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "", "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+0000", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+0000",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    repository, marker = root / "fixture.git", root / "source-executed"
    source = ("from pathlib import Path\n"
              f"Path({str(marker)!r}).write_text('executado')\n"
              "import os\n"
              "from typing import TYPE_CHECKING\n"
              "if TYPE_CHECKING:\n"
              "    from synthetic_missing import Model\n"
              "\n"
              "def avaliar(item: Model):\n"
              "    return os.name, item  # ação\n").encode("utf-8")

    def git_call(*args, data=None):
        return subprocess.run([git, *args], cwd=root, env=env, input=data, capture_output=True,
                              check=True, timeout=20).stdout.decode("ascii").strip()

    git_call("init", "--bare", "--quiet", f"--template={template}", str(repository))
    blob = git_call("-C", str(repository), "hash-object", "-w", "--stdin", data=source)
    tree = git_call("-C", str(repository), "mktree", data=f"100644 blob {blob}\tfonte.py\n".encode("ascii"))
    commit = git_call("-C", str(repository), "commit-tree", tree, "-m", "synthetic fixture")
    return SimpleNamespace(repo=repository, marker=marker, source=source, blob=blob, commit=commit, env=env)


@pytest.fixture
def scenario(tmp_path, objects):
    control, package = tmp_path / "control", tmp_path / "package"
    control.mkdir()
    shutil.copy2(SCRIPT, control / SCRIPT.name)
    module = package / "anaconda_harness"
    module.mkdir(parents=True)
    (module / "__init__.py").write_text("", encoding="utf-8")
    (module / "slicing.py").write_text(
        "def contract_source(source, symbol, budget, *, include_module):\n"
        "    assert symbol == 'avaliar'\n"
        "    lines = source.splitlines(keepends=True)\n"
        "    selected = [3, 4, 5, 6, 8, 9] if include_module else [8, 9]\n"
        "    rows = {n: lines[n - 1].rstrip('\\r\\n') for n in selected}\n"
        "    size = sum(len(lines[n - 1].encode('utf-8')) for n in selected)\n"
        "    return rows, size, ['Model', 'os']\n", encoding="utf-8",
    )
    manifest = {
        "version": 1,
        "projects": {SLUG: {"commit": objects.commit, "files": {
            "fonte.py": {"git_blob": objects.blob, "sha256": sha256(objects.source).hexdigest()},
        }}},
        "cases": [{
            "id": "exemplo", "cohort": "sintetico", "project": SLUG, "path": "fonte.py",
            "function": "avaliar", "budget": 4096, "external": ["Model", "os"], "body_span": [8, 9],
            "unconditional_import_spans": [[3, 3]], "guarded_annotation_spans": [[4, 6]],
        }],
    }

    def run(*, clone=True, no_git=False):
        frozen = (json.dumps(manifest, ensure_ascii=True) + "\n").encode("utf-8")
        (control / "holdout_python.json").write_bytes(frozen)
        command = [sys.executable, "-I", "-B", str(control / SCRIPT.name), "--package", str(package)]
        if clone:
            command.extend(("--clone", f"{SLUG}={objects.repo}"))
        env = {**objects.env, **({"PATH": ""} if no_git else {})}
        result = subprocess.run(command, cwd=control, env=env, text=True, encoding="utf-8", capture_output=True,
                                check=False, timeout=45)
        assert not objects.marker.exists(), "the source was executed"
        return result, json.loads(result.stdout), sha256(frozen).hexdigest()

    return SimpleNamespace(manifest=manifest, objects=objects, run=run)


def test_valid_local_revision_blob_and_content_are_compared_without_executing_source(scenario):
    result, report, digest = scenario.run()
    assert result.returncode == 0 and report["status"] == "match"
    assert report["manifest_sha256"] == digest
    for metric in ("names_exact", "lines_exact", "bytes_exact"):
        assert report["metrics"][metric] == {"passed": 2, "total": 2}
    assert report["metrics"]["type_checking_exact"] == {"passed": 1, "total": 1}
    lines = scenario.objects.source.decode("utf-8").splitlines(keepends=True)
    body = report["cases"][0]["body"]
    assert body["observed_lines"] == [8, 9]
    assert body["observed_bytes"] == sum(len(lines[n - 1].encode("utf-8")) for n in (8, 9))


@pytest.mark.parametrize("mismatch, metric", [("names", "names_exact"), ("lines", "lines_exact"), ("budget", "bytes_exact")])
def test_incorrect_candidate_result_returns_one(scenario, mismatch, metric):
    case = scenario.manifest["cases"][0]
    if mismatch == "names":
        case["external"] = ["other"]
    elif mismatch == "lines":
        case["body_span"] = [8, 8]
    else:
        case["budget"] = 1
    result, report, _ = scenario.run()
    assert result.returncode == 1 and report["status"] == "disagreement"
    assert report["metrics"][metric]["passed"] < report["metrics"][metric]["total"]


@pytest.mark.parametrize("failure", ["missing_clone", "missing_git", "revision", "blob", "digest"])
def test_missing_prerequisite_or_invalid_identity_returns_two(scenario, failure):
    project = scenario.manifest["projects"][SLUG]
    if failure == "revision":
        project["commit"] = "0" * len(scenario.objects.commit)
    elif failure == "blob":
        project["files"]["fonte.py"]["git_blob"] = "0" * len(scenario.objects.blob)
    elif failure == "digest":
        project["files"]["fonte.py"]["sha256"] = "0" * 64
    result, report, _ = scenario.run(clone=failure != "missing_clone", no_git=failure == "missing_git")
    assert result.returncode == 2 and report["status"] == "unavailable"


def test_type_checking_disagreement_is_reported_without_changing_the_main_result(scenario):
    scenario.manifest["cases"][0]["guarded_annotation_spans"] = [[4, 7]]
    result, report, _ = scenario.run()
    assert result.returncode == 0 and report["status"] == "match"
    assert report["metrics"]["type_checking_exact"] == {"passed": 0, "total": 1}
    assert all(report["metrics"][key] == {"passed": 2, "total": 2}
               for key in ("names_exact", "lines_exact", "bytes_exact"))


def test_extra_lines_count_as_a_disagreement_even_when_every_required_line_fits(scenario):
    scenario.manifest["cases"][0]["unconditional_import_spans"] = []
    result, report, _ = scenario.run()
    assert result.returncode == 1 and report["status"] == "disagreement"
    selected = report["cases"][0]["module"]
    assert set(selected["observed_lines"]) == {3, 4, 5, 6, 8, 9}
    assert selected["lines_exact"] is False and selected["bytes_exact"] is True
