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


SKIP_KEYS = ("binary", "encoding", "extension", "file_limit", "file_size", "hidden", "invalid_path", "other",
             "path_encoding", "path_length", "policy", "privacy", "privacy_path", "prompt_budget", "review_budget",
             "scope_absent", "secret", "submodule", "symlink", "syntax_error", "total_size")
ROUTINE = {"extension", "hidden", "binary", "symlink", "submodule", "other"}


@pytest.mark.parametrize("key", SKIP_KEYS)
def test_every_omission_reason_is_portuguese(key):
    notes = terminal._skipped_notes({"coverage": {"skipped": {key: 2}}, "selection_status": "partial"}, {})
    text = " ".join(note.text for note in notes)
    assert key not in text and "2 arquivos" in text
    styles = {getattr(note, "kind", getattr(note, "style", None)) for note in notes}
    assert styles == ({"muted"} if key in ROUTINE else {"warn"}), styles


def test_routine_omissions_share_one_muted_summary_and_unknown_keys_are_generic():
    notes = terminal._skipped_notes({"coverage": {"skipped": {"extension": 10, "hidden": 2, "motivo_novo": 1}}}, {})
    texts = [note.text for note in notes]
    assert "12 arquivos fora da análise (tipo de arquivo não analisado, arquivo oculto)." in texts
    assert any("1 arquivo ignorado por outro motivo" in text for text in texts)
    assert not any("motivo_novo" in text for text in texts)


def test_skipped_paths_survive_a_broken_policy(project, monkeypatch):
    from review_ledger.models import LedgerError
    repo, profile = project
    session = terminal.Session(repo=repo, data_dir=profile)

    def broken(*args, **kwargs):
        raise LedgerError("corrupt", "perfil corrompido")
    monkeypatch.setattr(terminal, "policy_for", broken)
    assert session._skipped_paths({"coverage": {"skipped": {"privacy": 1}, "scanned": []}, "commit": "x"}, ".") == {}


def test_skipped_paths_reuse_the_session_ast_cache(project, monkeypatch, capsys):
    repo, profile = project
    (repo / "app" / "ruim.py").write_text("def (:\n", encoding="utf-8")
    commit(repo)
    session = terminal.Session(repo=repo, data_dir=profile)
    monkeypatch.setattr(terminal, "activity", lambda message: None)
    session.local_analysis("/analisar", None)
    parsed = []
    from anaconda_harness import triage
    monkeypatch.setattr(triage, "parse_source", lambda source: parsed.append(source))
    result = {"coverage": {"skipped": {"syntax_error": 1, "privacy": 1}, "scanned": ["app/db.py"]},
              "commit": git(repo, "rev-parse", "HEAD")}
    found = session._skipped_paths(result, ".")
    assert found == {"privacy": ["app/server.py"], "syntax_error": ["app/ruim.py"]} and parsed == []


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
    assert "ANACONDA: O caminho naoexiste não existe no último commit. Use /indexar para ver os arquivos." in out
    assert "Escopo selecionado: naoexiste" not in out and "Escopo selecionado: app" in out


def test_unknown_audit_id_is_portuguese_with_a_hint_for_where_it_was_typed(project, tmp_path, monkeypatch, capsys):
    # The console reads the repository first: a committed fixture, never the directory pytest runs in (CI).
    repo, _ = project
    with pytest.raises(ValueError, match=r"^ID de análise não encontrado: xyz\.$"):
        load(tmp_path / "perfil", "xyz")
    assert cli.main(["--report", "xyz", "--ledger-dir", str(tmp_path / "perfil")]) == 1
    assert capsys.readouterr().err == ("ANACONDA: ID de análise não encontrado: xyz. "
                                       "Use anaconda historico --repo CAMINHO para ver os IDs.\n")
    out = _console([f'/repo "{repo}"', "/relatorio xyz"], tmp_path / "perfil", monkeypatch, capsys)
    assert "ID de análise não encontrado: xyz. Use /historico." in out and "anaconda historico" not in out


def test_scope_in_a_repository_without_commits(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "vazio"
    repo.mkdir()
    git(repo, "init", "-q")
    out = _console([f'/repo "{repo}"', "/escopo app"], tmp_path / "perfil", monkeypatch, capsys)
    assert "O repositório ainda não tem commits; faça um commit antes de escolher a pasta." in out
    assert "Git command failed" not in out and "último commit" not in out


def test_scope_kind_comes_from_git_not_from_the_name(project, monkeypatch, capsys):
    repo, profile = project
    (repo / "v1.2").mkdir()
    (repo / "v1.2" / "m.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "LEIAME").write_text("texto\n", encoding="utf-8")
    commit(repo)
    out = _console([f'/repo "{repo}"', "/escopo v1.2", "/escopo v1.2/nada", "/escopo LEIAME/x"], profile,
                   monkeypatch, capsys)
    assert "Escopo selecionado: v1.2" in out
    assert "O caminho v1.2/nada não existe no último commit." in out
    assert "LEIAME/x não existe no último commit" in out


@pytest.mark.parametrize("message, expected", [
    ("Git command failed", "O Git não conseguiu ler o repositório."),
    ("Git operation timed out", "O Git demorou demais para responder."),
])
def test_git_errors_are_shown_in_portuguese_with_a_next_step(message, expected):
    plain = terminal._error_blocks(ValueError(message))[0].text
    assert plain.startswith("ANACONDA: " + expected) and "Git " + "command" not in plain and plain != "ANACONDA: " + expected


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


def test_history_shows_local_day_and_time_and_the_year_only_when_it_differs():
    from datetime import datetime
    now = datetime.now().astimezone()
    this_year = now.replace(month=1, day=2, hour=12, minute=0).isoformat()
    last_year = now.replace(year=now.year - 1, month=1, day=2, hour=12, minute=0).isoformat()
    assert terminal._when(this_year) == "02/01 12:00"
    assert terminal._when(last_year) == f"02/01/{now.year - 1} 12:00"
    assert terminal._when("nao-e-data") == "nao-e-data"


def test_portuguese_names_route_and_lead_help_and_completion(capsys):
    assert parse_command("/achados") == ("/findings", "")
    assert parse_command("/diagnostico") == ("/doctor", "")
    names = list(terminal.completion_commands())
    assert names.index("/achados") == names.index("/findings") - 1
    assert set(COMMANDS) <= set(names)
    terminal._help("achados")
    assert capsys.readouterr().out.startswith("/achados [ID_DA_ANÁLISE]")
    assert parse_command("achados") == ("/findings", "")
    assert parse_command("diagn\u00f3stico") == ("/doctor", "")
    assert parse_command("/diagno\u0301stico") == ("/doctor", "")  # NFD, as some keyboards send it


@pytest.mark.parametrize("line", ["achados importantes no app.py?", "diagnóstico do erro em app.py",
                                  "diagno\u0301stico do erro em app.py"])
def test_portuguese_words_starting_a_question_still_go_to_the_model(line):
    assert parse_command(line) is None


def test_findings_without_id_names_the_portuguese_command(capsys):
    with pytest.raises(ValueError, match=r"^Use /achados ID_DA_ANÁLISE\. Consulte os IDs em /historico\.$"):
        terminal.Session().execute_command("/findings", "")


def test_toolbar_shows_the_portuguese_name():
    from prompt_toolkit.document import Document
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from anaconda_harness import console_ui
    with create_pipe_input() as pipe:
        console = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=DummyOutput())
        pipe.send_text("/sair\r")
        console.read("repo", ".", "modelo")
        console._session.default_buffer.reset(document=Document("/findings"))
        text = "".join(fragment[1] for fragment in console._toolbar())
    assert "/achados" in text and "/findings" not in text


# ---------------------------------------------------------------- item 8: /investigar


def test_investigate_shows_a_human_summary_and_details_on_request(capsys):
    session = terminal.Session()
    session.execute("/investigar CWE-89")
    out = capsys.readouterr().out
    assert "CWE-89 · " in out and "Lente injecao:" in out and "Lente injecao ativada. Ativas agora: injecao." in out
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


@pytest.mark.parametrize("args, text", [
    (["--analyze", "--repo", "."], "Para analisar outro repositório, acrescente --authorized"),
    (["uma pergunta", "--repo", "."], "Para incluir o código do repositório na pergunta, acrescente --authorized"),
    (["--prompt", "uma pergunta", "--repo", "."], "Para incluir o código do repositório na pergunta, acrescente --authorized"),
])
def test_missing_authorization_explains_itself(args, text, capsys):
    assert cli.main(args) == 1
    assert capsys.readouterr().err == f"ANACONDA: {text} (confirma que você pode ler esse código).\n"


def test_unrelated_option_gets_no_suggestion():
    options = [s for action in cli._build_parser()._actions for s in action.option_strings]
    assert cli_help._suggestion("unrecognized arguments: --foo", options) == ""
    assert cli_help._suggestion("unrecognized arguments: --auth", options) == "--authorized"
    assert cli_help._suggestion("unrecognized arguments: --rep", options) == "--repo"


# ---------------------------------------------------------------- E2E em console real (rodada 3)


def _pipe_console(columns=80):
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output import DummyOutput
    from anaconda_harness import console_ui

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=24, columns=columns)

    return console_ui, lambda pipe: console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=Output())


def test_confirmation_in_the_console_takes_ctrl_c_as_cancel_and_keeps_the_next_line():
    from prompt_toolkit.input import create_pipe_input
    console_ui, make = _pipe_console()
    with create_pipe_input() as pipe:
        console = make(pipe)
        pipe.send_text("abc\x03/sair\r")
        with console_ui.active(console):
            assert console_ui.ask("Usar estas fontes? Digite ENVIAR ou sim: ") == ""
            assert console.read("repo", ".", "modelo") == "/sair"
    assert console_ui._ACTIVE is None


def test_confirmation_in_the_console_still_requires_enviar_or_sim():
    from prompt_toolkit.input import create_pipe_input
    console_ui, make = _pipe_console()
    with create_pipe_input() as pipe:
        console = make(pipe)
        pipe.send_text("ENVIAR\r")
        with console_ui.active(console):
            assert console_ui.ask("Autoriza? ") == "ENVIAR"


def test_prompt_toolkit_leaves_the_sigint_handler_alone():
    import signal
    from prompt_toolkit.input import create_pipe_input
    _, make = _pipe_console()
    before = signal.getsignal(signal.SIGINT)
    with create_pipe_input() as pipe:
        console = make(pipe)
        pipe.send_text("/sair\r")
        console.read("repo", ".", "modelo")
    assert signal.getsignal(signal.SIGINT) is before


def test_without_a_console_the_confirmation_is_plain_input(monkeypatch):
    from anaconda_harness import console_ui
    monkeypatch.setattr("builtins.input", lambda prompt: "sim")
    assert console_ui.ask("Autoriza? ") == "sim"


def test_every_consent_prompt_goes_through_the_console_reader():
    import inspect
    from anaconda_harness import investigation_ui, lens_ui, patch_ui
    for module in (terminal.Session, investigation_ui, lens_ui, patch_ui):
        assert " input(" not in inspect.getsource(module), module


def test_session_activates_its_console_for_confirmations(monkeypatch, tmp_path):
    from anaconda_harness import console_ui
    seen = []

    class Fake:
        clear_history = staticmethod(lambda: None)

        def welcome(self, *args, **kwargs):
            pass

        def read(self, *args, **kwargs):
            seen.append(console_ui._ACTIVE)
            return "/sair"

        def mark_error(self, failed=True):
            pass

    fake = Fake()
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: fake)
    assert terminal.session(data_dir=tmp_path / "perfil") == 0
    assert seen == [fake] and console_ui._ACTIVE is None


def test_lens_signal_counts_use_the_singular(rich_tty, capsys):
    from anaconda_harness import lens_ui
    lens_ui._auto_rico({"lentes": [{"lente": "injecao", "sinais": ["a.py:1 (sink)"]}]})
    out = capsys.readouterr().out
    assert "1 sinal" in out and "1 sinais" not in out


def test_findings_without_an_analysis_of_the_selected_scope_explains_why(tmp_path):
    session = terminal.Session(repo=tmp_path, scope="app")
    with pytest.raises(ValueError, match=r"^Ainda não há análise para o escopo app\. Rode /analisar ou use "
                                         r"/achados ID \(veja /historico\)\.$"):
        session.execute_command("/findings", "")


def test_blocked_sources_name_the_file_and_the_next_step(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/escopo app/server.py", "o que faz?"], profile, monkeypatch, capsys)
    line = next(line for line in out.splitlines() if "privacidade" in line)
    assert "app/server.py" in line and "/escopo" in line and "segredo" in line


def test_report_on_screen_translates_omissions_integrity_and_coverage_labels():
    text = terminal._screen_report("Omissões registradas:\n- extension: 3\n- privacy: 1\n- motivo\\_novo: 2\n"
                                   "- Integridade local do relatório: verified\n- Arquivos lidos no lote: 1\n"
                                   "Arquivos analisados localmente:\n- Nenhum arquivo registrado.")
    assert "- tipo de arquivo não analisado: 3" in text and "- possível segredo: 1" in text
    assert "- outro motivo: 2" in text and "motivo_novo" not in text
    assert "Integridade local do relatório: verificada" in text
    assert "Arquivos lidos (antes das omissões): 1" in text
    assert "Nenhum arquivo analisado; veja as omissões." in text


def test_report_on_screen_of_a_real_analysis(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar", "/relatorio"], profile, monkeypatch, capsys)
    report = out.split("Relatório da análise")[1]
    assert "- possível segredo: 1" in report and "- privacy:" not in report and ": verified" not in report


def test_doctor_values_are_portuguese_on_screen(monkeypatch, capsys):
    report = {"providers": {"codex": {"capabilities": {"formal_audit": {"identity_check": "unavailable"},
                                                       "conversation": {"identity_check": "preflight"},
                                                       "outra": {"identity_check": "response"}}}}}
    monkeypatch.setattr(terminal, "doctor", lambda: report)
    terminal.Session().execute("/diagnostico")
    out = capsys.readouterr().out
    assert "indisponível" in out and "conferida antes do envio" in out and "conferida na resposta" in out
    assert "unavailable" not in out and "preflight" not in out
    assert report["providers"]["codex"]["capabilities"]["formal_audit"]["identity_check"] == "unavailable"


def test_analysis_with_no_python_file_left_says_why(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar app/server.py"], profile, monkeypatch, capsys)
    assert "Nenhum arquivo Python analisado: o único foi ignorado por conter possível segredo." in out


def test_rich_analysis_with_no_python_file_left_has_no_empty_meter(rich_tty, monkeypatch, capsys, tmp_path):
    result = {"audit_id": "audit_" + "d" * 32, "findings": [], "coverage": {"scanned": [], "skipped": {"privacy": 1}},
              "planning": {"spent_bytes": 0, "budget_bytes": 32000}, "cyclomatic_complexity": {"total": 0, "functions": []},
              "resource_usage": {"ast_parses": 0, "ast_cache_hits": 0}, "selection_status": "partial"}
    blocks = terminal._analysis_blocks(result, {"privacy": ["app/server.py"]})
    assert not any(isinstance(block, terminal.Meter) for block in blocks)
    assert any("Nenhum arquivo Python analisado: o único foi ignorado por conter possível segredo."
               in str(getattr(block, "text", "")) for block in blocks)


def test_narrow_context_line_keeps_the_repository_name_and_cuts_the_model():
    from prompt_toolkit.input import create_pipe_input
    _, make = _pipe_console(columns=34)
    with create_pipe_input() as pipe:
        console = make(pipe)
        console._context = ("C:/x/meu-repositorio", ".", "gpt-6.2-astra-modelo-longo")
        text = "".join(fragment[1] for fragment in console._message())
    assert "meu-repositorio" in text and "gpt-6.2-astra-modelo-longo" not in text and "…" in text


def test_one_shot_analysis_hints_use_the_command_line(project, capsys):
    repo, profile = project
    assert terminal.session(data_dir=profile, repo=repo, command=("/analisar", "")) == 0
    out = capsys.readouterr().out
    assert "anaconda lentes auto (sem enviar) ou anaconda auditar" in out
    assert "/lentes" not in out and "/indexar" not in out and "/auditar" not in out
