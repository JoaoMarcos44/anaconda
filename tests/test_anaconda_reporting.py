"""Rendering and literal comparison use synthetic data only."""
from copy import deepcopy
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import cli
from anaconda_harness.reporting import compare_evidence, markdown
from anaconda_harness.snapshot import Snapshot, capture


@pytest.fixture
def report():
    return {
        "audit_id": "audit_example",
        "repository": str(Path("synthetic-repository").absolute()),
        "commit": "a" * 40,
        "scope": "src",
        "model": "synthetic-model",
        "provider": "fixture-provider",
        "method": "static_inspection",
        "evidence_check": "literal_source_line",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "coverage": {"submitted": ["src/a.py"], "skipped": {"binary": 2}, "source_bytes": 32},
        "summary": "Uma revisão estática.",
        "limitations": ["Não houve execução."],
        "findings": [{
            "finding_id": "finding_example",
            "path": "src/a.py",
            "line": 2,
            "quote": "return value",
            "observation": "A entrada pode não ser validada.",
            "recommendation": "Revisar o contrato da entrada.",
        }],
    }


def snapshot(report, files, scope="src", skipped=None):
    return Snapshot(Path(report["repository"]), "b" * 40, scope, files, skipped or {})


def test_markdown_reports_audit_context_evidence_hypotheses_and_limits(report):
    before = deepcopy(report)

    rendered = markdown(report)

    for text in ("ANACONDA", "audit\\_example", "synthetic\\-model", "fixture\\-provider",
                 "a" * 40, "src/a\\.py", "Uma revisão estática", "Não houve execução",
                 "return value", "A entrada pode não ser validada", "Revisar o contrato"):
        assert text in rendered
    assert "escopo" in rendered.lower()
    assert "hipótese" in rendered.lower()
    assert "limitaç" in rendered.lower()
    assert "binary" in rendered and "2" in rendered
    assert report == before


def test_markdown_escapes_untrusted_html_links_and_new_report_sections(report):
    payload = '<img src=x onerror=alert(1)>\n## FORGED\n[click](https://bad.example)'
    report["summary"] = payload
    report["coverage"]["submitted"] = [payload]
    report["limitations"] = [payload]
    for field in ("finding_id", "path", "quote", "observation", "recommendation"):
        report["findings"][0][field] = payload

    rendered = markdown(report)

    assert "<img" not in rendered
    assert "&lt;img" in rendered
    assert "\n## FORGED" not in rendered
    assert "[click](https://bad.example)" not in rendered
    assert "https://bad.example" not in rendered


def test_markdown_does_not_claim_empty_results_prove_safety(report):
    report["findings"] = []
    report["limitations"] = []
    report["coverage"] = {}

    rendered = markdown(report).lower()

    assert "nenhuma observação" in rendered
    assert "não comprova" in rendered
    assert "não informado" in rendered or "não informad" in rendered


def test_markdown_ast_complexity_includes_origin_locations_and_omissions(report):
    report["method"] = "static_ast"
    report["cyclomatic_complexity"] = {
        "convention": "python-ast-v1", "total": 4, "omitted": 2, "limit": 2,
        "functions": [
            {"path": "src/[f].py", "name": "Owner.method", "name_truncated": False,
             "line": 2, "end_line": 8, "physical_lines": 7, "complexity": 4},
            {"path": "src/long.py", "name": "long...", "name_truncated": True,
             "line": 9, "end_line": 9, "physical_lines": 1, "complexity": 1},
        ],
    }
    before = deepcopy(report)
    rendered = markdown(report)

    assert "## Complexidade ciclomática" in rendered
    assert "AST local" in rendered and "sem execução" in rendered
    assert "- Convenção: python\\-ast\\-v1" in rendered
    assert "- Funções analisadas: 4" in rendered
    assert "- Funções omitidas: 2" in rendered
    assert "- Limite de funções exibidas: 2" in rendered
    assert "Owner\\.method" in rendered and "src/\\[f\\]\\.py:2–8" in rendered
    assert "linhas físicas: 7" in rendered and "complexidade: 4" in rendered
    assert "long\\.\\.\\." in rendered and "nome truncado" in rendered
    assert report == before


def test_markdown_complexity_escapes_untrusted_fields(report):
    payload = '<img src=x onerror=alert(1)>\n## FORGED\n[click](https://bad.example)'
    report["method"] = "static_ast"
    report["cyclomatic_complexity"] = {
        "convention": payload, "total": 1, "omitted": 0, "limit": 128,
        "functions": [{key: payload for key in ("path", "name", "line", "end_line", "physical_lines", "complexity")}],
    }
    rendered = markdown(report)

    assert "## Complexidade ciclomática" in rendered
    assert "&lt;img" in rendered and "<img" not in rendered
    assert "\n## FORGED" not in rendered
    assert "[click](https://bad.example)" not in rendered
    assert "https://bad.example" not in rendered


def test_markdown_complexity_empty_and_legacy_reports(report):
    report["method"] = "static_ast"
    report["cyclomatic_complexity"] = {
        "convention": "python-ast-v1", "total": 0, "omitted": 0, "limit": 128, "functions": [],
    }
    rendered = markdown(report)
    assert "- Funções analisadas: 0" in rendered
    assert "- Funções omitidas: 0" in rendered
    assert "Nenhuma função registrada" in rendered

    del report["cyclomatic_complexity"]
    assert "## Complexidade ciclomática" not in markdown(report)


def test_cli_exports_ast_complexity_in_markdown(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "src" / "module.py"
    source.parent.mkdir()
    source.write_text("def choose(value):\n    if value:\n        return 1\n    return 0\n", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=", "commit", "-qm", "fixture")
    profile = tmp_path / "profile"
    args = list(map(str, ["--repo", repo, "--scope", "src", "--authorized", "--ledger-dir", profile, "--analyze"]))
    assert cli.main([*args, "--format", "markdown"]) == 0
    direct = capsys.readouterr().out
    assert "## Complexidade ciclomática" in direct and "src/module\\.py:1–4" in direct
    assert "choose" in direct and "complexidade: 2" in direct

    saved = []
    assert cli.main(args, on_json=saved.append) == 0
    assert cli.main(["--report", saved[0]["audit_id"], "--format", "markdown", "--ledger-dir", str(profile)]) == 0
    exported = capsys.readouterr().out
    assert "## Complexidade ciclomática" in exported and "src/module\\.py:1–4" in exported
    assert "Funções analisadas: 1" in exported and "complexidade: 2" in exported


def test_comparison_classifies_literal_locations_and_missing_coverage(report):
    template = report["findings"][0]
    report["findings"] = [
        {**template, "finding_id": "same", "path": "src/same.py", "line": 2},
        {**template, "finding_id": "moved", "path": "src/moved.py", "line": 2},
        {**template, "finding_id": "changed", "path": "src/changed.py", "line": 2},
        {**template, "finding_id": "omitted", "path": "src/omitted.py", "line": 2},
        {**template, "finding_id": "outside", "path": "other.py", "line": 2},
    ]
    files = {
        "src/same.py": "start\r\nreturn value\r\nend\n",
        "src/moved.py": "start\nnext\nreturn value\n",
        "src/changed.py": "start\nreturn different\n",
        # A malformed synthetic snapshot must not extend its declared scope.
        "other.py": "start\nreturn value\n",
    }
    snap = snapshot(report, files, skipped={"file_limit": 3})
    before_report, before_snap = deepcopy(report), deepcopy(snap)

    result = compare_evidence(report, snap)

    assert result["original_commit"] == "a" * 40
    assert result["current_commit"] == "b" * 40
    assert result["original_scope"] == result["current_scope"] == "src"
    assert result["coverage"]["skipped"] == {"file_limit": 3}
    assert [(item["finding_id"], item["status"], item["matching_lines"]) for item in result["findings"]] == [
        ("same", "same_line", [2]), ("moved", "moved_line", [3]),
        ("changed", "evidence_changed", []), ("omitted", "out_of_coverage", []),
        ("outside", "out_of_coverage", []),
    ]
    assert "corrigid" not in str(result).lower()
    assert compare_evidence(report, snap) == result
    assert report == before_report and snap == before_snap


@pytest.mark.parametrize("content,expected_lines,occurrences", [
    ("return value\nreturn value\n", [1, 2], 2),
    ("start\nreturn value; return value\n", [2], 2),
    ("start\naaa\n", [2], 2),
])
def test_repeated_or_overlapping_quotes_are_ambiguous(report, content, expected_lines, occurrences):
    if content.endswith("aaa\n"):
        report["findings"][0]["quote"] = "aa"
    result = compare_evidence(report, snapshot(report, {"src/a.py": content}))
    item = result["findings"][0]
    assert item["status"] == "ambiguous"
    assert item["matching_lines"] == expected_lines
    assert item["matching_occurrences"] == occurrences


def test_comparison_uses_only_the_given_snapshot_and_no_io(report, monkeypatch):
    snap = snapshot(report, {"src/a.py": "start\nreturn value\n"})
    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: pytest.fail("unexpected file access"))

    result = compare_evidence(report, snap)

    assert result["findings"][0]["status"] == "same_line"


def test_comparison_rejects_different_repositories(report):
    snap = Snapshot(Path(report["repository"]) / "other", "b" * 40, "src", {}, {})
    with pytest.raises(ValueError, match="reposit"):
        compare_evidence(report, snap)


@pytest.mark.parametrize("field,value", [
    ("line", True), ("line", 0), ("line", "2"),
    ("quote", ""), ("quote", "\n"), ("quote", "a\nb"), ("quote", "a\0b"), ("path", ""),
])
def test_comparison_refuses_invalid_evidence(report, field, value):
    report["findings"][0][field] = value
    with pytest.raises(ValueError):
        compare_evidence(report, snapshot(report, {"src/a.py": "return value\n"}))


def test_captured_commits_compare_without_executing_source(tmp_path, report):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "src" / "a.py"
    source.parent.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    def commit():
        git("add", "--all")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "fixture")

    git("init", "-q")
    git("config", "core.autocrlf", "false")
    source.write_text("open('must-not-execute', 'w')\nreturn value\n", encoding="utf-8")
    commit()
    original = capture(repo, "src")
    report.update(repository=str(original.repo), commit=original.commit, scope=original.scope)
    source.write_text("# New line\nopen('must-not-execute', 'w')\nreturn value\n", encoding="utf-8")
    commit()
    current = capture(repo, "src")

    compared = compare_evidence(report, current)

    assert compared["original_commit"] == original.commit != current.commit
    assert compared["current_commit"] == current.commit
    assert compared["findings"][0]["status"] == "moved_line"
    assert compared["findings"][0]["matching_lines"] == [3]
    assert not (repo / "must-not-execute").exists()


@pytest.mark.parametrize("path", ["    recuado.py", " um.py", "\trecuado.py", "\n    - item.py"])
def test_leading_spaces_do_not_change_the_list_structure(report, path):
    """Four spaces after a list marker would start a code block in the rendered report."""
    report["coverage"]["submitted"] = [path]
    report["limitations"] = [path]
    report["summary"] = path
    lines = markdown(report).splitlines()
    opened = [line for line in lines if line.startswith(("- &#32;", "&#32;"))]
    assert len(opened) == 3
    assert not any(line.lstrip().startswith("-  ") for line in lines)


def test_ordinary_list_items_keep_their_text(report):
    assert "- src/a\\.py\n" in markdown(report) and "&#32;" not in markdown(report)
