"""Offline, source-only investigations against synthetic commits."""
import hashlib
import json
from pathlib import PurePosixPath

import pytest

from anaconda_harness import cli, codex, investigations, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.integrity import verify_seal
from anaconda_harness.ledger import load
from anaconda_harness.policy import set_policy
from anaconda_harness.reader import read_source


@pytest.fixture
def mixed(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    files = {
        "src/Conta.java": "class Conta {\n    int valor() {\n        return 7;\n    }\n}\n",
        "src/lib.rs": "\ufeffpub fn dobro(n: i32) -> i32 {\r\n    n * 2\r\n}\r\n",
        "src/item.kt": 'fun titulo() = "marcador local á"\n',
        "src/mod.vbs": "Function Dobro(n)\n  Dobro = n * 2\nEnd Function\n",
        "src/custo.py": "def custo(n):\n    assert n >= 0\n    return n\n",
        "src/calc.cxx": "int custo() { return 6; }\n",
        "src/rules.json": '{"data": "fixture"}\n',
        "src/old.rs": "BINARY\0BLOCKED",
        "src/config.rs": 'password = "synthetic-example-value"\n',
        "src/ignored.rs": "fn oculto() {}\n",
        "extra/foreign.rs": "fn externo() {}\n",
    }
    commit = fixture_repository(repo, files, "Mixed sources")
    profile = tmp_path / "ledger"
    set_policy(profile, repo, ["src"], ["src/ignored.rs"], False)
    monkeypatch.setattr(codex, "native", lambda *a, **kw: pytest.fail("local analysis called a model"))
    (repo / "src/lib.rs").write_text("worktree only", encoding="utf8")
    return repo, profile, files, commit


def _run(capsys, repo, profile, args, scope="src", *, raw=False):
    code = cli.main(["--ledger-dir", str(profile), "--repo", str(repo), "--scope", scope, "--authorized", *args])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return captured.out if raw else json.loads(captured.out)


def test_mixed_local_investigation_records_exact_source_identity(mixed, capsys):
    repo, profile, files, commit = mixed
    report = _run(capsys, repo, profile, ["--analyze", "--include-config", "--format", "json"])
    assert report["commit"] == commit and report["method"] == "static_source"
    rows = {item["path"]: item for item in report["forensics"]["files"]}
    expected = {"src/Conta.java", "src/lib.rs", "src/item.kt", "src/custo.py", "src/calc.cxx", "src/mod.vbs"}
    assert set(rows) == set(report["coverage"]["scanned"]) == expected
    assert report["forensics"]["languages"] == {"Java": 1, "Rust": 1, "Kotlin": 1, "Python": 1, "C++": 1, "VBScript": 1}
    for path, entry in rows.items():
        assert entry["sha256"] == hashlib.sha256(files[path].encode()).hexdigest()
        assert entry["bytes"] == len(files[path].encode())
    assert rows["src/lib.rs"]["lines"] == 3 and rows["src/custo.py"]["mode"] == "python_ast"
    assert rows["src/mod.vbs"]["mode"] == "text"
    assert report["coverage"]["analyzed_bytes"] == sum(len(files[path].encode()) for path in expected)
    assert report["coverage"]["submitted"] == [] and report["resource_usage"]["provider_calls"] == 0
    assert report["coverage"]["skipped"]["binary"] == report["coverage"]["skipped"]["privacy"] == 1
    assert report["resource_usage"]["ast_parses"] == 1 and report["cyclomatic_complexity"]["total"] == 1
    assert [(item["path"], item["rule_id"]) for item in report["findings"]] == [("src/custo.py", "ANA104")]
    # The policy itself records its deny pattern. No evidence or plan may mention the excluded file.
    evidence = json.dumps({k: v for k, v in report.items() if k != "policy"}, ensure_ascii=False)
    assert not any(s in evidence for s in
                   ("pub fn dobro", "marcador local", "synthetic-example-value", "worktree only", "ignored.rs"))
    assert "synthetic-example-value" not in json.dumps(report)
    stored = load(profile, report["audit_id"])
    assert verify_seal(stored)["status"] == "verified"
    stored["forensics"]["files"][0]["lines"] += 1
    with pytest.raises(ValueError, match="integridade"):
        verify_seal(stored)
    stored.pop("evidence_seal")
    with pytest.raises(ValueError, match="Selo"):
        verify_seal(stored)


def test_source_aliases_reports_and_budget(mixed, capsys):
    repo, profile, files, _ = mixed
    path = "src/lib.rs"
    size = len(files[path].encode())
    report = _run(capsys, repo, profile, ["--forensic", "--review-bytes", str(size - 1)], path)
    assert report["coverage"]["scanned"] == [] and report["forensics"]["files"] == []
    assert report["selection_status"] == "partial"
    assert report["coverage"]["skipped"]["review_budget"] == 1
    exact = _run(capsys, repo, profile, ["--analyze", "--review-bytes", str(size)], path)
    assert exact["coverage"]["scanned"] == [path] and exact["coverage"]["analyzed_bytes"] == size
    assert not exact["findings"] and not exact["rule_ids"]
    markdown = _run(capsys, repo, profile, ["--forense", "--format", "markdown"], path, raw=True)
    assert "Rust" in markdown and hashlib.sha256(files[path].encode()).hexdigest() in markdown
    assert "Arquivos analisados localmente" in markdown
    text = _run(capsys, repo, profile, ["forense"], path, raw=True)
    assert "Rust" in text and path in text and "No Python files" not in text
    assert "0 local rule findings" not in text and "No source code was executed" in text


def test_index_search_and_read_agree_on_language_coverage(mixed, capsys):
    repo, profile, _, _ = mixed
    index = _run(capsys, repo, profile, ["--index"])
    assert index["languages"]["Rust"] == 3 and index["languages"]["C++"] == 1
    assert {item["path"] for item in index["files"]} >= {"src/lib.rs", "src/calc.cxx"}
    result = _run(capsys, repo, profile, ["--search", "custo"])
    assert "src/calc.cxx" in {item["path"] for item in result["results"]}
    assert read_source(repo, "src", "src/calc.cxx", profile)["path"] == "src/calc.cxx"


def test_language_fairness_precedes_the_file_cap(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    files = {f"src/a{i:03}.py": "pass\n" for i in range(snapshot.MAX_FILES + 4)}
    files["src/z.rs"] = "fn ultima() { }\n"
    fixture_repository(repo, files, "Languages")
    report = _run(capsys, repo, profile, ["--analyze"])
    assert "src/z.rs" in report["coverage"]["scanned"]
    assert len(report["coverage"]["scanned"]) == snapshot.MAX_FILES
    assert report["coverage"]["skipped"]["file_limit"] == 5
    assert report["forensics"]["eligible_languages"] == {"Python": snapshot.MAX_FILES + 4, "Rust": 1}


def test_build_and_style_files_do_not_push_out_the_code_that_rules_check(tmp_path, capsys):
    """The package has the finding. Its files are larger than the makefiles and pages around it."""
    files = {f"certs/{n:02}/Makefile": "all:\n\ttrue\n" for n in range(16)}
    files |= {f"docs/{n:02}/page.html": "<p>text</p>\n" for n in range(8)}
    files |= {f"docs/{n:02}/style.css": "p { margin: 0 }\n" for n in range(8)}
    files |= {f"shop/part{n:02}.py": f"def part{n:02}(value):\n    return value + {n}\n" for n in range(24)}
    files["shop/orders.py"] = "def order(total):\n    assert total > 0\n    return total\n" + "# note\n" * 40
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, files, "build files")
    report = _run(capsys, repo, profile, ["--analyze"], scope=".")
    assert [(item["rule_id"], item["path"], item["line"]) for item in report["findings"]] == [("ANA104", "shop/orders.py", 2)]
    scanned = report["coverage"]["scanned"]
    assert len(scanned) == snapshot.MAX_FILES and sum(path.endswith(".py") for path in scanned) == 25
    assert {PurePosixPath(path).suffix for path in scanned} == {"", ".html", ".css", ".py"}


def test_explicit_python_rule_remains_scoped_to_python(mixed, capsys):
    repo, profile, _, _ = mixed
    report = _run(capsys, repo, profile, ["--analyze", "--rule", "ANA104"])
    assert report["method"] == "static_ast" and report["coverage"]["scanned"] == ["src/custo.py"]
    assert report["resource_usage"]["ast_parses"] == 1


def test_investigation_target_reserves_the_exact_rust_blob(mixed, capsys):
    repo, profile, files, _ = mixed
    path = "src/lib.rs"
    size = len(files[path].encode())
    case = investigations.create(profile, repo / "src", "src", authorized=True, hypothesis="Conferir a origem",
                                 contract="Preservar o commit", budgets={"analyzed_bytes": size, "total_tokens": 1})
    investigations.update(profile, repo, case["id"], {"type": "set", "fields": {"targets": [path]}},
                          request_id="rust")
    args = ["--case-id", case["id"], "--forensic"]
    report = _run(capsys, repo, profile, args)
    assert report["coverage"]["scanned"] == [path] and report["selection_status"] == "partial"
    state = investigations.resume(profile, repo / "src", case["id"])
    assert state["budget_status"]["analyzed_bytes"]["remaining"] == 0
    assert state["budget_status"]["total_tokens"]["remaining"] == 1
    assert not state["attempts"] and state["audits"][0]["coverage"]["scanned"] == [path]
    assert cli.main(["--repo", str(repo), "--ledger-dir", str(profile), "--authorized", *args]) == 1
    assert "analyzed_bytes" in capsys.readouterr().err


def test_eligible_filenames_are_literal_and_configs_stay_separate(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "ledger"
    names = ["src/Dockerfile", "src/Makefile", "src/app/[id]/page.tsx", "src/CMakeLists.txt"]
    fixture_repository(repo, {**dict.fromkeys(names, "# sample\n"), "src/README.md": "# docs\n",
                              "src/.env": "example\n", "src/app.dll": "data\n"}, "Literal sources")
    report = _run(capsys, repo, profile, ["--forensic"])
    assert set(report["coverage"]["scanned"]) == set(names)
    assert report["coverage"]["skipped"] == {"extension": 2, "hidden": 1}
    assert not report["findings"] and not report["rule_ids"]
    assert read_source(repo, "src", "src/Makefile", profile)["lines"] == ["# sample"]
    assert not _run(capsys, repo, profile, ["--forensic", "--format", "sarif"])["runs"][0]["results"]
