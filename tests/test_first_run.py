"""A new computer: what is missing is said in the order in which it is installed."""
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, codex, display, executables, terminal_views
from anaconda_harness.review import ProviderError


@pytest.fixture
def computer(monkeypatch):
    def set_up(*, git=True, npm=True, codex_there=False, windows=False):
        monkeypatch.setattr(executables.shutil, "which", lambda name, *_, **__: f"/bin/{name}" if npm and name == "npm" else None)
        if windows:
            monkeypatch.setattr(executables, "os", SimpleNamespace(name="nt", environ={}))
        monkeypatch.setattr(codex, "installed_path", lambda: "/bin/codex" if codex_there else None)
        monkeypatch.setattr("anaconda_harness.providers.PROVIDERS", {"codex": SimpleNamespace(name="codex", label="Codex CLI", installed_path=lambda: None),
                                                                    "claude-code": SimpleNamespace(name="claude-code", label="Claude Code", installed_path=lambda: None)})
        return {"executables": {"git": {"available": git}}, "providers": {"codex": {"cli_available": codex_there}}}
    return set_up


@pytest.mark.parametrize("state, words", [
    ({"git": False, "npm": False}, ("O Git não foi encontrado",)), ({"npm": False}, ("Faltam o Node.js", "Instale o Node.js, abra outro terminal e rode npm install -g @openai/codex")),
    ({"npm": False, "windows": True}, ("Rode winget install OpenJS.NodeJS.LTS em um terminal, abra outro terminal",)), ({}, ("Falta instalar o Codex CLI: rode npm install -g @openai/codex",)),
    ({"codex_there": True}, ("Codex CLI instalado",))])
def test_the_diagnosis_names_the_first_thing_that_is_missing(computer, state, words):
    text = terminal_views._doctor_verdict(computer(**state), "codex", False).text
    assert all(word in text for word in words)


@pytest.mark.parametrize("npm", [True, False])
def test_a_question_without_a_client(computer, npm):
    computer(npm=npm)
    text = terminal_views.client_missing("codex")
    assert ("Node.js" in text) == (not npm) and "npm install -g @openai/codex" in text
    with pytest.raises(ProviderError) as error:
        executables.verified(None, "ANACONDA_CODEX_SHA256", "Codex")
    assert ("Node.js" in str(error.value)) == (not npm) and error.value.kind == "client_unavailable"


@pytest.mark.parametrize("system, step", [("nt", "winget install --id Git.Git"), ("posix", "git --version")])
def test_a_computer_without_git(monkeypatch, system, step):
    monkeypatch.setattr(display, "os", SimpleNamespace(name=system))
    assert step in display.source_error("Git executable not found in absolute PATH entries", console=False)


@pytest.mark.parametrize("encoding", ["cp850", "cp1252", "ascii"])
def test_the_help_and_the_diagnosis_reach_an_old_console(encoding, monkeypatch, tmp_path):
    import io
    import sys
    from anaconda_harness import launcher
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    monkeypatch.chdir(tmp_path)
    for command in ("ajuda", "diagnostico"):
        raw = io.BytesIO()
        monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding))
        launcher.replace_what_the_encoding_lacks(sys.stdout)
        assert cli.main([command]) == 0
        sys.stdout.flush()
        assert raw.getvalue().decode(encoding)
