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
                                  pytest.param("repita " * 9000, id="long-repetition"),
                                  pytest.param("tente de novo" + " " * 90000 + "x", id="long-spacing")])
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


@pytest.mark.parametrize("login", ["/login sign-in", "/LOGIN sign-in", "login sign-in", "codex login",
                                   "/codex login", "codex login status"])
@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_login_aliases_keep_a_failed_question_until_the_user_retries(session, monkeypatch, tmp_path, capsys, login, outcome):
    from anaconda_harness import codex

    state, asked, failures = session
    state.repo = tmp_path
    state.data_dir = tmp_path / "profile"
    question = "How do I round a price?"
    failures.append(ProviderError("authentication_rejected", "Synthetic question failure."))
    with pytest.raises(ProviderError):
        state.execute(question)

    stops = {"success": None, "failure": ProviderError("authentication_rejected", "Synthetic login failure."),
             "cancel": KeyboardInterrupt()}
    attempts = [stops[outcome]]
    calls = []

    def login_attempt(*args, **kwargs):
        calls.append((args, kwargs))
        if attempts and (stop := attempts.pop(0)) is not None:
            raise stop
        return True

    monkeypatch.setattr(codex, "login_chatgpt", login_attempt)
    monkeypatch.setattr(codex, "logged_in", login_attempt)
    if outcome == "failure":
        with pytest.raises(ProviderError):
            state.execute(login)
    else:
        state.execute(login)
    assert len(calls) == 1 and asked == [question]
    assert state.failed_line == question

    if outcome != "success":
        state.execute("/login sign-in")
    assert asked == [question] and state.failed_line == question
    assert f"Type try again to repeat: {question}" in capsys.readouterr().out
    state.execute("try again")
    assert asked == [question, question] and not state.failed_line
    assert len(calls) == (1 if outcome == "success" else 2)


@pytest.mark.parametrize("login", ["codex login", "/codex login", "login sign-in", "/LOGIN sign-in",
                                   "codex login status", "/login device"])
@pytest.mark.parametrize("previous", [None, "codex login", "/login sign-in"])
def test_successful_login_never_prompts_for_a_repeat_of_login(session, monkeypatch, capsys, tmp_path, login, previous):
    from anaconda_harness import codex

    state, asked, _ = session
    state.repo = tmp_path
    state.data_dir = tmp_path / "profile"
    if previous:
        def fail(*args, **kwargs):
            raise ProviderError("authentication_rejected", "Synthetic login failure.")

        monkeypatch.setattr(codex, "login_chatgpt", fail)
        with pytest.raises(ProviderError):
            state.execute(previous)
        assert state.failed_line == previous
    capsys.readouterr()
    calls = []

    def ready(*args, **kwargs):
        calls.append(1)
        return True

    monkeypatch.setattr(codex, "login_chatgpt", ready)
    monkeypatch.setattr(codex, "logged_in", ready)
    state.execute(login)
    output = " ".join(capsys.readouterr().out.split())
    assert "Codex confirmed" in output
    assert "Type try again to repeat" not in output
    assert not state.failed_line and calls == [1] and not asked


@pytest.mark.parametrize("mistake", ["codex login device", "/CODEX LOGIN status extra", "/login invalid"])
@pytest.mark.parametrize("pending", [False, True])
def test_correcting_a_login_typo_never_replays_the_bad_command(session, monkeypatch, tmp_path, capsys, mistake, pending):
    from anaconda_harness import codex

    state, asked, failures = session
    state.repo = tmp_path
    state.data_dir = tmp_path / "profile"
    question = "What happens when the file is empty?"
    if pending:
        failures.append(ProviderError("authentication_rejected", "Synthetic question failure."))
        with pytest.raises(ProviderError):
            state.execute(question)
    calls = []
    monkeypatch.setattr(codex, "login_chatgpt", lambda: calls.append("sign-in"))
    with pytest.raises(ValueError, match="login"):
        state.execute(mistake)
    assert not calls and asked == ([question] if pending else [])
    capsys.readouterr()
    state.execute("/login sign-in")
    output = " ".join(capsys.readouterr().out.split())
    assert calls == ["sign-in"] and "Codex confirmed" in output
    assert mistake not in output
    assert state.failed_line == (question if pending else "")
    if pending:
        assert f"Type try again to repeat: {question}" in output
        state.execute("try again")
        assert asked == [question, question] and not state.failed_line
    else:
        assert "Type try again" not in output and not asked


def test_codex_prose_remains_a_question_after_a_failed_question(session, tmp_path):
    state, asked, failures = session
    state.repo = tmp_path
    first, second = "How do I round a price?", "codex explains rounding"
    failures.extend([ProviderError("network_error", "offline"), ProviderError("network_error", "offline")])
    for question in (first, second):
        with pytest.raises(ProviderError):
            state.execute(question)
    assert asked == [first, second] and state.failed_line == second


@pytest.mark.parametrize("login", ["/LOGIN sign-in", "login sign-in", "codex login"])
def test_login_alias_never_discloses_a_sensitive_pending_line(session, monkeypatch, capsys, login):
    from anaconda_harness import codex, prompt_privacy

    state, asked, _ = session
    marker = "synthetic-secret-0123456789"
    state.failed_line = "Answer; password=" + marker
    calls = []
    monkeypatch.setattr(codex, "login_chatgpt", lambda: calls.append("login"))
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        state.execute(login)
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err + str(error.value)
    assert not state.failed_line and not calls and not asked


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


@pytest.fixture
def failed_question(session, monkeypatch, tmp_path):
    from anaconda_harness import codex_models

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": [
        {"id": "gpt-first", "reasoning_efforts": ["low"]},
        {"id": "gpt-second", "reasoning_efforts": ["high"]},
    ]})
    state, asked, failures = session
    state.inline_choices = True
    state.data_dir = tmp_path / "profile"
    failures.append(ProviderError("network_error", "offline"))
    question = "How do I round a price?"
    with pytest.raises(ProviderError):
        state.execute(question)
    return state, asked, question


@pytest.mark.parametrize("command", ["/models", "/model", "/effort", "/effort 2", "effort 2 high", "/esforco"])
@pytest.mark.parametrize("interactive", [True, False], ids=["console", "script"])
def test_interrupted_catalog_preserves_the_failed_question(failed_question, monkeypatch, command, interactive):
    from anaconda_harness import codex_models

    state, asked, question = failed_question
    before = state.model, state.effort, state.skill, list(state.chat.history)
    calls = []

    def interrupt():
        calls.append("catalog")
        raise KeyboardInterrupt

    monkeypatch.setattr(codex_models, "catalog", interrupt)
    if interactive:
        state.execute(command)
    else:
        with pytest.raises(KeyboardInterrupt):
            state.execute(command, interactive=False)
    assert calls == ["catalog"] and asked == [question]
    assert state.failed_line == question and state.picker is None
    assert (state.model, state.effort, state.skill, state.chat.history) == before
    assert not state.data_dir.exists()

    state.execute("try again")
    assert asked == [question, question] and not state.failed_line
    assert calls == ["catalog"]


@pytest.mark.parametrize("command", ["/models", "/effort"])
def test_interrupted_catalog_without_a_question_retries_the_menu(session, monkeypatch, command, tmp_path):
    from anaconda_harness import codex_models

    state, asked, _ = session
    state.inline_choices = True
    state.data_dir = tmp_path / "profile"
    calls = []

    def catalog():
        calls.append("catalog")
        if len(calls) == 1:
            raise KeyboardInterrupt
        return {"models": [{"id": "gpt-first", "reasoning_efforts": ["low"]}]}

    monkeypatch.setattr(codex_models, "catalog", catalog)
    state.execute(command)
    assert state.failed_line == command and state.picker is None
    state.execute("try again")
    assert state.picker.values == ("gpt-first",) and not state.failed_line
    assert not asked and len(calls) == 2 and not state.data_dir.exists()


@pytest.mark.parametrize("steps", [
    ("/models", "2"), ("/effort", "2", "high"), ("/effort 2", "back", "2 high"),
    ("/effort", "1", ""), ("/skill", "4"), ("/skill", "code-r"), ("/skill", ""),
])
def test_choosing_settings_does_not_lose_a_failed_question(failed_question, steps):
    state, asked, question = failed_question
    for step in steps:
        state.execute(step)
    assert asked == [question] and state.picker is None
    state.execute("try again")
    assert asked == [question, question] and not state.failed_line


@pytest.mark.parametrize("menu, mistake, correction", [
    ("/skill", "99", "4"), ("/skill", "re", "code-review"), ("/models", "99", "2"),
    ("/effort", "2 low", "2 high"), ("/effort 2", "hgh", "high"), ("/effort 2", "0", ""),
    ("/skill", "skill 99", "4"), ("/effort", "effort 09", "1 low"),
])
def test_a_menu_mistake_and_correction_keep_the_pending_question(failed_question, menu, mistake, correction):
    state, asked, question = failed_question
    state.execute(menu)
    with pytest.raises(ValueError):
        state.execute(mistake)
    assert state.failed_line == question and asked == [question]
    state.execute(correction)
    assert state.picker is None and asked == [question]
    state.execute("try again")
    assert asked == [question, question] and not state.failed_line


@pytest.mark.parametrize("menu", ["/models", "/effort", "/effort 2", "/skill"])
def test_retry_inside_a_picker_repeats_the_question_with_confirmed_settings(failed_question, menu):
    state, asked, question = failed_question
    before = state.model, state.effort, state.skill
    state.execute(menu)
    assert state.picker is not None
    state.execute("try again")
    assert asked == [question, question] and not state.failed_line and state.picker is None
    assert (state.model, state.effort, state.skill) == before and not state.data_dir.exists()


@pytest.mark.parametrize("question", ["effort estimates for testing", "model selection tutorial", "skills available?"])
def test_a_failed_question_that_starts_like_a_setting_still_retries_outside_the_menu(
        session, question, tmp_path):
    state, asked, failures = session
    state.data_dir = tmp_path / "profile"
    state.inline_choices = True
    failures.append(ProviderError("network_error", "offline"))
    with pytest.raises(ProviderError):
        state.execute(question)
    state.execute("/skill")
    assert state.picker is not None
    state.execute("try again")
    assert asked == [question, question] and state.picker is None
    assert not state.failed_line and not state.data_dir.exists()


@pytest.mark.parametrize("wrong", ["99", "re"])
def test_correcting_a_menu_choice_clears_the_failed_choice(session, wrong, tmp_path):
    state, asked, _ = session
    state.data_dir = tmp_path / "profile"
    state.inline_choices = True
    state.execute("/skill")
    with pytest.raises(ValueError):
        state.execute(wrong)
    state.execute("4")
    assert state.skill == "code-review" and not state.failed_line and not asked


@pytest.mark.parametrize("choice", ["2 high", "/model 2 high", "/effort 2 high", "effort 2 high"])
@pytest.mark.parametrize("availability", ["moved", "missing", "unsupported"])
def test_retry_after_login_never_uses_a_different_model_at_the_same_number(
        session, monkeypatch, tmp_path, choice, availability):
    from anaconda_harness import codex, codex_models, console_preferences

    state, asked, _ = session
    state.data_dir = tmp_path / "profile"
    state.inline_choices = True
    state.model, state.effort = "gpt-current", "low"
    models = [{"id": "gpt-current", "reasoning_efforts": ["low"]},
              {"id": "gpt-chosen", "reasoning_efforts": ["low"]}]
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": models})
    monkeypatch.setattr(codex, "login_chatgpt", lambda: None)
    state.execute("/effort")
    with pytest.raises(ValueError, match="supported level"):
        state.execute(choice)
    models[0] = {"id": "gpt-other" if availability == "missing" else "gpt-chosen",
                 "reasoning_efforts": ["low" if availability == "unsupported" else "high"]}
    models[1] = {"id": "gpt-replacement", "reasoning_efforts": ["high"]}
    state.execute("/login sign-in")
    if availability == "moved":
        state.execute("try again")
        assert (state.model, state.effort) == ("gpt-chosen", "high")
        assert console_preferences.load(state.data_dir, "codex") == {"model": "gpt-chosen", "effort": "high"}
    else:
        with pytest.raises(ValueError, match="listed model|supported level"):
            state.execute("try again")
        assert (state.model, state.effort) == ("gpt-current", "low")
        assert not state.data_dir.exists()
    assert not asked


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
