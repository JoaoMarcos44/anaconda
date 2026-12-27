"""Comparisons of saved quotes follow the current scope without recording a private destination."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from anaconda_harness import cli, inspection, ledger, moved_profile, policy, snapshot, terminal, theme
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.reporting import compare_evidence


def _public(value, marks):
    data = value if isinstance(value, bytes) else str(value).encode()
    if any(mark.encode() in data for mark in marks):
        pytest.fail("A private marker was retained or displayed")


@pytest.fixture(params=["pt", "en"])
def moved(tmp_path, monkeypatch, request):
    lang = request.param
    monkeypatch.setenv("ANACONDA_LANG", lang)
    tag, end = ("[privado]", "[/privado]") if lang == "pt" else ("[private]", "[/private]")
    marks = [uuid4().hex for _ in range(3)]
    repo = tmp_path / "Loja"
    old = {"src/total.py": "total = 5\n", "src/rate.py": "rate = 2\n", "src/data.py": "units = 3\n"}
    before = fixture_repository(repo, old, "Original")
    profile = repo / ".anaconda"
    policy.set_policy(profile, repo, ["src"], [], False)
    stored = ledger.save(profile, {
        "repository": str(repo), "model": "fixture", "scope": "src", "commit": before,
        "coverage": {"submitted": list(old), "skipped": {}},
        "findings": [{"path": "src/total.py", "line": 1, "quote": "total = 5",
                      "observation": "Total", "recommendation": "Check total.",
                      "references": [
                          {"path": "src/rate.py", "line": 1, "quote": "rate = 2", "role": "context"},
                          {"path": "src/data.py", "line": 1, "quote": "units = 3", "role": "definition"},
                      ]}],
    })
    markdown = inspection.audit_markdown(profile, stored)
    # A different synthetic HEAD with the original worktree still present.
    second = tmp_path / "second"
    head = fixture_repository(second, {**old, "src/total.py": "# current\ntotal = 5\n",
                                      "src/data.py": old["src/data.py"] + f"# {tag}{marks[1]}{end}\n",
                                      f"src/{tag}{marks[2]}.py": "count = 2\n",
                                      "src/public.py": "units = 4\n"}, "Current")
    (repo / ".git").rename(tmp_path / "initial")
    (second / ".git").rename(repo / ".git")
    destination = repo.rename(tmp_path / (tag + marks[0]))
    profile = destination / ".anaconda"
    moved_profile.adopt(profile, moved_profile.origin(profile))
    policy.set_policy(profile, destination, ["src"], ["src/rate.py"], False)
    monkeypatch.chdir(destination)
    return lang, marks, profile, stored, head, markdown


def test_compare_saved_quotes_uses_public_files_in_current_head(moved, capsys):
    lang, marks, profile, stored, head, _ = moved
    args = ["--repo", ".", "--compare", stored["audit_id"], "--ledger-dir", ".anaconda", "--format", "json"]
    original = (profile / "review-ledger.sqlite3").read_bytes()
    assert cli.main(args) == 1
    out, err = capsys.readouterr()
    _public(out + err, marks)
    assert not out and "--authorized" in err
    assert cli.main([*args, "--authorized"]) == 0
    out, err = capsys.readouterr()
    _public(out + err, marks)
    assert not err
    result = json.loads(out)
    assert result["original_commit"] == stored["commit"] != head == result["current_commit"]
    assert result["repository"] == "[caminho oculto]"
    assert result["coverage"]["submitted"] == ["src/public.py", "src/total.py"]
    assert result["coverage"]["skipped"] == {"policy": 1, "privacy_path": 1, "privacy": 1}
    item, = result["findings"]
    assert item["status"] == "moved_line" and item["matching_lines"] == [2]
    assert [(r["status"], r["matching_lines"], r["matching_occurrences"]) for r in item["references"]] == [
        ("out_of_coverage", [], 0), ("out_of_coverage", [], 0)]
    assert (profile / "review-ledger.sqlite3").read_bytes() == original
    policy.set_policy(profile, Path.cwd(), ["src"], ["src/total.py"], False)
    assert cli.main([*args, "--authorized"]) == 0
    out, err = capsys.readouterr()
    _public(out + err, marks)
    updated = json.loads(out)
    assert not err and updated["coverage"]["submitted"] == ["src/public.py", "src/rate.py"]
    current, = updated["findings"]
    assert current["status"] == "out_of_coverage" and current["matching_lines"] == []
    assert [r["status"] for r in current["references"]] == ["same_line", "out_of_coverage"]
    assert ledger.load(profile, stored["audit_id"]) == stored

    policy.set_policy(profile, Path.cwd(), ["src/total.py"], [], False)
    assert cli.main([*args, "--authorized"]) == 1
    out, err = capsys.readouterr()
    _public(out + err, marks)
    assert not out and ("fora da política" if lang == "pt" else "outside the policy") in err


@pytest.mark.parametrize("rich", [False, True])
def test_console_compare_does_not_keep_private_names(moved, capsys, monkeypatch, rich):
    monkeypatch.setattr(theme, "mode", lambda *args: theme.Mode(rich=rich, width=120))
    lang, marks, _, stored, _, _ = moved
    session = terminal.Session(repo=Path("."), scope="src", data_dir=Path(".anaconda"))
    verb = "/comparar" if lang == "pt" else "/compare"
    session.execute(verb + " " + stored["audit_id"])
    out, err = capsys.readouterr()
    _public(vars(session.git_cache), marks)
    _public((out, err, session.transcript), marks)
    assert not err and "src/total.py" in out
    assert ("mudou de linha" if lang == "pt" else "moved line") in out.replace("_", " ")
    missing = "fora da cobertura" if lang == "pt" else "out of coverage"
    rows = out.replace("_", " ").splitlines()
    if rich:
        for path in ("src/rate.py", "src/data.py"):
            assert any(path in row and missing in row for row in rows)
    else:
        assert sum(row.endswith(missing) for row in rows) == 2


def test_export_preserves_sealed_origin_across_private_move(moved, capsys, tmp_path):
    lang, marks, profile, stored, _, markdown = moved
    original = (profile / "review-ledger.sqlite3").read_bytes()
    _public(original, marks)
    args = ["--report", stored["audit_id"], "--ledger-dir", ".anaconda", "--format"]
    assert cli.main([*args, "json"]) == 0
    out, err = capsys.readouterr()
    _public(out + err, marks)
    assert not err and json.loads(out) == stored
    assert cli.main([*args, "markdown"]) == 0
    out, err = capsys.readouterr()
    _public(out + err, marks)
    assert not err and out == markdown + "\n"
    assert "## Escopo e cobertura" in out and stored["commit"] in out and r"total \= 5" in out
    target = tmp_path / "result.md"
    inspection.export_report(profile, Path.cwd(), stored["audit_id"], target, directory=Path.cwd())
    assert target.read_bytes() == markdown.encode()
    assert (profile / "review-ledger.sqlite3").read_bytes() == original

    session = terminal.Session(repo=Path("."), scope="src", data_dir=Path(".anaconda"))
    session.execute(("/relatorio " if lang == "pt" else "/report ") + stored["audit_id"])
    out, err = capsys.readouterr()
    _public((out, err), marks)
    assert not err and ("Relatório de revisão estática" if lang == "pt" else "Static review report") in out
    session.execute(("/exportar " if lang == "pt" else "/export ") + stored["audit_id"] + " current.md")
    out, err = capsys.readouterr()
    _public((out, err, session.transcript), marks)
    assert not err and Path("current.md").read_bytes() == markdown.encode()
    assert (profile / "review-ledger.sqlite3").read_bytes() == original
    _public(vars(session.git_cache), marks)


def test_private_names_do_not_displace_public_files_in_a_bounded_comparison(tmp_path, capsys):
    repo = tmp_path / "project"
    profile = repo / ".anaconda"
    mark = uuid4().hex
    private = {f"src/[private]{mark}{i}.py": "amount = 4" for i in range(snapshot.MAX_FILES)}
    fixture_repository(repo, {**private, "src/visible.py": "amount = 4"}, "Public and private")
    record = ledger.save(profile, {"repository": str(repo), "commit": "a" * 40, "scope": "src",
                                   "model": "fixture", "findings": []})
    assert cli.main(["--repo", str(repo), "--authorized", "--compare", record["audit_id"],
                     "--ledger-dir", str(profile)]) == 0
    out, err = capsys.readouterr()
    _public(out + err, [mark])
    assert not err and json.loads(out)["coverage"] == {
        "submitted": ["src/visible.py"], "skipped": {"privacy_path": len(private)}}


def test_legacy_snapshot_never_matches_a_newly_private_source(tmp_path):
    path = "src/calc.py"
    report = {"repository": str(tmp_path), "scope": "src", "commit": "a" * 40,
              "findings": [{"path": path, "line": 1, "quote": "total = 4"}]}
    private = "total = 4\n# [private]note[/private]"
    current = snapshot.Snapshot(tmp_path, "b" * 40, "src", {path: private}, {"binary": 1})
    result = compare_evidence(report, current)
    item, = result["findings"]
    assert (item["status"], item["matching_lines"], item["matching_occurrences"]) == ("out_of_coverage", [], 0)
    assert result["coverage"] == {"submitted": [], "skipped": {"binary": 1, "privacy": 1}}
    assert current.files == {path: private} and current.skipped == {"binary": 1}
