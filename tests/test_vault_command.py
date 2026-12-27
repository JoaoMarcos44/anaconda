"""Vault dispatch stays local and carries no user data into the session."""
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from prompt_toolkit.document import Document
from review_ledger.models import LedgerError

import anaconda_harness
from anaconda_harness import cli, console_ui, i18n, private_prompt, prompt_privacy, providers, terminal
from anaconda_harness.commands import parse_command
from anaconda_harness.console_history import CommandHistory


@pytest.fixture
def vault(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    run = Mock(return_value=None)
    monkeypatch.setattr(anaconda_harness, "local_vault", SimpleNamespace(run=run), raising=False)

    def unexpected(*args, **kwargs):
        pytest.fail("vault dispatch must not ask a question or contact a provider")

    monkeypatch.setattr(terminal.Session, "ask", unexpected)
    for provider in providers.PROVIDERS.values():
        monkeypatch.setattr(provider, "_complete", unexpected)
    return run


@pytest.mark.parametrize("alias", ["cofre", "vault", "/cofre", "/vault", "/VAULT", "CÓFRE"])
def test_console_and_cli_pass_only_the_session(vault, alias, tmp_path, monkeypatch):
    assert parse_command(alias) == ("/cofre", "")
    state = terminal.Session(data_dir=tmp_path, last_answer="public")
    state.execute(alias)
    vault.assert_called_once_with(state)
    assert state.last_answer == "public" and not state.failed_line and not state.chat.history
    vault.reset_mock()
    monkeypatch.setattr(terminal, "repository_root", Mock(side_effect=AssertionError("unnecessary Git lookup")))
    assert cli.main([alias, "--authorized", "--ledger-dir", str(tmp_path)]) == 0
    session, = vault.call_args.args
    vault.assert_called_once_with(session)
    assert session.one_shot and session.data_dir == tmp_path and not session.chat.approved
    assert not list(tmp_path.iterdir())


def test_vault_reuses_the_unlocked_profile_until_the_console_closes(vault, tmp_path, monkeypatch, capsys):
    from anaconda_harness import encrypted_profile
    from anaconda_harness.ledger_store import _store

    profile = tmp_path / "profile with spaces"
    password = "  " + uuid4().hex + "  "
    encrypted_profile.protect(profile, password)
    hidden = Mock(return_value=password)
    monkeypatch.setattr(private_prompt, "read_hidden", hidden)
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(prompt_privacy, "read_line", Mock(side_effect=["/vault", "/exit"]))

    def inspect(session):
        assert session.data_dir == profile and not session.one_shot
        with _store(profile).connect() as db:
            assert db.execute("SELECT 1").fetchone()[0] == 1

    vault.side_effect = inspect
    assert cli.main(["--console", f"--ledger-dir={profile}", "cofre"]) == 0
    assert vault.call_count == 2 and vault.call_args_list[0].args[0] is vault.call_args_list[1].args[0]
    hidden.assert_called_once()
    with pytest.raises(LedgerError) as locked, _store(profile).connect():
        pytest.fail("profile should be locked after the console closes")
    assert locked.value.code == "profile_locked"
    out, err = capsys.readouterr()
    assert password.strip() not in out + err


@pytest.mark.parametrize("lang, name, hint", [("pt", "cofre", "sem argumentos"), ("en", "vault", "without arguments")])
def test_help_and_completion_are_local_without_unlocking(vault, lang, name, hint, capsys, monkeypatch):
    unlock = Mock(side_effect=AssertionError("help must not unlock the profile"))
    monkeypatch.setattr(cli.profile_cli, "unlocked", unlock)
    with i18n.using(lang):
        assert cli.main([name, "--help"]) == 0
        out, err = capsys.readouterr()
        assert "/" + name in out and hint in out and not err
        completer = console_ui._ConsoleCompleter(terminal.completion_commands())
        choices = list(completer.get_completions(Document("/" + name[:3]), None))
        assert [item.text for item in choices] == ["/" + name]
    vault.assert_not_called()


@pytest.mark.parametrize("label", [
    "cofre ", "vault ", "/cofre ", "/vault ", "CÓFRE:", "/váult=", "cofre\t",
    "/ask /vault ", "/perguntar /cofre ", "/checkpoint objective /vault ",
])
def test_extra_text_is_neither_a_question_nor_a_retry(vault, label, capsys, tmp_path):
    marker = uuid4().hex
    line = label + marker
    state = terminal.Session(data_dir=tmp_path)
    state.failed_line = "previous"
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        state.execute(line)
    assert marker not in str(error.value)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        state.execute_command("/cofre", marker, authorized=True)
    history = CommandHistory()
    history.append_string(line)
    assert not history.bring_back(line) and not history.get_strings()
    assert not state.failed_line and not state.chat.history and not state.transcript
    out, err = capsys.readouterr()
    assert marker not in out + err and not list(tmp_path.iterdir())
    vault.assert_not_called()


@pytest.mark.parametrize("argv", [
    ["cofre", "{}"], ["vault", "{}", "--authorized"], ["vault", ""], ["/vault={}"], ["cofre: {}"],
    ["--console", "/cofre", "{}"], ["vault", "--model", "{}"], ["--prompt", "{}", "cofre"],
    ["--prompt", "/vault {}", "--authorized"], ["ask", "/cofre", "{}"], ["--repo={}", "vault"],
    ["rsi", "vault", "{}"], ["C:/Git/vault", "{}"],
])
def test_cli_rejects_text_before_unlock_or_dispatch(vault, argv, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", "C:/Git")
    unlock = Mock(side_effect=AssertionError("unexpected unlock"))
    monkeypatch.setattr(cli.profile_cli, "unlocked", unlock)
    marker = uuid4().hex
    assert cli.main([word.format(marker) for word in argv]) == 1
    out, err = capsys.readouterr()
    assert err and marker not in out + err and not list(tmp_path.iterdir())
    vault.assert_not_called()


@pytest.mark.parametrize("argv", [["vault", "--provider", "{}"], ["cofre", "--{}"], ["--vault={}"]])
def test_argparse_never_quotes_a_vault_argument(vault, argv, capsys):
    marker = uuid4().hex
    with pytest.raises(SystemExit) as error:
        cli.main([word.format(marker) for word in argv])
    assert error.value.code == 2 and error.value.__context__ is None
    out, err = capsys.readouterr()
    assert err and marker not in out + err
    vault.assert_not_called()
