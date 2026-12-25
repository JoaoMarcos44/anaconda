"""Reading, planning and evidence use the same committed physical lines."""
from copy import deepcopy
from hashlib import sha256
import json
import re

import pytest

from anaconda_harness import cli, reader, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import load, save
from anaconda_harness.planning import plan
from anaconda_harness.reporting import compare_evidence
from anaconda_harness.terminal import Session


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    directory = tmp_path_factory.mktemp("physical-lines")
    repo = directory / "repo"
    files = {}
    main = ["# topo", "", "# bloco\fmais\x85texto\u2028final\u2029fim",
            "def registrar():", "    return resultado()", "", "valor = 1"]
    auxiliary = ["# apoio", "", "def resultado():", "    return 7"]
    for name, newline in (("lf", "\n"), ("crlf", "\r\n"), ("cr", "\r")):
        files[f"src/{name}/main.py"] = newline.join(main) + newline
        files[f"src/{name}/support.py"] = newline.join(auxiliary) + newline
    large = [f"# linha {number}" for number in range(1, 64)]
    large[0] = "# primeira\fcontinua"
    large[3] = ""
    files["src/grande.py"] = "\r".join(large) + "\r"
    commit = fixture_repository(repo, files, "Linhas sintéticas")
    return repo, directory / "perfil", files, commit


def finding(shape):
    return {
        "path": f"src/{shape}/main.py", "line": 5, "quote": "return resultado()",
        "observation": "O cálculo usa o resultado.", "recommendation": "Confira o resultado.",
        "references": [
            {"role": "definition", "path": f"src/{shape}/support.py", "line": 3, "quote": "def resultado():"},
            {"role": "context", "path": f"src/{shape}/main.py", "line": 7, "quote": "valor = 1"},
        ],
    }


@pytest.mark.parametrize("shape", ["lf", "crlf", "cr"])
def test_reader_pages_and_plan_agree_with_git_physical_lines(project, shape):
    repo, profile, files, commit = project
    scope = f"src/{shape}"
    path = f"{scope}/main.py"
    first = reader.read_source(repo, scope, path, profile, limit=2)
    second = reader.read_source(repo, scope, path, profile, start=first["next_line"], limit=2)
    third = reader.read_source(repo, scope, path, profile, start=second["next_line"], limit=2)
    last = reader.read_source(repo, scope, path, profile, start=third["next_line"], limit=2)
    assert first["commit"] == commit and first["total_lines"] == 7
    assert first["lines"] == ["# topo", ""] and first["next_line"] == 3
    assert second["lines"][1] == "def registrar():" and second["next_line"] == 5
    assert third["lines"] == ["    return resultado()", ""] and third["next_line"] == 7
    assert last["lines"] == ["valor = 1"] and last["next_line"] is None

    captured = snapshot.capture(repo, scope)
    expected = {key: value for key, value in files.items() if key.startswith(scope + "/")}
    assert captured.commit == commit and captured.files == expected
    assert {key: sha256(value.encode("utf-8")).hexdigest() for key, value in captured.files.items()} == {
        key: sha256(value.encode("utf-8")).hexdigest() for key, value in expected.items()}
    results = []
    assert cli.main(["--repo", str(repo), "--scope", scope, "--authorized", "--plan",
                     "--ledger-dir", str(profile)], on_json=results.append) == 0
    assert sum(module["line_count"] for module in results[0]["planning"]["modules"]) == 11


def test_console_next_page_uses_physical_line_numbers(project, capsys):
    repo, profile, _, _ = project
    session = Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/ler src/grande.py")
    first = capsys.readouterr().out
    assert re.search(r"(?m)^\s*60\s+│\s*# linha 60$", first)
    assert "/more to continue at line 61" in first
    session.execute("/mais")
    second = capsys.readouterr().out
    assert re.search(r"(?m)^\s*61\s+│\s*# linha 61$", second)
    assert re.search(r"(?m)^\s*63\s+│\s*# linha 63$", second)
    assert not re.search(r"(?m)^\s*64\s+│", second)


@pytest.mark.parametrize("shape", ["lf", "crlf", "cr"])
def test_multiple_citations_verify_and_compare_at_the_same_commit(project, shape):
    repo, _, files, commit = project
    scope = f"src/{shape}"
    captured = snapshot.capture(repo, scope)
    answer = {"summary": "Revisão local.", "limitations": [], "findings": [finding(shape)]}
    cli.verify(answer, captured.files)
    report = {"repository": str(repo), "scope": scope, "commit": commit, "findings": answer["findings"]}
    before = deepcopy(report)
    result = compare_evidence(report, captured)["findings"][0]
    assert result["status"] == "same_line" and result["matching_lines"] == [5]
    assert [(ref["status"], ref["matching_lines"]) for ref in result["references"]] == [
        ("same_line", [3]), ("same_line", [7])]
    assert captured.files == {key: value for key, value in files.items() if key.startswith(scope + "/")}
    assert report == before


@pytest.mark.parametrize("location", ["primary", "reference"])
def test_wrong_line_in_cr_file_is_rejected_and_comparison_reports_move(project, location):
    repo, _, _, commit = project
    captured = snapshot.capture(repo, "src/cr")
    item = finding("cr")
    if location == "primary":
        item["line"] = 1
        item["references"] = []
    else:
        item.update(line=1, quote="# topo")
        item["references"] = [item["references"][0]]
        item["references"][0]["line"] = 1
    answer = {"summary": "Revisão local.", "limitations": [], "findings": [item]}
    with pytest.raises(ValueError, match="não está no commit"):
        cli.verify(answer, captured.files)
    report = {"repository": str(repo), "scope": "src/cr", "commit": commit, "findings": [item]}
    result = compare_evidence(report, captured)["findings"][0]
    changed = result if location == "primary" else result["references"][0]
    assert changed["status"] == "moved_line"
    assert changed["matching_lines"] == ([5] if location == "primary" else [3])


@pytest.mark.parametrize("bad_quote", ["return\nresultado", "return\rresultado", "return\fresultado", "return\u2028resultado"])
def test_quote_validation_rules_are_unchanged(project, bad_quote):
    repo, _, _, _ = project
    captured = snapshot.capture(repo, "src/lf")
    item = finding("lf")
    item["quote"] = bad_quote
    with pytest.raises(ValueError, match="citação"):
        cli.verify({"summary": "Revisão local.", "limitations": [], "findings": [item]}, captured.files)


@pytest.mark.parametrize("shape", ["lf", "crlf", "separator"])
def test_budgeted_selection_uses_documented_physical_line_score(shape):
    if shape == "separator":
        files = {"a/f.py": "#A\fB\fC\n", "b/f.py": "#B\n#C\n"}
        expected = "b/f.py"
        counts = {"a": 1, "b": 2}
    else:
        newline = "\n" if shape == "lf" else "\r\n"
        files = {"a/f.py": newline.join(["#A", "#B", ""]), "b/f.py": "#C" + newline}
        expected = "a/f.py"
        counts = {"a": 2, "b": 1}

    def render(selected):
        return json.dumps(selected, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    budget = max(len(render({path: content}).encode("utf-8")) for path, content in files.items())
    selected, info = plan(files, budget, {}, render)
    modules = {module["module"]: module for module in info["modules"]}
    assert list(selected) == [expected]
    assert {name: module["line_count"] for name, module in modules.items()} == counts
    for module in modules.values():
        assert module["complexity"] == min(module["line_count"] / 200, 1)
        assert module["score"] == round(30 * module["criticality"] + 25 * module["complexity"] +
                                        30 * (1 - module["previous_coverage"]) + 15 * (1 - module["cost"]), 2)


def test_existing_stored_report_remains_unchanged_and_comparable(project):
    repo, profile, _, commit = project
    item = finding("lf")
    del item["references"]
    legacy = {"repository": str(repo), "scope": "src/lf", "commit": commit, "provider": "fixture",
              "model": "fixture-model", "started_at": "2026-01-01T00:00:00Z",
              "finished_at": "2026-01-01T00:01:00Z", "summary": "Relatório local.",
              "limitations": [], "findings": [item]}
    stored = save(profile, legacy)
    before = load(profile, stored["audit_id"])
    result = compare_evidence(before, snapshot.capture(repo, "src/lf"))["findings"][0]
    assert result["status"] == "same_line" and result["matching_lines"] == [5]
    assert load(profile, stored["audit_id"]) == before == stored
    assert "references" not in before["findings"][0]
