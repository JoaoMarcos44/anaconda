"""Recheck selected local evidence by exact bytes, including reports with no rule findings."""
import hashlib
import json
import subprocess

import pytest

from anaconda_harness import cli, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import load
from anaconda_harness.policy import set_policy
from anaconda_harness.reporting import compare_evidence


def _commit(repo):
    for args in (["add", "--", "src"],
                 ["-c", "user.name=Example", "-c", "user.email=fixture@example.invalid",
                  "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-q", "-m", "Changed"]):
        subprocess.run([snapshot._git_executable(), "-C", str(repo), *args], env=snapshot._environment(),
                       timeout=15, check=True, capture_output=True)


def _run(repo, profile, *args):
    result = []
    assert cli.main(["--authorized", "--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile),
                     *args], on_json=result.append) == 0
    return result[0]


def test_no_findings_still_compare_worktree_and_committed_sources(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "ledger"
    old = "fn valor() -> u8 {\r\n  2\r\n}\r\n"
    new = old.replace("\r\n", "\n")
    files = {"src/a.rs": old, "src/B.java": "class B {}\n", "src/other.py": "pass\n"}
    before = fixture_repository(repo, files, "Original source")
    report = _run(repo, profile, "--forense", "--language=Rust,Java")
    assert not report["findings"]
    audit = report["audit_id"]
    (repo / "src/a.rs").write_bytes(new.encode())
    same = _run(repo, profile, "--compare", audit)
    assert same["original_commit"] == same["current_commit"] == before
    assert same["source_comparison"]["unchanged"] == 2
    _commit(repo)
    changed = _run(repo, profile, "--compare", audit)
    assert changed["current_commit"] != before
    assert not changed["findings"]
    assert changed["source_comparison"] == {
        "unchanged": 1, "changed": 1, "unavailable": 0,
        "files": [{"path": p, "status": "changed" if p.endswith(".rs") else "unchanged",
                   "original_sha256": hashlib.sha256(files[p].encode()).hexdigest(),
                   "current_sha256": hashlib.sha256((new if p.endswith(".rs") else files[p]).encode()).hexdigest()}
                  for p in ("src/B.java", "src/a.rs")]}
    assert "other.py" not in json.dumps(changed)
    assert "fn valor" not in json.dumps(changed)
    assert load(profile, audit) == report
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/comparar " + audit)
    out = capsys.readouterr().out
    assert "SHA-256" in out and "src/a.rs" in out and "alterado" in out.casefold()


def test_changed_privacy_and_denied_paths_do_not_leak_into_comparison(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "ledger"
    fixture_repository(repo, {"src/ok.rs": "fn a() {}\n", "src/deny.rs": "fn b() {}\n",
                              "src/private.rs": "fn c() {}\n"}, "Scope")
    report = _run(repo, profile, "--forensic")
    (repo / "src/private.rs").write_text('password = "synthetic-example-value"\n', encoding="utf-8")
    _commit(repo)
    set_policy(profile, repo, ["src"], ["src/deny.rs"], False)
    current = _run(repo, profile, "--compare", report["audit_id"])
    data = current["source_comparison"]
    assert data["unchanged"] == 1 and data["unavailable"] == 2 and not data["changed"]
    assert [row["path"] for row in data["files"]] == ["src/ok.rs"]
    assert not any(x in json.dumps(current) for x in ("synthetic-example-value", "deny.rs", "private.rs"))


@pytest.mark.parametrize("row", [
    {"path": "src/lib.rs", "sha256": "not-digest"},
    {"path": "../lib.rs", "sha256": "1" * 64},
    {"path": "another/lib.rs", "sha256": "1" * 64},
    {"path": "src/lib.rs", "sha256": None},
])
def test_invalid_inventory_cannot_be_compared(tmp_path, row):
    report = {"repository": str(tmp_path), "commit": "a" * 40, "scope": "src", "method": "static_source",
              "provider": "local", "findings": [], "forensics": {"files": [row]}}
    with pytest.raises(ValueError):
        compare_evidence(report, snapshot.Snapshot(tmp_path, "b" * 40, "src", {}, {}))


def test_reports_and_revision_hashes_keep_physical_lines_separate_from_exact_bytes(tmp_path):
    from anaconda_harness import i18n, reporting

    repo, profile = tmp_path / "repo", tmp_path / "profile"
    files = {"src/apenas.py": "#", "src/índice.py": "\ufeff# café\u2028norte\r\nvalor = 7\r# fim",
             "src/normal.py": "# café\n", "src/vazio.py": ""}
    fixture_repository(repo, files, "Amostra")
    report = _run(repo, profile, "--forensic")
    entries = {row["path"]: row for row in report["forensics"]["files"]}
    expected = {"src/apenas.py": 1, "src/índice.py": 3, "src/normal.py": 1, "src/vazio.py": 0}
    assert {path: row["lines"] for path, row in entries.items()} == expected
    for path, source in files.items():
        raw = source.encode("utf-8")
        assert entries[path]["bytes"] == len(raw)
        assert entries[path]["sha256"] == hashlib.sha256(raw).hexdigest()
    for language, one, plural in (("pt", "linha", "linhas"), ("en", "line", "lines")):
        with i18n.using(language):
            rendered = reporting.markdown(report, screen=True)
            assert f" · 1 {one} · 1 byte\n" in rendered
            assert f" · 0 {plural} · 0 bytes\n" in rendered
            assert f" · 3 {plural} · {len(files['src/índice.py'].encode())} bytes\n" in rendered
    (repo / "src/índice.py").write_bytes(files["src/índice.py"].replace("\r\n", "\n").encode())
    (repo / "src/normal.py").write_bytes("# cafe\u0301\n".encode())
    (repo / "src/apenas.py").write_bytes(b"# caf\xe9")
    _commit(repo)
    comparison = _run(repo, profile, "--compare", report["audit_id"])["source_comparison"]
    assert (comparison["unchanged"], comparison["changed"], comparison["unavailable"]) == (1, 2, 1)
    assert {row["path"]: row["status"] for row in comparison["files"]} == {
        "src/vazio.py": "unchanged", "src/normal.py": "changed", "src/índice.py": "changed"}
    assert load(profile, report["audit_id"]) == report
