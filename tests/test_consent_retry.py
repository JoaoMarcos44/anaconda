"""A retry of a cancelled operation must pass through its original confirmation again."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, console_ui, i18n, providers, repository_discovery, terminal
from anaconda_harness.experiment_data import fixture_repository
from .discovery_support import discovery_root as discovery_root


@pytest.fixture
def shop(tmp_path, monkeypatch):
    repo = tmp_path / "shop"
    fixture_repository(repo, {"price.py": "def price(): return 2\n", "stock.py": "units = 3\n"}, "shop")
    monkeypatch.chdir(repo)
    send = Mock(return_value=("local answer", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(providers.claude_code, "complete", Mock(side_effect=AssertionError("unexpected chat")))
    for client in (providers.codex, providers.claude_code):
        monkeypatch.setattr(client, "review", Mock(side_effect=AssertionError("unexpected review")))
    return repo, tmp_path / "profile", send


@pytest.mark.parametrize("language, command, retry, refusal", [
    ("en", ["implement", "--target", "price.py", "Round prices"], "try again", "no"),
    ("pt", ["auditar", "--provider", "claude-code"], "tente de novo", KeyboardInterrupt()),
])
def test_refusing_the_initial_request_and_retry_sends_nothing(
        shop, monkeypatch, capsys, language, command, retry, refusal):
    repo, profile, send = shop
    console = Mock()
    console.confirm.side_effect = [refusal, ""]
    console.read.side_effect = [retry, "/quit"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    with i18n.using(language):
        assert cli.main(["--console", "--ledger-dir", str(profile), *command]) == 0
    out, err = capsys.readouterr()
    send.assert_not_called()
    assert not err and not profile.exists()
    assert console.confirm.call_count == 2 and console.confirm.call_args_list[0] == console.confirm.call_args_list[1]
    assert out.count("price.py") >= 2 and (repo / "price.py").read_text("utf-8") == "def price(): return 2\n"


@pytest.mark.parametrize("language, retry", [("en", "retry"), ("pt", "repita a pergunta")])
def test_retry_of_explicit_question_preserves_the_question_and_asks_again(shop, monkeypatch, language, retry):
    repo, profile, send = shop
    question = "Fix price.py"
    console = Mock()
    console.confirm.side_effect = ["", "sim"]
    console.read.side_effect = [retry, "/quit"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    with i18n.using(language):
        assert cli.main(["--console", "--repo", str(repo), "--ledger-dir", str(profile), "ask", question]) == 0
    assert console.confirm.call_count == 2
    send.assert_called_once()
    wire = send.call_args.args[0]
    assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": question}
    assert "def price()" in wire and "units = 3" not in wire


@pytest.mark.parametrize("response, expected", [("não", 1), (EOFError(), 1), (KeyboardInterrupt(), 130)])
@pytest.mark.parametrize("command", [
    ["ask", "Explain price.py"], ["audit", "--provider", "claude-code"], ["implement", "Round prices"],
])
def test_stopping_initial_consent_in_a_pipe_has_no_side_effects(
        shop, monkeypatch, capsys, command, response, expected):
    repo, profile, send = shop
    answer = Mock(side_effect=[response])
    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    assert cli.main(["--console", "--repo", str(repo), "--ledger-dir", str(profile), *command]) == expected
    answer.assert_called_once()
    send.assert_not_called()
    out, err = capsys.readouterr()
    assert err and "Traceback" not in out + err and not profile.exists()


@pytest.mark.parametrize("number, between", [("9", "/help"), ("1", None)])
def test_retry_of_failed_checkout_choice_refreshes_the_list_without_sending_a_number(
        shop, discovery_root, monkeypatch, number, between):
    repo, profile, send = shop
    assert repo.parent == discovery_root and repository_discovery.is_repository(repo)
    assert not repository_discovery.is_repository(repo / "gone")
    discover = Mock(side_effect=[(repo / "gone",), (repo,)])
    monkeypatch.setattr(repository_discovery, "discover_repositories", discover)
    session = terminal.Session(repo=repo.parent, data_dir=profile)
    session.execute("List local repositories")
    with pytest.raises(ValueError, match="number|checkout"):
        session.execute(number)
    if between:
        session.execute(between)
    session.execute("try again")
    send.assert_not_called()
    assert session.repository_choices == (repo,) and session.repo == repo.parent
    session.execute("1")
    assert session.repo == repo and not session.use_sources and not profile.exists()
    assert discover.call_count == 2 and not session.repository_choices
    send.assert_not_called()


@pytest.mark.parametrize("mode", [[], ["--console"]])
def test_interrupt_during_initial_natural_request_preparation_stops_a_script(
        shop, monkeypatch, capsys, mode):
    repo, profile, send = shop
    prepare = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr("anaconda_harness.implementation.prepare", prepare)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    next_line = Mock(side_effect=EOFError)
    monkeypatch.setattr("builtins.input", next_line)
    result = cli.main([*mode, "--repo", str(repo), "--ledger-dir", str(profile), "Fix the bug in price.py"])
    prepare.assert_called_once()
    send.assert_not_called()
    assert not profile.exists()
    assert result == 130 and capsys.readouterr().err
    next_line.assert_not_called()


@pytest.mark.parametrize("operation, stop", [("test", ""), ("apply", KeyboardInterrupt())])
def test_retry_of_initial_patch_review_repeats_both_confirmations_before_execution(
        tmp_path, monkeypatch, operation, stop):
    from anaconda_harness import implementation, ledger, patch_ui
    from tests.test_implementation import FILES, GOOD

    repo, profile = tmp_path / "shop", tmp_path / "profile"
    fixture_repository(repo, FILES, "base")
    send = Mock(return_value=(GOOD, None))
    monkeypatch.setattr(providers.codex, "complete", send)
    args = ["--repo", str(repo), "--scope", ".", "--ledger-dir", str(profile)]
    assert cli.main([*args, "--authorized", "implement", "Corrigir a soma"]) == 0
    record, = ledger.patches(profile)
    assert record["estado"] == "VALIDADO"
    console = Mock()
    console.confirm.side_effect = ["yes", stop, "sim", ""]
    console.read.side_effect = ["retry", "/quit"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    monkeypatch.setattr(implementation, "verify_after_review", Mock(side_effect=AssertionError("unexpected tests")))
    monkeypatch.setattr(implementation, "apply", Mock(side_effect=AssertionError("unexpected write")))
    assert cli.main([*args, "--console", operation, record["id"]]) == 0
    send.assert_called_once()
    first, second, third, fourth = console.confirm.call_args_list
    assert first == third and second == fourth and first != second
    assert ledger.patches(profile) == [record]
    assert all((repo / path).read_text("utf-8") == text for path, text in FILES.items())
    assert not (repo / "tests/test_soma_novo.py").exists()


def test_retry_of_a_request_with_ambiguous_files_asks_for_a_new_choice(
        tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "shops", tmp_path / "profile"
    fixture_repository(repo, {"east/shop.py": "pass\n", "west/shop.py": "pass\n"}, "shops")
    send = Mock(side_effect=AssertionError("unexpected request"))
    monkeypatch.setattr(providers.codex, "complete", send)
    console = Mock()
    console.confirm.side_effect = ["1", "", "2", "no"]
    console.read.side_effect = ["retry", "/quit"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    assert cli.main(["--console", "--repo", str(repo), "--ledger-dir", str(profile), "Fix the bug in shop.py"]) == 0
    out, err = capsys.readouterr()
    send.assert_not_called()
    assert not err and not profile.exists()
    first, second, third, fourth = console.confirm.call_args_list
    assert first == third and second == fourth and first != second
    assert out.count("east/shop.py") == out.count("west/shop.py") >= 3


def test_retry_does_not_reuse_an_initial_authorization(shop, monkeypatch):
    from anaconda_harness.review import ProviderError

    repo, profile, send = shop
    send.side_effect = [ProviderError("network_error", "offline"), ("reply", None)]
    console = Mock()
    console.confirm.side_effect = ["", "yes"]
    console.read.side_effect = ["retry", "retry", "/quit"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
    assert cli.main(["--console", "--authorized", "--scope", ".", "--repo", str(repo),
                     "--ledger-dir", str(profile), "--prompt", "Explain price.py"]) == 0
    assert console.confirm.call_count == 2 and send.call_count == 2
    first, second = (call.args[0] for call in send.call_args_list)
    assert first == second and "Explain price.py" in second and "def price()" in second


def test_an_initial_privacy_refusal_never_offers_the_line_back(shop, capsys):
    from uuid import uuid4

    repo, profile, send = shop
    session = terminal.Session(repo=repo, data_dir=profile)
    console = Mock()
    marker = uuid4().hex
    command = ("/perguntar", "password=" + marker)
    assert not terminal._initial_command(session, command, console, authorized=False)
    send.assert_not_called()
    console.bring_back.assert_not_called()
    assert not session.failed_line and not profile.exists()
    assert marker not in "".join(capsys.readouterr())
