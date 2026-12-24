"""Check round four of CLI presentation changes while preserving JSON and exit codes."""
from __future__ import annotations

import io
import re
import subprocess
import sys

import pytest

from anaconda_harness import providers
from anaconda_harness import cli, console_ui, conversation, lens_ui, motion, terminal, theme
from anaconda_harness.commands import COMMANDS
from anaconda_harness.display import human_error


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
    (repo / "app" / "db.py").write_text("import os\n\n\ndef busca(nome):\n    return nome\n", encoding="utf-8")
    # Synthetic sentinel, not a real credential.
    (repo / "app" / "config.py").write_text('password = "sentinela-falsa-0000"\n', encoding="utf-8")
    commit(repo)
    return repo, tmp_path / "perfil"


def _console(lines, data_dir, monkeypatch, capsys):
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join([*lines, "/sair"]) + "\n"))
    assert terminal.session(data_dir=data_dir) == 0
    return capsys.readouterr().out


# ---------------------------------------------------------------- item 3: CLI typo is not a question


@pytest.mark.parametrize("argv, word, suggestion", [
    (["analizar", "."], "analizar", "analisar"),
    (["ajudar"], "ajudar", "ajuda"),
    (["historco"], "historco", "historico"),
])
def test_cli_command_typo_is_a_usage_error_and_nothing_is_sent(argv, word, suggestion, monkeypatch, capsys):
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    monkeypatch.setattr(terminal.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert (f"Comando desconhecido: {word}. Você quis dizer anaconda {suggestion}? "
            'Para perguntar ao modelo, use anaconda --prompt "..."') in err


@pytest.mark.parametrize("line", [
    "analizar .", "analisa .", "historio", "históricu", "historicos", "achado", "acahdos", "achdos", "lente",
    "lentse", "investgar", "plnao", "privacidad", "audiatr", "auditr", "ajdua", "hitorico",
    "analizar src/app.py", "lentse ./src", "acahdos audit_0123456789abcdef", "historio -", "plnao src\\app",
])
def test_cli_typos_alone_or_with_path_like_arguments_are_refused(line, monkeypatch, capsys):
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    assert cli.main(line.split()) == 2
    assert "Comando desconhecido: " + line.split()[0] in capsys.readouterr().err


@pytest.mark.parametrize("line", [
    "cache?", "lentes?", "privacidade?", "analise isso", "historia do projeto", "decida por mim", "explicar isso",
    "modelos disponíveis", "provedores suportados", "skills existentes", "analizar isso?", "acahdos de hoje",
    "explicar", "descarta", "aplica", "pergunta livre",
])
def test_cli_questions_that_resemble_commands_still_go_to_the_model(line, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(cli.Conversation, "ask", lambda self, question, *a, **k: asked.append(question) or {"answer": "ok"})
    assert cli.main(line.split()) == 0
    assert asked == [line]
    assert "aplicar" not in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["xyz"], ["como", "funciona", "o", "cache?"], ["achados", "do", "app"],
                                  ["pergunta", "livre"]])
def test_cli_words_that_do_not_look_like_a_command_keep_the_question_flow(argv, monkeypatch, capsys):
    asked = []

    def ask(self, question, *args, **kwargs):
        asked.append(question)
        return {"answer": "ok"}

    monkeypatch.setattr(cli.Conversation, "ask", ask)
    assert cli.main(argv) == 0
    assert asked == [" ".join(argv)]


# ---------------------------------------------------------------- items 1, 2: /investigar


def test_investigate_summary_lists_the_active_lenses(capsys):
    session = terminal.Session(lenses=("desserializacao",))
    session.execute("/investigar CWE-89")
    out = capsys.readouterr().out
    assert ("Lente injecao ativada. Ativas agora: desserializacao, injecao. /plano e /auditar vão usá-las."
            in out)


def test_investigate_details_does_not_activate_and_says_how(capsys):
    session = terminal.Session()
    session.execute("/investigar CWE-89 detalhes")
    out = capsys.readouterr().out
    assert "- source:" in out
    assert session.lenses == ()
    assert "Lente injecao não foi ativada. Para ativá-la: /investigar CWE-89." in out
    session.execute("/investigar CWE-89")
    session.execute("/investigar CWE-89 detalhes")
    assert "Lente injecao já está ativa." in capsys.readouterr().out
    assert session.lenses == ("injecao",)


def test_help_shows_details_for_investigate_but_the_model_prompt_keeps_its_syntax(capsys):
    session = terminal.Session()
    session.execute("/ajuda investigar")
    out = capsys.readouterr().out
    assert "/investigar CLASSE [criar|detalhes]" in out and "detalhes mostra o texto completo" in out
    assert COMMANDS["/investigar"][0] == "CLASSE [criar]"
    assert "/investigate CLASS [create|details]\n" in conversation._GUIDE


# ---------------------------------------------------------------- item 4: /plano


def test_plan_with_codex_points_to_privacy_and_names_the_secret_file(project, monkeypatch, capsys, rich_tty):
    repo, profile = project
    out = " ".join(_console([f'/repo "{repo}"', "/plano"], profile, monkeypatch, capsys).split())
    assert "! 1 arquivo com possível segredo bloqueia o envio: app/config.py." in out
    assert "Próximo: /privacidade para conferir o lote; /auditar exige o Claude Code (/provedor claude-code)." in out
    assert "e /auditar para enviar" not in out


# ---------------------------------------------------------------- item 11: /privacidade


def test_privacy_shows_human_reasons_and_the_next_step(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/privacidade"], profile, monkeypatch, capsys)
    assert "app/config.py:1 — atribuição com possível segredo" in out
    assert "sensitive_assignment" not in out
    assert ("Envio bloqueado: possível segredo. Próximo: /escopo outra pasta ou remova o segredo e faça commit."
            in out)


@pytest.mark.parametrize("rule", ["sensitive_path", "private_key_header", "recognized_token", "sensitive_assignment",
                                  "credential_url", "invalid_configuration"])
def test_every_privacy_rule_has_a_portuguese_reason(rule):
    assert rule not in terminal._privacy_reason(rule) and terminal._privacy_reason(rule)


# ---------------------------------------------------------------- items 8, 9: confirmations


def test_declined_audit_is_an_info_note_and_the_prompt_is_standard(project, monkeypatch, capsys):
    repo, profile = project
    (repo / "app" / "config.py").write_text("valor = 1\n", encoding="utf-8")
    commit(repo)
    prompts = []
    monkeypatch.setattr(console_ui, "ask", lambda prompt: prompts.append(prompt) or "")
    monkeypatch.setattr(providers.codex, "require_identity_transport", lambda: None)
    out = _console([f'/repo "{repo}"', "/provedor claude-code", "/auditar"], profile, monkeypatch, capsys)
    assert prompts == ["Type yes to send (Enter cancels): "]
    assert "Cancelled. Nothing was sent." in out
    assert "ANACONDA: Cancelled" not in out


@pytest.mark.parametrize("answer", ["yes", " YES ", "ENVIAR", "sim", "Sim", "", "no", "y", "yes please"])
def test_send_confirmation_requires_an_explicit_answer(answer, monkeypatch, capsys):
    prompts = []
    monkeypatch.setattr(console_ui, "ask", lambda prompt: prompts.append(prompt) or answer)
    assert terminal.Session().confirm_sources(None) is (answer.strip().casefold() in {"yes", "sim", "enviar"})
    text = capsys.readouterr().out + "".join(prompts)
    assert "Chat destination: Codex CLI" in text and "Model:" in text
    assert "Send this question and the chat history?" in text
    assert prompts == ["Type yes to send (Enter cancels): "]


def test_declined_case_creation_is_cancelled_without_error(monkeypatch, capsys, tmp_path):
    session = terminal.Session(data_dir=tmp_path)
    monkeypatch.setattr(console_ui, "ask", lambda prompt: "não")
    with pytest.raises(ValueError, match=r"^Cancelado\. Nada foi registrado\.$"):
        lens_ui.handle_investigate(session, "CWE-208 criar")


# ---------------------------------------------------------------- items 5, 6: errors


def test_unknown_finding_id_is_portuguese_with_a_hint_where_it_was_typed():
    from anaconda_harness.workflow import status
    with pytest.raises(ValueError) as caught:
        status(__import__("pathlib").Path("nao-existe-perfil"), "xyz")
    text = str(caught.value)
    assert text == "ID do achado não encontrado: xyz."
    assert human_error(text, console=True) == "ID do achado não encontrado: xyz. Use /achados para ver os IDs."
    assert "anaconda" in human_error(text, console=False)


@pytest.mark.parametrize("scope", ["/abs", "C:/x", "a\\b", "../fora"])
def test_scope_errors_are_shown_in_portuguese(scope):
    from anaconda_harness.snapshot import _scope
    with pytest.raises(ValueError) as caught:
        _scope(scope)
    assert human_error(str(caught.value), console=False) == (
        "Use um caminho dentro do repositório (ex.: src). "
        "Para outro repositório: anaconda analisar --repo CAMINHO --authorized.")
    assert human_error(str(caught.value), console=True) == (
        "Use um caminho dentro do repositório (ex.: src). Para outro repositório: /repo CAMINHO.")


# ---------------------------------------------------------------- items 7, 12, 13, 17: console messages


def test_state_without_argument_and_its_help(capsys):
    session = terminal.Session()
    with pytest.raises(ValueError, match=r"^Use /status FINDING_ID\. See /findings\.$"):
        session.execute_command("/estado", "")
    session.execute("/ajuda estado")
    assert "estado de um achado" in capsys.readouterr().out


def test_empty_cases_and_patches_say_how_to_create_one(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/casos", "/caso", "/patches"], profile, monkeypatch, capsys)
    assert "Crie um com /investigar CLASSE criar ou /caso-criar ARQUIVO_JSON" in out
    assert "Selecione um caso com /caso ID ou consulte /casos" not in out
    assert "Request one with /implement TEXT." in out


def test_more_without_page_names_the_read_command(capsys):
    terminal.Session().execute("/mais")
    assert "Use /ler CAMINHO." in capsys.readouterr().out


def test_daybreak_without_argument_only_shows_the_status(capsys):
    session = terminal.Session()
    session.execute("/daybreak")
    assert session.blue is False
    assert "padrão" in capsys.readouterr().out


# ---------------------------------------------------------------- item 18: anaconda COMANDO --help


@pytest.mark.parametrize("argv, topic", [
    (["--repo", ".", "lentes", "--help"], "lentes"), (["lentes", "auto", "-h"], "lentes"),
    (["codex", "login", "--help"], "login"), (["--help", "analisar"], None),
])
def test_help_flag_anywhere_after_the_command_opens_its_help(argv, topic, capsys):
    if topic is None:  # the flag before any command stays the global help
        with pytest.raises(SystemExit):
            cli.main(argv)
        assert "Repository actions" in capsys.readouterr().out
        return
    assert cli.main(argv) == 0
    flag = capsys.readouterr().out
    assert cli.main(["ajuda", topic]) == 0
    assert capsys.readouterr().out == flag


@pytest.mark.parametrize("name", ["analisar", "lentes", "auditar", "historico", "ajuda"])
def test_command_help_flag_equals_help_command_with_an_example(name, capsys):
    assert cli.main([name, "--help"]) == 0
    flag = capsys.readouterr().out
    assert cli.main(["ajuda", name]) == 0
    assert capsys.readouterr().out == flag
    assert "Exemplo: /" in flag and "(no terminal: anaconda " + name in flag
    assert "Repository actions" not in flag


# ---------------------------------------------------------------- items 10, 16: labels and terms


def test_architecture_labels_are_portuguese(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/arquitetura"], profile, monkeypatch, capsys)
    for english in ("eligible_files", "unresolved_imports", "eligible python", "not read python", "skipped"):
        assert english not in out, english
    assert "Arquivos elegíveis" in out and "Imports não resolvidos" in out


def test_glossary_terms_in_help_and_provider_view(capsys):
    session = terminal.Session()
    session.execute("/ajuda")
    session.execute("/provedor")
    out = capsys.readouterr().out
    for old in ("Auditoria formal", "AUDIT_ID", "auditorias locais", "do perfil"):
        assert old not in out, old
    assert "ID_DA_ANÁLISE" in out and "revisão pelo modelo" in out.casefold()


def test_plan_secret_note_skips_the_synthetic_focus_file_and_survives_errors(monkeypatch, capsys):
    session = terminal.Session()
    preview = {"selected": ["src/a.py"], "flags": [{"path": "investigation.txt", "line": 1, "rule": "x"},
                                                   {"path": "src/a.py", "line": 2, "rule": "x"}]}
    monkeypatch.setattr(session, "repository_action", lambda action: preview)
    session._plan_secrets({})
    out = capsys.readouterr().out
    assert "1 arquivo com possível segredo bloqueia o envio: src/a.py." in out and "investigation.txt" not in out

    def fail(action):
        raise RuntimeError("falha")
    monkeypatch.setattr(session, "repository_action", fail)
    session._plan_secrets({})
    assert capsys.readouterr().out == ""


def test_docs_say_daybreak_without_argument_shows_the_status():
    text = (__import__("pathlib").Path(__file__).parents[1] / "docs" / "anaconda.md").read_text(encoding="utf-8")
    assert "`/daybreak` ou `/daybreak on`" not in text and "`/daybreak on`" in text


def test_plan_names_the_model_service(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/plano"], profile, monkeypatch, capsys)
    assert "Serviço do modelo: Codex CLI" in out and "codex-exec" not in out


# ---------------------------------------------------------------- items 14, 15: plain layout


def test_plain_title_separates_its_note():
    out = io.StringIO()
    theme.emit(theme.Title("Regras locais", note="análise sem enviar nada", lead=False), stream=out)
    assert out.getvalue() == "Regras locais · análise sem enviar nada\n"


def test_plain_lens_coverage_counts_are_right_aligned(capsys):
    lens_ui.handle_lenses(terminal.Session(), "cobertura")
    rows = [line for line in capsys.readouterr().out.splitlines() if line.startswith("  ")]
    ends = {re.search(r"\d+/\d+", line).end() for line in rows}
    assert len(ends) == 1, rows


# ---------------------------------------------------------------- E1-E4: rich only


def test_farewell_tints_the_counts_with_the_scale():
    m = theme.Mode(rich=True, color=True, unicode=True, width=80)
    styles = {style for style, text in motion.farewell(m, 3, 12) if any(c.isdigit() for c in text)}
    assert styles and all(style.startswith("class:scale.") for style in styles)


def test_active_lenses_get_a_diamond_in_rich_mode_only(capsys, rich_tty):
    lens_ui.handle_lenses(terminal.Session(lenses=("injecao",)), "")
    out = capsys.readouterr().out
    assert "◆ injecao" in out and "◆ caminho" not in out


def test_rich_lens_coverage_bars_use_the_scale_gradient(monkeypatch, rich_tty):
    rich_tty(color=True)
    fragments = []
    monkeypatch.setattr(lens_ui, "emit", lambda *blocks, **kw: fragments.extend(theme.render(list(blocks), theme.mode())))
    lens_ui.handle_lenses(terminal.Session(), "cobertura")
    assert any(style.startswith("class:scale.") for style, _ in fragments)


def test_empty_search_suggests_another_term_in_rich_mode_only(project, monkeypatch, capsys, rich_tty):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/buscar zzzinexistente"], profile, monkeypatch, capsys)
    assert "No matches. Try a different term or run /analyze." in out
    monkeypatch.setattr(theme, "_is_tty", lambda stream: False)  # plain mode: no extra hint
    out = _console([f'/repo "{repo}"', "/buscar zzzinexistente"], profile, monkeypatch, capsys)
    assert "Try a different term" not in out
