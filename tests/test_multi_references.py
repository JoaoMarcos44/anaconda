"""Multiple quoted locations through the public audit, export and comparison flows."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import providers
from anaconda_harness import claude_code, cli, codex
from anaconda_harness.inspection import inspect_report
from anaconda_harness.provenance import Reply
from anaconda_harness.reporting import compare_evidence
from anaconda_harness.snapshot import Snapshot


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def commit(repo):
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "fixture")


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    sources = {
        "src/producer.py": "def issue(data):\n    return transform(data)\n",
        "src/consumer.py": "def transform(data):\n    return data.upper()\n",
        "src/third.py": 'def config():\n    return "<tag>[x]"\n',
        "src/skipped.py": "def skipped():\n    return 99\n#" + "x" * 12000 + "\n",
        "outside.py": "def outside(): pass\n",
    }
    for path, source in sources.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    commit(repo)
    return repo, tmp_path / "ledger"


@pytest.fixture
def answer():
    return {"summary": "Synthetic review", "limitations": [], "findings": [{
        "path": "src/producer.py", "line": 2, "quote": "return transform(data)",
        "observation": "The value may flow unchecked.", "recommendation": "Validate the value.",
        "references": [
            {"role": "sink", "path": "src/consumer.py", "line": 2, "quote": "return data.upper()"},
            {"role": "definition", "path": "src/consumer.py", "line": 1, "quote": "def transform(data):"},
            {"role": "context", "path": "src/third.py", "line": 2, "quote": 'return "<tag>[x]"'},
        ],
    }]}


def audit(project, answer, monkeypatch, capsys, *, provider="codex", budget=None, extra=()):
    repo, profile = project
    supplied = []

    def reply(files, model, *args, **kwargs):
        supplied.append(files.copy())
        return Reply(json.dumps(answer), None, {"reported_model": model})

    monkeypatch.setattr(providers.codex, "review", reply)
    monkeypatch.setattr(providers.claude_code, "review", reply)
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--provider", provider, "--model", "fixture-model"]
    if budget is not None:
        args += ["--budget-tokens", str(budget)]
    args.extend(extra)
    result = []
    code = cli.main(args, on_json=result.append)
    output = capsys.readouterr()
    return code, result, output.err, supplied


def test_references_schema_is_strict_and_shared_by_native_clients():
    schema = json.loads(Path(codex.SCHEMA).read_text(encoding="utf-8"))
    assert claude_code.SCHEMA == codex.SCHEMA
    finding = schema["properties"]["findings"]["items"]
    assert set(finding["required"]) == set(finding["properties"])
    references = finding["properties"]["references"]
    assert references["type"] == "array"
    entry = references["items"]
    assert entry["additionalProperties"] is False
    assert set(entry["required"]) == set(entry["properties"]) == {"role", "path", "line", "quote"}
    assert set(entry["properties"]["role"]["enum"]) == {"source", "sink", "guard", "call", "definition", "context"}
    assert '"references"' in claude_code.audit_prompt({"src/a.py": "pass\n"})


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_audit_roundtrip_inspection_and_markdown_include_all_references(project, answer, monkeypatch, capsys, provider):
    repo, profile = project
    code, results, error, supplied = audit(project, answer, monkeypatch, capsys, provider=provider)
    assert code == 0, error
    report = results[0]
    refs = answer["findings"][0]["references"]
    assert report["findings"][0]["references"] == refs
    assert {"src/producer.py", "src/consumer.py", "src/third.py"} <= set(supplied[0])
    recalled = []
    assert cli.main(["--report", report["audit_id"], "--ledger-dir", str(profile)], on_json=recalled.append) == 0
    assert recalled[0] == report
    evidence = inspect_report(profile, repo, report["audit_id"], "evidencias")["evidencias"][0]
    assert evidence["references"] == refs and evidence["path"] == "src/producer.py"
    assert cli.main(["--report", report["audit_id"], "--ledger-dir", str(profile), "--format", "markdown"]) == 0
    rendered = capsys.readouterr().out
    assert "Referências adicionais" in rendered and "sink" in rendered
    assert "src/consumer\\.py" in rendered and "return data\\.upper" in rendered
    assert "&lt;tag&gt;\\[x\\]" in rendered and "<tag>" not in rendered


@pytest.mark.parametrize("mutation", [
    "wrong_quote", "outside_scope", "not_selected", "invalid_role", "not_list", "extra_field", "bool_line",
])
def test_invalid_or_unselected_references_block_entire_audit(project, answer, monkeypatch, capsys, mutation):
    finding = answer["findings"][0]
    refs = finding["references"]
    if mutation == "wrong_quote":
        refs[0]["quote"] = "different text"
    elif mutation == "outside_scope":
        refs[0].update(path="outside.py", line=1, quote="def outside(): pass")
    elif mutation == "not_selected":
        refs[0].update(path="src/skipped.py", line=2, quote="return 99")
    elif mutation == "invalid_role":
        refs[0]["role"] = "invented"
    elif mutation == "not_list":
        finding["references"] = None
    elif mutation == "extra_field":
        refs[0]["unexpected"] = "value"
    else:
        refs[0]["line"] = True
    code, results, error, supplied = audit(project, answer, monkeypatch, capsys, budget=4000)
    assert code == 1 and not results and error
    assert supplied and "src/skipped.py" not in supplied[0]


@pytest.mark.parametrize("mutation", ["wrong_line", "duplicate_primary", "duplicate_reference", "too_many"])
def test_a_wrong_line_number_or_a_repeated_reference_does_not_lose_the_audit(project, answer, monkeypatch, capsys, mutation):
    finding = answer["findings"][0]
    expected = deepcopy(finding["references"])
    refs = finding["references"]
    if mutation == "wrong_line":
        refs[0]["line"] = 1
    elif mutation == "duplicate_primary":
        refs.append({"role": "context", "path": finding["path"], "line": finding["line"], "quote": finding["quote"]})
    elif mutation == "duplicate_reference":
        refs.append({**refs[0], "role": "source"})
    else:
        refs.extend(deepcopy(refs) * 2)
    code, results, error, _ = audit(project, answer, monkeypatch, capsys)
    assert code == 0, error
    assert results[0]["findings"][0]["references"] == expected
    assert bool(results[0]["limitations"]) == (mutation == "wrong_line")


def test_identity_preserves_legacy_history_and_distinguishes_reference_sets(project, answer, monkeypatch, capsys):
    _, profile = project
    legacy = deepcopy(answer)
    del legacy["findings"][0]["references"]
    code, results, error, _ = audit(project, legacy, monkeypatch, capsys)
    assert code == 0, error
    legacy_id = results[0]["findings"][0]["finding_id"]
    assert cli.main(["--transition", legacy_id, "--to", "UNDER_REVIEW", "--note", "reviewing",
                     "--ledger-dir", str(profile)]) == 0
    capsys.readouterr()

    empty = deepcopy(legacy)
    empty["findings"][0]["references"] = []
    code, results, error, _ = audit(project, empty, monkeypatch, capsys)
    assert code == 0, error
    assert results[0]["findings"][0]["finding_id"] == legacy_id

    code, results, error, _ = audit(project, answer, monkeypatch, capsys)
    assert code == 0, error
    multi_id = results[0]["findings"][0]["finding_id"]
    assert multi_id != legacy_id
    reordered = deepcopy(answer)
    reordered["findings"][0]["references"].reverse()
    code, results, error, _ = audit(project, reordered, monkeypatch, capsys)
    assert code == 0, error
    assert results[0]["findings"][0]["finding_id"] == multi_id
    changed = deepcopy(answer)
    changed["findings"][0]["references"][0]["role"] = "source"
    code, results, error, _ = audit(project, changed, monkeypatch, capsys)
    assert code == 0, error
    changed_id = results[0]["findings"][0]["finding_id"]
    assert changed_id not in {legacy_id, multi_id}
    states = []
    for finding_id in (legacy_id, multi_id, changed_id):
        assert cli.main(["--status", finding_id, "--ledger-dir", str(profile)], on_json=states.append) == 0
    assert [state["state"] for state in states] == ["UNDER_REVIEW", "HYPOTHESIS", "HYPOTHESIS"]


def test_only_the_first_eight_distinct_references_are_kept(project, answer, monkeypatch, capsys):
    quotes = ["return data.upper()", "data.upper()", "upper()", "return data", "data.upper", "return", "data", "upper"]
    references = [{"role": "context", "path": "src/consumer.py", "line": 2, "quote": quote} for quote in quotes]
    answer["findings"][0]["references"] = references
    code, results, error, _ = audit(project, answer, monkeypatch, capsys)
    assert code == 0, error
    assert len(results[0]["findings"][0]["references"]) == 8
    references.append({"role": "context", "path": "src/consumer.py", "line": 2, "quote": "()"})
    code, results, error, _ = audit(project, answer, monkeypatch, capsys)
    assert code == 0, error
    assert results[0]["findings"][0]["references"] == references[:8]


def test_references_use_committed_lines_not_dirty_worktree(project, answer, monkeypatch, capsys):
    repo, _ = project
    (repo / "src/consumer.py").write_text('def transform(data):\n    return "dirty"\n', encoding="utf-8")
    code, _, error, _ = audit(project, answer, monkeypatch, capsys)
    assert code == 0, error
    answer["findings"][0]["references"][0]["quote"] = 'return "dirty"'
    code, results, _, _ = audit(project, answer, monkeypatch, capsys)
    assert code == 1 and not results


def test_compare_reports_each_reference_independently_without_changing_manual_state(project, answer, monkeypatch, capsys):
    repo, profile = project
    code, results, error, _ = audit(project, answer, monkeypatch, capsys)
    assert code == 0, error
    report = results[0]
    finding_id = report["findings"][0]["finding_id"]
    assert cli.main(["--transition", finding_id, "--to", "UNDER_REVIEW", "--note", "reviewing",
                     "--ledger-dir", str(profile)]) == 0
    capsys.readouterr()
    (repo / "src/consumer.py").write_text("# moved\ndef transform(data, /):\n    return data.upper()\n", encoding="utf-8")
    (repo / "src/third.py").unlink()
    commit(repo)
    compared = []
    assert cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
                     "--compare", report["audit_id"]], on_json=compared.append) == 0
    item = compared[0]["findings"][0]
    assert item["status"] == "same_line"
    assert [(ref["role"], ref["status"], ref["matching_lines"]) for ref in item["references"]] == [
        ("sink", "moved_line", [3]), ("definition", "evidence_changed", []), ("context", "out_of_coverage", []),
    ]
    states = []
    assert cli.main(["--status", finding_id, "--ledger-dir", str(profile)], on_json=states.append) == 0
    assert states[0]["state"] == "UNDER_REVIEW"


def test_compare_only_explicit_configs_outside_scope_when_present_in_snapshot(project, answer):
    repo, _ = project
    reference = {"role": "context", "path": "pyproject.toml", "line": 1, "quote": 'name = "fixture"'}
    report = {"repository": str(repo), "commit": "a" * 40, "scope": "src",
              "context_selection": {"configs": ["pyproject.toml"]},
              "findings": [{**answer["findings"][0], "references": [reference]}]}
    files = {"src/producer.py": "def issue(data):\n    return transform(data)\n",
             "pyproject.toml": 'name = "fixture"\n'}
    snapshot = Snapshot(repo, "b" * 40, "src", files, {})
    compared = compare_evidence(report, snapshot)
    assert compared["findings"][0]["references"][0]["status"] == "same_line"
    assert "pyproject.toml" in compared["coverage"]["submitted"]
    report["context_selection"]["configs"] = []
    compared = compare_evidence(report, snapshot)
    assert compared["findings"][0]["references"][0]["status"] == "out_of_coverage"
    assert "pyproject.toml" not in compared["coverage"]["submitted"]


def test_cli_compares_explicit_selected_config_outside_primary_scope(project, answer, monkeypatch, capsys):
    repo, profile = project
    config = repo / "pyproject.toml"
    config.write_text('name = "fixture"\n', encoding="utf-8")
    commit(repo)
    answer["findings"][0]["references"] = [
        {"role": "context", "path": "pyproject.toml", "line": 1, "quote": 'name = "fixture"'},
    ]
    code, results, error, selected = audit(project, answer, monkeypatch, capsys,
                                            extra=["--target", "src/producer.py", "--config-path", "pyproject.toml"])
    assert code == 0, error
    assert "pyproject.toml" in selected[0]
    config.write_text('# header\nname = "fixture"\n', encoding="utf-8")
    commit(repo)
    compared = []
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--compare", results[0]["audit_id"]]
    assert cli.main(args, on_json=compared.append) == 0
    reference = compared[0]["findings"][0]["references"][0]
    assert reference["status"] == "moved_line" and reference["matching_lines"] == [2]
