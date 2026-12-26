"""A new computer: what is missing is said in the order in which it is installed."""
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, codex, display, executables, terminal_views
from anaconda_harness.review import ProviderError


@pytest.fixture
def computer(monkeypatch):
    def set_up(*, git=True, npm=True, codex_there=False, windows=False):
        monkeypatch.setattr(executables.shutil, "which", lambda name, *_, **__: f"/bin/{name}" if npm and name == "npm" else None)
        monkeypatch.setattr(executables, "os", SimpleNamespace(name="nt" if windows else "posix", environ={}))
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


@pytest.fixture
def offline(monkeypatch, tmp_path):
    from anaconda_harness import claude_code, local_tools, terminal

    def forbidden(*args, **kwargs):
        pytest.fail("An installation hint must not start a client, ask for consent or send a prompt")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(terminal, "client_present", terminal._client_present)
    monkeypatch.setattr(terminal, "_confirm_send", forbidden)
    monkeypatch.setattr(terminal.Conversation, "ask", forbidden)
    monkeypatch.setattr(codex, "capture", forbidden)
    monkeypatch.setattr(claude_code, "_capture", forbidden)
    monkeypatch.setattr(local_tools, "_git_executable", lambda: "/bin/git")

    def configure(language, system, tools):
        monkeypatch.setenv("ANACONDA_LANG", language)
        monkeypatch.setattr(executables, "os", SimpleNamespace(name=system, environ={}))
        monkeypatch.setattr(executables, "shutil", SimpleNamespace(which=lambda name: f"/bin/{name}" if name in tools else None))
        monkeypatch.setattr(codex, "installed_path", lambda: "/bin/codex" if "codex" in tools else None)
        monkeypatch.setattr(claude_code, "installed_path", lambda: "/bin/claude" if "claude-code" in tools else None)
    return configure


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("system", ["nt", "posix"])
@pytest.mark.parametrize("provider,other", [("codex", "claude-code"), ("claude-code", "codex")])
@pytest.mark.parametrize("tools", [(), ("node",), ("node", "npm")])
def test_missing_client_with_an_alternative(offline, capsys, language, system, provider, other, tools):
    from anaconda_harness import terminal
    from anaconda_harness.review import DEFAULT_MODELS

    offline(language, system, (*tools, other))
    session = terminal.Session(provider=provider, model=DEFAULT_MODELS[provider])
    with pytest.raises(ValueError) as caught:
        session.execute("/ask How do I start?")
    question = display.human_error(str(caught.value), console=True)
    assert session.provider == provider and not session.chat.history
    assert ("/provedor " if language == "pt" else "/provider ") + other in question
    assert cli.main(["--provider", provider, "doctor"]) == 0
    diagnosis = capsys.readouterr().out.strip().splitlines()[-1]
    assert cli.main(["--provider", provider, "login"]) == 1
    login = capsys.readouterr().err.strip()
    package = "@anthropic-ai/claude-code" if provider == "claude-code" else "@openai/codex"
    if provider == "codex" and system == "nt":
        package += "@0.180.0"
    command = f"npm install -g {package}"
    for message in (question, diagnosis, login):
        assert message.count("npm install") == 1 and command in message
        assert ("@0.180.0" in message) == (provider == "codex" and system == "nt")
        assert ("winget" in message) == (not tools and system == "nt")
        if "npm" in tools:
            assert "Node.js" not in message
        else:
            if "node" in tools:
                step = "Instale o npm" if language == "pt" else "Install npm"
                assert "Node.js" not in message
            elif system == "nt":
                step = ("Rode" if language == "pt" else "Run") + " winget install OpenJS.NodeJS.LTS"
            else:
                step = "Instale o Node.js" if language == "pt" else "Install Node.js"
            reopen = "abra outro terminal" if language == "pt" else "open another terminal"
            assert message.index(step) < message.index(reopen) < message.index(command)
        assert ("não" in message or "Falta" in message) == (language == "pt")
    if provider == "claude-code":
        assert ("Claude Code (CLI local)" if language == "pt" else "Claude Code (local CLI)") in diagnosis


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_following_the_login_hint_checks_the_same_client(offline, capsys, monkeypatch, language, provider):
    from anaconda_harness import claude_code

    offline(language, "posix", ("codex", "claude-code"))
    checked = []
    monkeypatch.setattr(codex, "logged_in", lambda: checked.append("codex") or True)
    monkeypatch.setattr(claude_code, "authentication_status", lambda: checked.append("claude-code") or {})
    assert cli.main(["--provider", provider, "doctor"]) == 0
    assert not checked
    verdict = capsys.readouterr().out.strip().splitlines()[-1]
    prefix, sep, command = verdict.partition("anaconda ")
    assert sep and "Login" in prefix and cli.main(command.split()) == 0
    assert checked == [provider]
