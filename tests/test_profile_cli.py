"""Drive the CLI with a synthetic profile backend and no external provider."""
from contextlib import contextmanager
import io
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import anaconda_harness
from anaconda_harness import cli, console_ui, private_prompt, providers, rsi, terminal
from review_ledger.models import LedgerError


_PASSWORD = "  sintético com espaços 🔐  "
_DEFAULT = Path(".anaconda")


@pytest.fixture
def storage(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    events = []

    @contextmanager
    def unlock(directory, password):
        assert password == _PASSWORD
        events.append(("open", directory))
        try:
            yield
        finally:
            events.append(("close", directory))

    backend = SimpleNamespace(protected=Mock(return_value=True), protect=Mock(), unlock=unlock, events=events)
    monkeypatch.setattr(anaconda_harness, "encrypted_profile", backend, raising=False)
    monkeypatch.setattr(providers.codex, "complete", Mock(side_effect=AssertionError("unexpected submission")))
    return backend


@pytest.fixture
def hidden(monkeypatch):
    reader = Mock(return_value=_PASSWORD)
    monkeypatch.setattr(private_prompt, "read_hidden", reader)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    return reader


@pytest.mark.parametrize("language,answer,words", [
    ("en", "yes", ("back up", "other windows", "cannot recover", "encrypted")),
    ("pt", "sim", ("backup", "outras janelas", "recuperar", "criptografado")),
])
def test_encrypt_requires_explicit_consent_and_two_matching_passwords(
        storage, hidden, language, answer, words, capsys, monkeypatch):
    monkeypatch.setenv("ANACONDA_LANG", language)
    storage.protected.return_value = False
    consent = Mock(return_value=answer)
    monkeypatch.setattr(console_ui, "ask", consent)
    path = Path("ledger with spaces")
    assert cli.main(["--ledger-dir", str(path), "--encrypt-profile"]) == 0
    consent.assert_called_once()
    assert hidden.call_count == 2
    storage.protect.assert_called_once_with(path, _PASSWORD)
    assert not storage.events
    out, err = capsys.readouterr()
    assert not err and _PASSWORD not in out
    assert str(path.absolute()) in out and all(word in out.lower() for word in words)


@pytest.mark.parametrize("args", [
    ["--encrypt-profile", _PASSWORD], ["--encrypt-profile=" + _PASSWORD],
    ["--encrypt-profile", "--password", _PASSWORD], ["--profile-password=" + _PASSWORD, "--attempts"],
    ["--encrypt-profile " + _PASSWORD, "--authorized"], ["--profile-password " + _PASSWORD, "--authorized"],
    ["--authorized", "--encrypt-profile"], ["--encrypt-profile", "--console"],
    ["--encrypt-profile", "--prompt", _PASSWORD], ["--encrypt-profile", "--repo", "."],
    ["--encrypt-profile", "--ledger-dir", "a", "--ledger-dir=b"],
])
def test_reject_arguments_without_quoting_them(storage, hidden, args, capsys):
    assert cli.main(args) == 2
    storage.protected.assert_not_called()
    storage.protect.assert_not_called()
    hidden.assert_not_called()
    out, err = capsys.readouterr()
    assert err and not out and _PASSWORD not in err


@pytest.mark.parametrize("answer", ["", "no", "s", "n", EOFError(), KeyboardInterrupt()])
def test_no_password_before_explicit_confirmation(storage, hidden, answer, monkeypatch):
    storage.protected.return_value = False
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=[answer]))
    assert cli.main(["--encrypt-profile"]) == (130 if isinstance(answer, KeyboardInterrupt) else 1)
    hidden.assert_not_called()
    storage.protect.assert_not_called()


@pytest.mark.parametrize("repeat", ["different", EOFError(), ValueError("input unavailable"), KeyboardInterrupt()])
def test_failed_second_read_never_converts(storage, hidden, repeat, monkeypatch, capsys):
    storage.protected.return_value = False
    monkeypatch.setattr(console_ui, "ask", lambda prompt: "yes")
    hidden.side_effect = [_PASSWORD, repeat]
    assert cli.main(["--encrypt-profile", "--ledger-dir=demo"]) == (130 if isinstance(repeat, KeyboardInterrupt) else 1)
    storage.protect.assert_not_called()
    out, err = capsys.readouterr()
    assert err and _PASSWORD not in out + err


def test_already_encrypted_does_not_overwrite(storage, hidden):
    assert cli.main(["--encrypt-profile"]) == 1
    storage.protect.assert_not_called()
    hidden.assert_not_called()


@pytest.mark.parametrize("args", [["--encrypt-profile"], ["--attempts"], [], ["--console", "--authorized"]])
def test_no_pipe_or_environment_password(storage, args, monkeypatch, capsys):
    storage.protected.return_value = "--encrypt-profile" not in args
    source = io.StringIO("yes\n" + _PASSWORD + "\n" + _PASSWORD + "\n")
    monkeypatch.setattr(sys, "stdin", source)
    monkeypatch.setenv("ANACONDA_PROFILE_PASSWORD", _PASSWORD)
    monkeypatch.setenv("ANACONDA_PASSWORD", _PASSWORD)
    assert cli.main(args) == 1
    assert source.tell() == 0 and not storage.events
    storage.protect.assert_not_called()
    out, err = capsys.readouterr()
    assert "terminal" in err.lower() and _PASSWORD not in out + err


@pytest.mark.parametrize("args,path", [
    ([], _DEFAULT), (["--console", "--ledger-dir", "demo"], Path("demo")),
    (["history", "--ledger-dir=demo"], Path("demo")), (["historico"], _DEFAULT),
    (["private", "--authorized"], _DEFAULT), (["privado"], _DEFAULT),
])
def test_console_opens_exactly_once_and_releases_on_exit(storage, hidden, args, path, monkeypatch):
    def session(**kwargs):
        assert storage.events == [("open", path)] and _PASSWORD not in repr(kwargs)
        return 0

    monkeypatch.setattr(terminal, "session", session)
    assert cli.main(args) == 0
    storage.protected.assert_called_once_with(path)
    hidden.assert_called_once()
    assert storage.events == [("open", path), ("close", path)]


@pytest.mark.parametrize("error", [ValueError("password rejected"), LedgerError("storage_error", "cannot open"), KeyboardInterrupt()])
def test_unlock_failure_stops_before_any_submission(storage, hidden, error, capsys):
    @contextmanager
    def reject(directory, password):
        assert directory == _DEFAULT and password == _PASSWORD
        raise error
        yield

    storage.unlock = reject
    assert cli.main(["--authorized", "--prompt", "Qual é o escopo?"]) == (130 if isinstance(error, KeyboardInterrupt) else 1)
    out, err = capsys.readouterr()
    assert not out and err and _PASSWORD not in err
    providers.codex.complete.assert_not_called()


def test_only_the_question_reaches_the_provider(storage, hidden, monkeypatch, capsys, tmp_path):
    def complete(*args, **kwargs):
        assert storage.events == [("open", _DEFAULT)]
        assert _PASSWORD not in repr((args, kwargs))
        return "Resposta de teste.", None

    send = Mock(side_effect=complete)
    monkeypatch.setattr(providers.codex, "complete", send)
    assert cli.main(["--authorized", "--prompt", "Qual é o escopo?"]) == 0
    send.assert_called_once()
    out, err = capsys.readouterr()
    assert "Resposta de teste." in out and _PASSWORD not in out + err
    assert storage.events == [("open", _DEFAULT), ("close", _DEFAULT)]
    assert all(_PASSWORD.encode() not in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())


@pytest.mark.parametrize("encrypted", [True, False])
def test_profile_read_and_json_callback(storage, hidden, encrypted, monkeypatch):
    storage.protected.return_value = encrypted
    path = Path("demo")

    def attempts(directory, query):
        assert directory == path and query == ""
        assert storage.events == ([("open", path)] if encrypted else [])
        return []

    monkeypatch.setattr(cli, "recent_attempts", attempts)
    results = []
    assert cli.main(["--attempts", "--ledger-dir=demo"], on_json=results.append) == 0
    assert results == [{"attempts": []}]
    assert hidden.call_count == int(encrypted)
    assert storage.events == ([("open", path), ("close", path)] if encrypted else [])


def test_repository_error_releases_profile(storage, hidden, monkeypatch):
    def fail(request, **kwargs):
        assert storage.events == [("open", request.profile)]
        assert _PASSWORD not in repr(request)
        raise LedgerError("storage_error", "read failed")

    monkeypatch.setattr(cli.repository_actions, "run", fail)
    assert cli.main(["--analyze", "--authorized", "--repo", ".", "--scope", "."]) == 1
    assert storage.events == [("open", _DEFAULT), ("close", _DEFAULT)]


@pytest.mark.parametrize("cycle", ["cycle", "ciclo"])
def test_rsi_cycle_uses_the_selected_profile(storage, hidden, monkeypatch, cycle):
    path = Path("demo")

    def prepare(repo, scope, directory, *args, **kwargs):
        assert directory == path and storage.events == [("open", path)]
        assert _PASSWORD not in repr((repo, scope, args, kwargs))
        return SimpleNamespace(commit="a" * 40, targets=("module.py",), neighbors=(), estimated_tokens=100,
                               policy=SimpleNamespace(allow_send=False))

    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    assert cli.main(["rsi", cycle, "--preview", "--repo", ".", "--scope", ".", "--ledger-dir=demo"]) == 0
    assert storage.events == [("open", path), ("close", path)]


@pytest.mark.parametrize("encrypted", [False, True])
def test_rsi_status_reads_the_selected_profiles_journal(storage, hidden, monkeypatch, encrypted):
    path = Path("demo")
    storage.protected.return_value = encrypted

    def status(args):
        assert args.ledger_dir == path
        assert storage.events == ([("open", path)] if encrypted else [])
        return 0

    monkeypatch.setattr(rsi, "_status", status)
    assert cli.main(["rsi", "status", "--ledger-dir", str(path)]) == 0
    storage.protected.assert_called_once_with(path)
    assert hidden.call_count == int(encrypted)
    assert storage.events == ([("open", path), ("close", path)] if encrypted else [])


@pytest.mark.parametrize("args", [["--skills"], ["--rules"], ["help"], ["historico", "--help"]])
def test_profile_free_commands_do_not_prompt(storage, hidden, args):
    assert cli.main(args) == 0
    storage.protected.assert_not_called()
    hidden.assert_not_called()


@pytest.mark.parametrize("flag", ["--help", "--version"])
def test_help_and_version_are_independent_of_the_profile(storage, hidden, flag, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([flag])
    assert exit_info.value.code == 0
    if flag == "--help":
        assert "--encrypt-profile" in capsys.readouterr().out
    storage.protected.assert_not_called()
    hidden.assert_not_called()


@pytest.mark.parametrize("error", [ValueError("password too short"), LedgerError("storage_error", "database busy")])
def test_failed_conversion_never_reports_success(storage, hidden, error, monkeypatch, capsys):
    storage.protected.return_value = False
    storage.protect.side_effect = error
    monkeypatch.setattr(console_ui, "ask", lambda prompt: "yes")
    assert cli.main(["--encrypt-profile"]) == 1
    storage.protect.assert_called_once_with(_DEFAULT, _PASSWORD)
    out, err = capsys.readouterr()
    assert str(error) in err and "Profile database encrypted." not in out and _PASSWORD not in out + err


def test_rsi_rejects_an_incomplete_request_before_asking_for_a_password(storage, hidden):
    assert cli.main(["rsi", "cycle"]) == 2
    storage.protected.assert_not_called()
    hidden.assert_not_called()


@pytest.mark.parametrize("args", [[], ["--attempts"], ["--encrypt-profile"]])
def test_unknown_profile_state_never_falls_back_to_plaintext(storage, hidden, args, monkeypatch):
    storage.protected.side_effect = LedgerError("profile_locked", "profile unavailable")
    monkeypatch.setattr(terminal, "session", Mock(side_effect=AssertionError("unexpected session")))
    monkeypatch.setattr(cli, "recent_attempts", Mock(side_effect=AssertionError("unexpected read")))
    assert cli.main(args) == 1
    storage.protect.assert_not_called()
    hidden.assert_not_called()
    assert not storage.events


@pytest.mark.parametrize("command", ["model", "models"])
@pytest.mark.parametrize("mode", ["interactive", "explicit-text", "redirected"])
def test_model_catalog_unlocks_the_profile_only_when_opening_a_session(
        storage, hidden, command, mode, monkeypatch, capsys):
    from anaconda_harness import codex_models

    interactive = mode == "interactive"

    def catalog():
        assert storage.events == ([("open", _DEFAULT)] if interactive else [])
        return {"models": [{"id": "gpt-fixture", "reasoning_efforts": [], "default_reasoning_effort": None}]}

    monkeypatch.setattr(codex_models, "catalog", catalog)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: mode != "redirected")
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("1\n/exit\n"))
    args = [command, "--format", "text"] if mode == "explicit-text" else [command]
    assert cli.main(args) == 0
    out, err = capsys.readouterr()
    assert not err and "gpt-fixture" in out and _PASSWORD not in out
    if interactive:
        assert "Selected model: gpt-fixture" in out
        hidden.assert_called_once()
        assert storage.events == [("open", _DEFAULT), ("close", _DEFAULT)]
    else:
        assert "anaconda --console models" in out
        storage.protected.assert_not_called()
        hidden.assert_not_called()
