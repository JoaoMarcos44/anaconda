"""A line that failed runs again when the person asks for it in words."""
import time

import pytest

from anaconda_harness import retry_line, terminal, terminal_dispatch
from anaconda_harness.display import Cancelled
from anaconda_harness.review import ProviderError


@pytest.mark.parametrize("line", ["tente de novo", "Tenta de novo", "tentar novamente", "de novo", "repita a pergunta", "repete", "Tente novamente, por favor.", "refaça a pergunta", "pergunte de novo",
                                  "try again", "Try it again!", "retry", "again", "repeat the question", "please try again", "inténtalo de nuevo", "otra vez", "ok, tente de novo", "tente  de  novo", "mande de novo"])
def test_the_request_to_repeat_is_recognized(line):
    assert retry_line.asked(line)


@pytest.mark.parametrize("line", ["tente de novo com o arquivo preco.py", "por que ele tenta de novo?", "retry()", "o que faz retry?", "again and again", "repita o teste de total", "novo", "", "de novo o erro aparece", "sim",
                                  "repita " * 9000, "tente de novo" + " " * 90000 + "x"])
def test_a_question_that_only_looks_like_it_is_sent(line):
    start = time.perf_counter()
    assert not retry_line.asked(line) and time.perf_counter() - start < 0.2


@pytest.fixture
def session(monkeypatch):
    state = terminal.Session()
    asked, failures = [], []

    def ask(question, *args, **kwargs):
        asked.append(question)
        if failures and (failure := failures.pop(0)) is not None:
            raise failure
    monkeypatch.setattr(state, "ask", ask)
    return state, asked, failures


@pytest.mark.parametrize("failure", [ProviderError("network_error", "A conexão caiu."), Cancelled("Cancelado. Nada foi enviado."), KeyboardInterrupt()])
def test_the_failed_question_is_asked_again(session, monkeypatch, capsys, failure):
    state, asked, failures = session
    failures.append(failure)
    if isinstance(failure, KeyboardInterrupt):
        state.execute("o que faz a função soma?")
    else:
        with pytest.raises(type(failure)):
            state.execute("o que faz a função soma?")
    monkeypatch.setattr(state, "execute_command", lambda *args, **kwargs: None)
    state.execute("/login")  # a command between the two does not lose the question
    state.execute("tente de novo")
    assert asked == ["o que faz a função soma?"] * 2 and "Repeating: o que faz a função soma?" in capsys.readouterr().out
    state.execute("tente de novo")  # it worked, so these words are a question for the model now
    assert asked[2] == "tente de novo" and state.failed_line == ""


def test_a_login_that_fails_does_not_replace_the_question(session, monkeypatch):
    state, asked, failures = session
    failures.append(ProviderError("authentication_rejected", "x"))
    with pytest.raises(ProviderError):
        state.execute("como funciona o login?")
    monkeypatch.setattr(state, "execute_command", lambda *args, **kwargs: (_ for _ in ()).throw(ProviderError("authentication_rejected", "x")))
    with pytest.raises(ProviderError):
        state.execute("/login sign-in")
    monkeypatch.setattr(state, "execute_command", lambda *args, **kwargs: None)
    state.execute("/login sign-in")
    state.execute("tente de novo")
    assert asked == ["como funciona o login?"] * 2


def test_the_new_try_can_fail_too(session):
    state, asked, failures = session
    failures += [ProviderError("network_error", "x"), ProviderError("network_error", "x"), None]
    for line in ("como funciona o login?", "try again"):
        with pytest.raises(ProviderError):
            state.execute(line)
    state.execute("retry")
    assert asked == ["como funciona o login?"] * 3


def test_another_question_replaces_the_failed_one(session):
    state, asked, failures = session
    failures += [ProviderError("network_error", "x"), None]
    with pytest.raises(ProviderError):
        state.execute("como funciona o login?")
    state.execute("como funciona a venda?")
    state.execute("de novo")
    assert asked[-1] == "de novo"


def test_the_login_reminds_of_the_question(session, capsys):
    state, _, failures = session
    failures.append(ProviderError("authentication_rejected", "x"))
    with pytest.raises(ProviderError):
        state.execute("como funciona " + "muito " * 40 + "isso?")
    terminal_dispatch._codex_login_ready(state)
    out = capsys.readouterr().out
    assert "Type try again to repeat: como funciona muito" in out and "…" in out and "isso?" not in out
    state.failed_line = "/login sign-in"
    terminal_dispatch._codex_login_ready(state)
    assert "try again" not in capsys.readouterr().out
