"""History displays recorded selection status without changing machine queries."""
import json

import pytest
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from anaconda_harness import cli, inspection, terminal
from anaconda_harness.console_ui import _ConsoleUI
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import _store, save


MISSING = object()


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("history-selection")
    repo, foreign = root / "repo", root / "foreign"
    commit = fixture_repository(repo, {"src/a.py": "value = 1\n", "other/b.py": "value = 2\n"}, "fixture")
    foreign_commit = fixture_repository(foreign, {"src/c.py": "value = 3\n"}, "foreign fixture")
    return repo, commit, foreign, foreign_commit


def audit(repo, commit, selection=MISSING, *, scope="src"):
    result = {"repository": str(repo), "commit": commit, "scope": scope, "provider": "fixture",
              "model": "fixture-model", "started_at": "2026-01-01T00:00:00Z",
              "finished_at": "2026-01-01T00:01:00Z", "summary": "Auditoria sintética",
              "findings": [], "limitations": [],
              "coverage": {"submitted": [f"{scope}/a.py"], "scanned": [f"{scope}/a.py"],
                           "skipped": {"limite": 1}}}
    if selection is not MISSING:
        result["selection_status"] = selection
    return result


def unseal_or_tamper(profile, audit_id, *, legacy=False):
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        raw = conn.execute("SELECT report_json FROM anaconda_audits WHERE audit_id=?", (audit_id,)).fetchone()[0]
        metadata = json.loads(raw)
        if legacy:
            del metadata["evidence_seal"]
            conn.execute("DELETE FROM anaconda_audit_seals WHERE audit_id=?", (audit_id,))
        else:
            metadata["selection_status"] = "selected_scope"
        conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?", (json.dumps(metadata), audit_id))


def cli_history(repo, profile):
    return cli.main(["/historico", "--repo", str(repo), "--ledger-dir", str(profile)])


def console_history(repo, profile, monkeypatch):
    console = _ConsoleUI({}, input=DummyInput(), output=DummyOutput())
    commands = iter(["/historico", "/sair"])
    monkeypatch.setattr(console, "read", lambda *args, **kwargs: next(commands))
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: console)
    return cli.main(["--console", "--repo", str(repo), "--ledger-dir", str(profile)])


@pytest.mark.parametrize("selection,label,legacy", [
    ("partial", "selection: partial", False),
    ("selected_scope", "selection: selected scope", False),
    (MISSING, "selection: not recorded", True),
    (None, "selection: not recorded", False),
    (True, "selection: not recorded", False),
    (["partial"], "selection: not recorded", False),
    ({"status": "partial"}, "selection: not recorded", False),
    ("complete", "selection: not recorded", False),
], ids=["partial", "scope", "legacy", "null", "boolean", "list", "object", "unknown-string"])
def test_history_labels_only_recorded_valid_selection(project, tmp_path, capsys, selection, label, legacy):
    repo, commit, _, _ = project
    profile = tmp_path / "profile"
    saved = save(profile, audit(repo, commit, selection))
    if legacy:
        unseal_or_tamper(profile, saved["audit_id"], legacy=True)

    assert cli_history(repo, profile) == 0
    output = capsys.readouterr()
    line, = [line for line in output.out.splitlines() if line.startswith(saved["audit_id"])]
    assert line.endswith("  " + label)
    assert output.err == ""
    machine_row, = inspection.history(profile, repo)
    assert set(machine_row) == {"audit_id", "repository", "commit", "scope", "provider", "model",
                                "started_at", "finished_at", "finding_count"}
    assert "selection_status" not in machine_row


def test_empty_history_suggests_a_local_analysis_in_the_right_interface(project, tmp_path, capsys):
    repo, _, _, _ = project
    profile = tmp_path / "profile"
    terminal.Session(repo=repo, data_dir=profile).execute("/history")
    out = capsys.readouterr().out
    assert "No saved analyses" in out and "Use /analyze" in out
    assert cli.main(["history", "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "No saved analyses" in out and "Use anaconda analyze" in out and "/analyze" not in out


def test_console_and_cli_show_the_same_history_lines(project, tmp_path, capsys, monkeypatch):
    repo, commit, _, _ = project
    profile = tmp_path / "profile"
    ids = [save(profile, audit(repo, commit, value))["audit_id"] for value in ("partial", "selected_scope", None)]

    assert cli_history(repo, profile) == 0
    direct = capsys.readouterr()
    assert console_history(repo, profile, monkeypatch) == 0
    interactive = capsys.readouterr()
    direct_lines = [line for line in direct.out.splitlines() if line.startswith("audit_")]
    console_lines = [line for line in interactive.out.splitlines() if line.startswith("audit_")]
    assert direct_lines == console_lines
    assert [line.split()[0] for line in direct_lines] == ids[::-1]
    assert not direct.err and not interactive.err


def test_history_preserves_limit_order_repository_and_subfolder(project, tmp_path, capsys):
    repo, commit, foreign, foreign_commit = project
    profile = tmp_path / "profile"
    inside = [save(profile, audit(repo, commit, "partial"))["audit_id"] for _ in range(22)]
    outside = save(profile, audit(repo, commit, "selected_scope", scope="other"))["audit_id"]
    foreign_id = save(profile, audit(foreign, foreign_commit, "partial"))["audit_id"]
    unseal_or_tamper(profile, foreign_id)

    root_rows = inspection.history(profile, repo)
    assert [row["audit_id"] for row in root_rows] == [outside, *inside[::-1]][:20]
    assert [row["audit_id"] for row in inspection.history(profile, repo, limit=3)] == [outside, *inside[::-1]][:3]
    assert cli_history(repo / "src", profile) == 0
    output = capsys.readouterr()
    lines = [line for line in output.out.splitlines() if line.startswith("audit_")]
    assert [line.split()[0] for line in lines] == inside[::-1][:20]
    assert outside not in output.out and foreign_id not in output.out
    assert not output.err


def test_history_does_not_display_a_tampered_selection(project, tmp_path, capsys, monkeypatch):
    repo, commit, _, _ = project
    profile = tmp_path / "profile"
    saved = save(profile, audit(repo, commit, "partial"))
    unseal_or_tamper(profile, saved["audit_id"])

    assert cli_history(repo, profile) != 0
    direct = capsys.readouterr()
    assert "integridade" in direct.err.lower() and saved["audit_id"] not in direct.out
    assert console_history(repo, profile, monkeypatch) == 0
    interactive = capsys.readouterr()
    assert "integridade" in interactive.out.lower() and saved["audit_id"] not in interactive.out
