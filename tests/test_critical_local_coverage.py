"""Critical inspection reports only the coverage already stored in the audit."""

from contextlib import closing
import sqlite3

import pytest

from anaconda_harness import claude_code, cli, codex, inspection, reader, snapshot, terminal, triage
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import _store, load, save


SOURCE = "def ajustar_parcela(valor):\n    return valor + 1\n"
INVALID_SOURCE = "def parcela_incompleta(:\n    return 0\n"


def ledger_snapshot(profile):
    path = _store(profile).path
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return tuple(conn.iterdump())


def inspect_views(repo, profile, audit_id, monkeypatch, capsys):
    before = ledger_snapshot(profile)

    def forbidden(*args, **kwargs):
        pytest.fail("critical inspection attempted to read source or invoke a provider")

    capsys.readouterr()
    with monkeypatch.context() as context:
        context.setattr(snapshot, "read_inventory", forbidden)
        context.setattr(snapshot, "_read_files", forbidden)
        context.setattr(triage, "read_inventory", forbidden)
        context.setattr(reader, "read_source", forbidden)
        context.setattr(terminal, "read_source", forbidden)
        context.setattr(codex, "review", forbidden)
        context.setattr(claude_code, "review", forbidden)
        view = inspection.inspect_report(profile, repo, audit_id, "critico")
        terminal.Session(repo=repo, data_dir=profile).execute("/critico " + audit_id)
        tui = capsys.readouterr().out
        assert cli.main(["critico", audit_id, "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
        cli_output = capsys.readouterr().out
    assert ledger_snapshot(profile) == before
    assert "ajustar_parcela" not in tui + cli_output
    return view["coverage"], tui, cli_output


def assert_display(output, values):
    for key in ("submitted_count", "scanned_count", "analyzed_bytes", "selection_status"):
        value = "indisponível" if values[key] is None else str(values[key])
        assert f"{key.replace('_', ' ')}: {value}" in output


@pytest.mark.parametrize("case,files,budget,count,byte_count,status,skipped", [
    ("um", 1, 98, 1, 49, "selected_scope", {}),
    ("dois", 2, 98, 2, 98, "selected_scope", {}),
    ("parcial", 2, 49, 1, 49, "partial", {"review_budget": 1}),
    ("zero", 2, 0, 0, 0, "partial", {"review_budget": 2}),
    ("sintaxe", 1, 98, 1, 49, "partial", {"syntax_error": 1}),
])
def test_critical_view_recovers_recorded_local_coverage_without_source_reads(
        tmp_path, monkeypatch, capsys, case, files, budget, count, byte_count, status, skipped):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    sources = {"src/parcelas.py": SOURCE}
    if files == 2:
        sources["src/outras.py"] = SOURCE
    if case == "sintaxe":
        sources["src/sintaxe.py"] = INVALID_SOURCE
    fixture_repository(repo, sources, "fixture contabil")
    reports = []
    assert cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--analyze",
                     "--review-bytes", str(budget), "--ledger-dir", str(profile)], on_json=reports.append) == 0
    report = load(profile, reports[0]["audit_id"])
    assert len(report["coverage"]["scanned"]) == count
    assert report["coverage"]["analyzed_bytes"] == byte_count
    assert report["selection_status"] == status
    assert report["coverage"]["skipped"] == skipped

    expected = {"submitted_count": 0, "skipped": skipped, "scanned_count": count,
                "analyzed_bytes": byte_count, "selection_status": status}
    coverage, tui, cli_output = inspect_views(repo, profile, report["audit_id"], monkeypatch, capsys)
    assert coverage == expected
    assert_display(tui, expected)
    assert_display(cli_output, expected)


@pytest.mark.parametrize("case", ["provedor", "antigo", "invalido"])
def test_critical_view_does_not_invent_local_coverage_for_other_reports(tmp_path, monkeypatch, capsys, case):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    commit = fixture_repository(repo, {"src/parcelas.py": SOURCE}, "fixture contabil")
    report = {"repository": str(repo), "commit": commit, "scope": "src", "model": "fixture-local", "findings": []}
    if case == "provedor":
        report.update(provider="fixture", method="static_inspection", selection_status="selected_scope",
                      coverage={"submitted": ["src/parcelas.py"], "source_bytes": 49, "skipped": {"binary": 1}})
        expected = {"submitted_count": 1, "skipped": {"binary": 1}, "scanned_count": None,
                    "analyzed_bytes": None, "selection_status": "selected_scope"}
    elif case == "antigo":
        expected = {"submitted_count": None, "skipped": None, "scanned_count": None,
                    "analyzed_bytes": None, "selection_status": None}
    else:
        report.update(provider="fixture", method="static_ast", selection_status=["marcador_sintetico"],
                      coverage={"submitted": ["src/parcelas.py"], "scanned": [None],
                                "analyzed_bytes": True, "skipped": {}})
        expected = {"submitted_count": 1, "skipped": {}, "scanned_count": None,
                    "analyzed_bytes": None, "selection_status": None}
    saved = save(profile, report)
    coverage, tui, cli_output = inspect_views(repo, profile, saved["audit_id"], monkeypatch, capsys)
    assert coverage == expected
    assert_display(tui, expected)
    assert_display(cli_output, expected)
    assert "marcador_sintetico" not in tui + cli_output
