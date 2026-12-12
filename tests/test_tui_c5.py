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
