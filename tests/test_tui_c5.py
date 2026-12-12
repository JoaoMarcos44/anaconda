"""Ciclo 5 de UX da TUI/CLI: textos para pessoas mudam; JSON, códigos de saída e prompts ao modelo não."""
from __future__ import annotations

import io
import subprocess
import sys

import pytest

from anaconda_harness import cli, terminal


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
    commit(repo)
    return repo, tmp_path / "perfil"


@pytest.fixture
def no_send(monkeypatch):
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    monkeypatch.setattr(terminal.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))


def _console(lines, data_dir, monkeypatch, capsys, **kwargs):
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join([*lines, "/sair"]) + "\n"))
    assert terminal.session(data_dir=data_dir, **kwargs) == 0
    return capsys.readouterr().out


# ---------------------------------------------------------------- item 1: Git Bash converts /command into a path


@pytest.mark.parametrize("word", ["C:/Program Files/Git/ajuda", "D:/Ferramentas/Git/ajuda", "C:/msys64/ajuda"])
def test_git_bash_converted_help_runs_the_help(word, monkeypatch, capsys, no_send):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    assert cli.main([word]) == 0
    assert "Comandos da sessão" in capsys.readouterr().out


def test_git_bash_converted_command_keeps_its_arguments(monkeypatch, capsys, no_send):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    assert cli.main(["C:/Program Files/Git/ajuda", "ler"]) == 0
    assert "/ler" in capsys.readouterr().out


def test_git_bash_converted_command_uses_exepath(monkeypatch, capsys, no_send):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", "E:\\Apps\\PortableGit")
    assert cli.main(["E:/Apps/PortableGit/ajuda", "ler"]) == 0
    assert "/ler" in capsys.readouterr().out


def test_git_bash_converted_unknown_name_is_refused_and_not_sent(monkeypatch, capsys, no_send):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    assert cli.main(["C:/Program Files/Git/qualquercoisa"]) == 2
    err = capsys.readouterr().err
    assert "O Git Bash converteu /qualquercoisa em caminho. Use anaconda qualquercoisa (sem barra)." in err


def test_portuguese_alias_with_id_in_the_cli_is_a_command(monkeypatch, capsys, no_send, project):
    repo, data = project
    code = cli.main(["achados", "audit_0123456789abcdef", "--repo", str(repo), "--ledger-dir", str(data)])
    assert code == 1  # unknown analysis: a local error, nothing sent
    assert "não encontrado" in capsys.readouterr().err


def test_cli_hints_use_the_form_without_slash():
    from anaconda_harness import cli_help
    from anaconda_harness.display import human_error
    assert "anaconda /" not in " ".join(text for pair in cli_help.USAGE for text in pair)
    assert "anaconda achados ID_DA_ANÁLISE" in human_error("ID do achado não encontrado: x.", console=False)


# ---------------------------------------------------------------- itens 2, 3 e 4: Git em português, pasta sem Git


NOT_A_REPO = "Esta pasta não é um repositório Git. Use /repo CAMINHO ou rode git init."
NO_COMMITS = "O repositório ainda não tem commits. Rode git add . e git commit -m inicial."


@pytest.fixture
def plain_dir(tmp_path):
    folder = tmp_path / "solta"
    folder.mkdir()
    return folder


@pytest.fixture
def empty_repo(tmp_path):
    repo = tmp_path / "vazio"
    repo.mkdir()
    git(repo, "init", "-q")
    return repo


def test_repository_state_tells_folder_empty_and_ready(plain_dir, empty_repo, project):
    from anaconda_harness.snapshot import repository_state
    assert repository_state(plain_dir) == "none"
    assert repository_state(empty_repo) == "empty"
    assert repository_state(project[0]) == "repo"


def test_repo_on_a_plain_folder_says_it_is_not_git(plain_dir, tmp_path, monkeypatch, capsys):
    out = _console([f'/repo "{plain_dir}"'], tmp_path / "perfil", monkeypatch, capsys)
    assert NOT_A_REPO in out


def test_repo_without_commits_says_how_to_commit(empty_repo, tmp_path, monkeypatch, capsys):
    out = _console([f'/repo "{empty_repo}"', "/escopo app"], tmp_path / "perfil", monkeypatch, capsys)
    assert NO_COMMITS in out


def test_repo_success_shows_the_next_step(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"'], profile, monkeypatch, capsys)
    assert "Repositório selecionado" in out and "Próximo passo: /analisar" in out


def test_scope_outside_a_repository_is_refused(plain_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(plain_dir)
    out = _console(["/escopo qualquer/coisa", "/contexto"], tmp_path / "perfil", monkeypatch, capsys)
    assert NOT_A_REPO in out and "Escopo selecionado" not in out


def test_welcome_warns_when_the_folder_is_not_git(plain_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(plain_dir)
    out = _console([], tmp_path / "perfil", monkeypatch, capsys)
    assert "Sem repositório Git nesta pasta — use /repo CAMINHO" in out


def test_welcome_is_quiet_inside_a_repository(project, monkeypatch, capsys):
    repo, profile = project
    monkeypatch.chdir(repo)
    assert "Sem repositório Git" not in _console([], profile, monkeypatch, capsys)


def test_generic_git_failure_names_the_cause_when_known(plain_dir, empty_repo):
    from anaconda_harness.display import human_error
    assert human_error("Git command failed", console=True, repo=plain_dir) == NOT_A_REPO
    assert human_error("Git command failed", console=True, repo=empty_repo) == NO_COMMITS
    assert human_error("Git command failed", console=False, repo=plain_dir) == (
        "Esta pasta não é um repositório Git. Use --repo CAMINHO ou rode git init.")


@pytest.mark.parametrize("raised, console, expected", [
    ("Git tree exceeds entry limit", True, "O repositório tem arquivos demais para ler de uma vez (limite de 50000). "
                                           "Use /escopo PASTA para focar uma parte."),
    ("Git tree exceeds entry limit", False, "O repositório tem arquivos demais para ler de uma vez (limite de 50000). "
                                            "Use --scope PASTA para focar uma parte."),
    ("Git executable not found in absolute PATH entries", True,
     "O Git não foi encontrado. Instale o Git e confira com git --version."),
    ("Git tree command failed", True, "O Git não conseguiu listar os arquivos do commit."),
    ("Git tree could not be read", False, "O Git não conseguiu listar os arquivos do commit."),
])
def test_more_git_errors_are_portuguese(raised, console, expected):
    from anaconda_harness.display import human_error
    assert human_error(raised, console=console) == expected


# ---------------------------------------------------------------- item 17: Codex ausente antes da confirmação


def test_missing_codex_is_said_before_the_send_confirmation(project, monkeypatch, capsys):
    from anaconda_harness import codex, console_ui
    monkeypatch.setattr(terminal, "client_present", terminal._client_present)  # the real check (conftest fakes it)
    monkeypatch.setattr(codex, "installed_path", lambda: None)
    monkeypatch.setattr(console_ui, "ask", lambda *a, **k: pytest.fail("não deve pedir confirmação"))
    monkeypatch.setattr(terminal.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/perguntar onde fica a busca?"], profile, monkeypatch, capsys)
    assert "O Codex CLI não está instalado. Instale-o e confira com /diagnostico." in out


def test_present_codex_keeps_the_flow(project, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(terminal.Conversation, "ask", lambda self, question, *a, **k: asked.append(question)
                        or {"answer": "ok"})
    repo, profile = project
    _console([f'/repo "{repo}"', "/perguntar onde fica a busca?"], profile, monkeypatch, capsys)
    assert asked == ["onde fica a busca?"]
