"""Resolve the analysis a user can see, using real Git history and the local ledger."""
import subprocess
import sys

import pytest

from anaconda_harness.commands import parse_command
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.inspection import history
from anaconda_harness.terminal import Session
from anaconda_harness.terminal_reports import _short_audit


@pytest.fixture
def project(tmp_path):
    repo, profile = tmp_path / "loja", tmp_path / "profile"
    fixture_repository(repo, {
        "src/vendas.py": "def total(itens):\n    return sum(itens)\n",
        "src_nova/vendas.py": "def total(itens):\n    return len(itens)\n",
    }, "loja")
    return repo, profile


def test_latest_analysis_filters_scope_before_the_history_page_limit(project):
    repo, profile = project
    writer = Session(repo=repo, data_dir=profile)
    writer.execute("/analisar src")
    writer.execute("/analisar src/vendas.py")
    selected = writer.audit_id
    for _ in range(20):
        writer.execute("/analisar src_nova")

    rows = history(profile, repo)
    assert len(rows) == 20 and all(row["scope"] == "src_nova" for row in rows)
    for command in ("/achados", "/relatorio"):
        reader = Session(repo=repo, data_dir=profile)
        reader.execute("/escopo src")
        reader.execute(command)
        assert reader.audit_id == selected


def test_visible_audit_id_selects_the_right_analysis_and_preserves_the_export_path(project, tmp_path):
    repo, profile = project
    session = Session(repo=repo, data_dir=profile)
    session.execute("/analisar src")
    selected = session.audit_id
    session.execute("/analisar src_nova")
    assert session.audit_id != selected
    for short in (_short_audit(selected), selected[:14] + "…", selected[:14]):
        session.execute(f"/achados {short}")
        assert session.audit_id == selected
    out = tmp_path / "análise de vendas.md"
    session.execute(f'/exportar {selected[:14]}… "{out}"')
    complete = tmp_path / "id-completo.md"
    session.execute(f'/exportar {selected} "{complete}"')
    assert out.read_bytes() == complete.read_bytes()
    assert "- Auditoria: " + selected.replace("_", r"\_") in out.read_text(encoding="utf-8").splitlines()


def test_short_id_outside_the_selected_repository_or_directory_is_not_available(project, tmp_path):
    repo, profile = project
    session = Session(repo=repo, data_dir=profile)
    session.execute("/analisar src_nova")
    short = _short_audit(session.audit_id)
    other = tmp_path / "outra-loja"
    fixture_repository(other, {"loja.py": "nome = 'Loja'\n"}, "outra")
    for directory in (repo / "src", other):
        session.execute(f'/repo "{directory}"')
        with pytest.raises(ValueError, match="ID de análise não encontrado"):
            session.execute(f"/relatorio {short}")
        assert session.audit_id is None


def test_findings_with_a_copied_id_stays_local_without_a_slash(project):
    repo, profile = project
    session = Session(repo=repo, data_dir=profile)
    session.execute("/analisar src")
    selected = session.audit_id
    short = selected[:14] + "…"
    result = subprocess.run(
        [sys.executable, "-B", "-m", "anaconda_harness", "achados", short, "--repo", str(repo),
         "--ledger-dir", str(profile)], cwd=repo, input="", capture_output=True,
        text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert selected in result.stdout
    for reference in (short, selected[:14], selected[:14] + "...", selected):
        assert parse_command(f"achados {reference}") == ("/findings", reference)
    assert parse_command(f"achados de {short} são relevantes?") is None
