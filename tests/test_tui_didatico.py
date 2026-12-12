"""TUI/CLI simples e didática: textos para pessoas mudam; JSON, códigos de saída e exportação não."""
from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest

from anaconda_harness import cli, cli_help, terminal
from anaconda_harness.commands import COMMANDS, first_steps, parse_command
from anaconda_harness.ledger import load
from anaconda_harness.static_rules import RULES


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(repo):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=", "commit", "-qm", "fixture")


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    (repo / "app" / "db.py").write_text(
        "def busca(cursor, nome):\n    cursor.execute(\"SELECT * FROM t WHERE n = '\" + nome + \"'\")\n",
        encoding="utf-8")
    # Synthetic sentinel, not a real credential.
    (repo / "app" / "server.py").write_text('password = "sentinela-falsa-0000"\n', encoding="utf-8")
    commit(repo)
    return repo, tmp_path / "perfil"


def _console(lines, data_dir, monkeypatch, capsys):
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join([*lines, "/sair"]) + "\n"))
    assert terminal.session(data_dir=data_dir) == 0
    return capsys.readouterr().out


# ---------------------------------------------------------------- itens 1, 2, 7, 9, 13: /analisar


def test_analysis_explains_rules_names_the_secret_file_and_hides_jargon(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    assert f"As {len(RULES)} regras locais procuram erros comuns de Python (ex.: exceção silenciada)." in out
    assert "/lentes auto (sem enviar) ou /auditar" in out
    assert "1 arquivo ignorado por conter possível segredo: app/server.py." in out
    assert "0 achados das regras locais em 1 arquivo Python." in out
    assert "Tamanho analisado:" in out and "(limite 32 KB)" in out
    for jargon in ("Raiz Merkle", "ASTs preparadas", "Orçamento usado", "Seleção parcial", "1 arquivos"):
        assert jargon not in out, jargon
    assert "Até logo." in out


def test_analysis_lists_at_most_five_paths_per_reason():
    result = {"coverage": {"skipped": {"privacy": 7, "review_budget": 1}}, "selection_status": "partial"}
    notes = terminal._skipped_notes(result, {"privacy": [f"s{n}.py" for n in range(7)]})
    assert notes[0].text == "7 arquivos ignorados por conter possível segredo: s0.py, s1.py, s2.py, s3.py, s4.py e mais 2."
    assert notes[1].text.startswith("1 arquivo ignorado pelo limite de tamanho")


def test_rich_analysis_next_step_points_to_report_and_lenses(rich_tty, monkeypatch, capsys, tmp_path):
    session = terminal.Session(repo=tmp_path)
    monkeypatch.setattr(session, "execute_command", lambda *args, **kw: None)
    session.execute("/analisar")
    assert "Próximo: /relatorio para ver o detalhe ou /lentes auto para buscar falhas de segurança" in \
        " ".join(capsys.readouterr().out.split())


def test_ast_counts_move_to_cache_view():
    session = terminal.Session()
    session.last_ast_usage = {"ast_parses": 2, "ast_cache_hits": 0}
    out = io.StringIO()
    sys_stdout, sys.stdout = sys.stdout, out
    try:
        session.show_cache()
    finally:
        sys.stdout = sys_stdout
    assert "ASTs na última análise local: preparadas 2 · reutilizadas 0" in out.getvalue()


# ---------------------------------------------------------------- item 5: escopo e erros em português


def test_missing_scope_is_refused_at_once(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/escopo naoexiste", "/escopo app"], profile, monkeypatch, capsys)
    assert "ANACONDA: A pasta naoexiste não existe no último commit. Use /indexar para ver os arquivos." in out
    assert "Escopo selecionado: naoexiste" not in out and "Escopo selecionado: app" in out


def test_unknown_audit_id_is_portuguese(tmp_path):
    with pytest.raises(ValueError, match=r"^ID de análise não encontrado: xyz\. Use /historico\.$"):
        load(tmp_path / "perfil", "xyz")


# ---------------------------------------------------------------- itens 3 e 4: rótulos e relatório


def test_saved_views_use_portuguese_labels_and_empty_state(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar", "/achados", "/relatorio"], profile, monkeypatch, capsys)
    assert "ID da análise: audit_" in out and "Relatório da análise audit_" in out and "Repositório:" in out
    assert "Nenhum achado nesta análise." in out
    assert "audit id" not in out and "kind" not in out
    assert "audit\\_" not in out and "\\:" not in out and "\\-" not in out


def test_export_keeps_markdown_escapes(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    audit_id = out.split("ID da análise ")[1].split()[0]
    from anaconda_harness.inspection import audit_markdown, repository_report
    exported = audit_markdown(profile.absolute(), repository_report(profile.absolute(), repo, audit_id))
    assert "audit\\_" in exported
    assert terminal._screen_markdown("audit\\_1 C\\:\\\\U 2026\\-12 &lt;b&gt; &amp;lt;") == "audit_1 C:\\U 2026-12 <b> &lt;"


# ---------------------------------------------------------------- itens 6, 13, 14: boas-vindas, histórico, nomes


def test_plain_welcome_uses_numbered_steps(monkeypatch, capsys, tmp_path):
    out = _console([], tmp_path / "perfil", monkeypatch, capsys)
    assert "2. faça uma checagem rápida de erros comuns, sem enviar nada" in out
    assert "ver todos os comandos, com exemplos" in out and "casos;" not in out
    assert [usage for usage, _ in first_steps()][-1] == "/ajuda"


def test_history_shows_local_day_and_time():
    assert terminal._when("2026-12-12T03:46:10+00:00").count("/") == 1
    assert len(terminal._when("2026-12-12T03:46:10+00:00")) == len("12/12 03:46")
    assert terminal._when("nao-e-data") == "nao-e-data"


def test_portuguese_names_route_and_lead_help_and_completion(capsys):
    assert parse_command("/achados") == ("/findings", "")
    assert parse_command("/diagnostico") == ("/doctor", "")
    names = list(terminal.completion_commands())
    assert names.index("/achados") == names.index("/findings") - 1
    assert set(COMMANDS) <= set(names)
    terminal._help("achados")
    assert capsys.readouterr().out.startswith("/achados [AUDIT_ID]")


# ---------------------------------------------------------------- item 8: /investigar


def test_investigate_shows_a_human_summary_and_details_on_request(capsys):
    session = terminal.Session()
    session.execute("/investigar CWE-89")
    out = capsys.readouterr().out
    assert "CWE-89 · " in out and "Lente injecao:" in out and "Lente ativada; /auditar vai usá-la." in out
    assert "- source:" not in out and "Bucket" not in out and "bucket" not in out
    assert session.lentes == ("injecao",)
    session.execute("/investigar CWE-89 detalhes")
    assert "- source:" in capsys.readouterr().out


# ---------------------------------------------------------------- itens 10, 11, 12: CLI


def test_rules_are_text_on_a_tty_and_json_elsewhere(rich_tty, capsys, monkeypatch):
    assert cli.main(["--rules"]) == 0
    out = capsys.readouterr().out
    assert "ANA101  Valor padrão mutável  (média)" in out and "\\u00e3" not in out
    monkeypatch.setattr(terminal.theme, "_is_tty", lambda stream: False)
    assert cli.main(["--rules"]) == 0
    assert json.loads(capsys.readouterr().out) == {"rules": [rule.describe() for rule in RULES]}


def test_help_starts_with_first_commands_and_explains_terms(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "Comece por: anaconda (abre o console) · anaconda analisar . · anaconda ajuda" in out
    assert "pasta onde o ANACONDA guarda as análises (padrão: .anaconda no diretório atual)" in out
    assert "impressão digital do relatório salvo" in out and "maior a nota" in out


@pytest.mark.parametrize("args", [["--analyze", "--repo", "."], ["uma pergunta", "--repo", "."]])
def test_missing_authorization_explains_itself(args, capsys):
    assert cli.main(args) == 1
    assert capsys.readouterr().err == ("ANACONDA: Para analisar outro repositório, acrescente --authorized "
                                       "(confirma que você pode ler esse código).\n")


def test_unrelated_option_gets_no_suggestion():
    options = [s for action in cli._build_parser()._actions for s in action.option_strings]
    assert cli_help._suggestion("unrecognized arguments: --foo", options) == ""
    assert cli_help._suggestion("unrecognized arguments: --auth", options) == "--authorized"
    assert cli_help._suggestion("unrecognized arguments: --rep", options) == "--repo"
