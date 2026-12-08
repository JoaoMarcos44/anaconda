"""Case exports must respect the authorized directory and the Git root."""
import json
import re
from unittest.mock import patch

import pytest

from anaconda_harness import claude_code, cli, codex, investigations
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


@pytest.mark.parametrize("nested", [False, True])
def test_each_export_reads_current_case_once(tmp_path, nested):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/contas.py": "saldo = 100\n"}, "fixture")
    location = repo / "src" if nested else repo
    case = investigations.create(profile, location, "src", authorized=True,
                                 hypothesis="Conciliar despesas", contract="Conferir saldo")
    session = Session(repo=location, scope="src", data_dir=profile)
    session.execute(f"/caso {case['id']}")

    def export(path):
        with (patch.object(investigations, "resume", wraps=investigations.resume) as resume,
              patch.object(investigations, "export_state", wraps=investigations.export_state) as export_state):
            session.execute(f'/caso-exportar "{path}"')
        export_state.assert_called_once_with(profile, location, case["id"])
        resume.assert_called_once_with(profile, location, case["id"])
        return path.read_text(encoding="utf-8")

    first = export(tmp_path / "primeira.md")
    assert "Conciliar despesas" in first and "Ler abril" not in first
    investigations.update(profile, location, case["id"], {"type": "set", "fields": {"next_action": "Ler abril"}},
                          request_id="abril")
    second = export(tmp_path / "segunda.md")
    assert "Conciliar despesas" in second and "Ler abril" in second


def test_case_created_in_subdirectory_exports_linked_audit_only_within_authorization(tmp_path, capsys, monkeypatch):
    repo, other_repo, profile = tmp_path / "repo", tmp_path / "foreign", tmp_path / "profile"
    fixture_repository(repo, {"src/app.py": "def f(value, items=[]):\n    assert value > 0\n    return value\n",
                              "src/nested/other.py": "value = 1\n", "other/outside.py": "value = 2\n"}, "fixture")
    fixture_repository(other_repo, {"src/app.py": "def f(value):\n    return value\n"}, "foreign")

    def no_provider(*args, **kwargs):
        raise AssertionError("This test must not contact a provider")

    monkeypatch.setattr(codex, "complete", no_provider)
    monkeypatch.setattr(claude_code, "complete", no_provider)
    monkeypatch.setattr(claude_code, "review", no_provider)

    def run(*args, success=True):
        code = cli.main([str(arg) for arg in args])
        captured = capsys.readouterr()
        assert (code == 0) == success, captured.err
        return captured.out

    case_file = tmp_path / "case.json"
    case_file.write_text(json.dumps({"hypothesis": "Hipótese sintética", "contract": "Contrato sintético"}), encoding="utf-8")
    nested = repo / "src"
    created = run("caso-criar", case_file, "--repo", nested, "--scope", "src", "--authorized", "--ledger-dir", profile)
    case_id = re.search(r"investigation_[0-9a-f]{32}", created).group()

    def audit(location, scope):
        return json.loads(run("--repo", location, "--scope", scope, "--authorized", "--analyze", "--ledger-dir", profile))

    audit_id = audit(nested, "src")["audit_id"]
    foreign_id = audit(other_repo, "src")["audit_id"]
    outside_id = audit(repo, "other")["audit_id"]
    case_opts = ["--repo", nested, "--case-id", case_id, "--ledger-dir", profile]
    run("caso-vincular", foreign_id, *case_opts, success=False)
    run("caso-vincular", outside_id, *case_opts, success=False)
    run("caso-vincular", audit_id, *case_opts)

    root_export = tmp_path / "root.md"
    run("caso-exportar", root_export, "--repo", repo, "--case-id", case_id, "--ledger-dir", profile)
    root_text = root_export.read_text(encoding="utf-8").replace("\\_", "_")
    assert case_id in root_text and audit_id in root_text and foreign_id not in root_text and outside_id not in root_text

    for location in (repo / "other", repo / "src/nested", other_repo):
        denied = tmp_path / f"denied-{location.parent.name}-{location.name}.md"
        run("caso-exportar", denied, "--repo", location, "--case-id", case_id, "--ledger-dir", profile, success=False)
        assert not denied.exists()

    nested_export = tmp_path / "nested.md"
    run("caso-exportar", nested_export, *case_opts)
    text = nested_export.read_text(encoding="utf-8").replace("\\_", "_")
    assert case_id in text and audit_id in text and "Grafo de evidências" in text
    assert text.index("Hipótese sintética") < text.index("# ANACONDA — Relatório de revisão estática")
    assert text.index("# ANACONDA — Relatório de revisão estática") < text.index("## Histórico e procedência do caso")


def test_case_authorized_at_root_rejects_narrower_directory(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/app.py": "value = 1\n"}, "fixture")
    case_file = tmp_path / "case.json"
    case_file.write_text(json.dumps({"hypothesis": "Hipótese", "contract": "Contrato"}), encoding="utf-8")
    assert cli.main(["caso-criar", str(case_file), "--repo", str(repo), "--scope", "src", "--authorized",
                     "--ledger-dir", str(profile)]) == 0
    case_id = re.search(r"investigation_[0-9a-f]{32}", capsys.readouterr().out).group()
    output = tmp_path / "narrowed.md"
    assert cli.main(["caso-exportar", str(output), "--repo", str(repo / "src"), "--case-id", case_id,
                     "--ledger-dir", str(profile)]) != 0
    assert not output.exists()
