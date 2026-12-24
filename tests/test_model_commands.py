"""The Codex catalogue is an explicit operation, separate from prompt submission."""
import json
import sys
from types import SimpleNamespace

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli, commands


@pytest.mark.parametrize("word", ["modelos", "/modelos", "models", "/models"])
def test_catalogue_names_are_reserved_locally(word):
    assert commands.parse_command(word) == ("/modelos", "")
    assert commands.COMMANDS["/modelo"][0].startswith("[")


def test_only_bare_model_questions_are_conversational():
    assert commands.parse_command("modelos disponíveis hoje") is None
    for line in ("/modelos disponíveis", "modelos 1", "modelos --inválido", "modelos src/app.py"):
        assert commands.parse_command(line) == ("/modelos", line.split(maxsplit=1)[1])


@pytest.fixture
def catalogue(monkeypatch):
    calls = []

    def get_models():
        calls.append("models")
        return {"provider": "codex", "login": "chatgpt", "source": "codex_cli", "access_verified": False,
                "models": [{"id": "gpt-example", "reasoning_efforts": ["low"], "default_reasoning_effort": "low"}]}

    def reject(*args, **kwargs):
        pytest.fail("catalogue must not use Git, reach a provider or read any source")

    monkeypatch.setitem(sys.modules, "anaconda_harness.codex_models", SimpleNamespace(catalog=get_models))
    monkeypatch.setattr(repository_actions.codex, "review", reject)
    monkeypatch.setattr(cli.Conversation, "ask", reject)
    monkeypatch.setattr("subprocess.Popen", reject)
    monkeypatch.setattr("socket.socket", reject)
    return calls


def test_print_machine_catalogue_without_ledger(catalogue, tmp_path, capsys):
    profile = tmp_path / "profile"
    assert cli.main(["--models", "--format", "json", "--ledger-dir", str(profile)]) == 0
    output, error = capsys.readouterr()
    data = json.loads(output)
    assert not error and catalogue == ["models"] and not profile.exists()
    assert data["models"][0]["id"] == "gpt-example"
    assert data["access_verified"] is False


@pytest.mark.parametrize("extra", [["--repo", "."], ["--prompt", "pergunta"], ["--provider", "claude-code"],
                                   ["--scope", "src"], ["--search", "total"], ["--blue"], ["--model", "gpt-x"]])
def test_incompatible_flags_never_start_discovery(catalogue, capsys, extra):
    assert cli.main(["--models", *extra]) == 1
    output, error = capsys.readouterr()
    assert error and not output and not catalogue


def test_catalogue_help_has_no_login_or_query_side_effects(catalogue, capsys):
    assert cli.main(["ajuda", "modelos"]) == 0
    out = capsys.readouterr().out
    assert "/modelo" in out and "Codex" in out and not catalogue
