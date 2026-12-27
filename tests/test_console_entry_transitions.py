"""Private arguments must never become a public command, editable retry, or confirmation."""
from io import StringIO
from unittest.mock import Mock
from uuid import uuid4

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import cli, console_ui, prompt_privacy, providers, terminal
from anaconda_harness.console_history import CommandHistory, history_line


def _editor(pipe, screen):
    output = Vt100_Output(screen, lambda: Size(rows=22, columns=100))
    return console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)


def _paste(line):
    return "\x1b[200~" + line + "\x1b[201~"


@pytest.fixture(params=("pt", "en"))
def language(request, monkeypatch):
    monkeypatch.setenv("ANACONDA_LANG", request.param)
    return request.param


@pytest.mark.parametrize("template", [
    "/read /private {}", "/ler /PRÍVADO:{}", "/help /private={}", "/ajuda /privado {}",
    "/repo /prívaté\t{}", "/status /private:{}", "/model private:{}", "/modelo PRIVADO={}",
    "/ask /private {}", "/perguntar /privado:{}", "ask /private {}", "ler /privado {}",
    "/unknown! /private {}", "/inválido /privado {}", "/read %2Fprivado%20{}", "/ler /private%2520{}",
    "/read ／ｐｒｉｖａｔｅ {}", "/ler /pri\u200bvado {}", r"/ask /priva\x74e {}", r"/read \u002Fprivate {}",
    "/help\n/private {}", "first\r\n/privado:{}", "trecho\u2028/privado {}", "hello\n/ask /private {}",
])
def test_neither_commands_nor_failed_lines_can_restore_a_private_argument(template):
    marker = uuid4().hex
    line = template.format(marker)
    history = CommandHistory()
    history.append_string("/help")
    history.append_string(line)
    assert history_line(line) is None
    assert history.get_strings() == ["/help"]
    assert not history.bring_back(line)
    assert list(history.load_history_strings()) == ["/help"]
    assert not history.again
    assert prompt_privacy.sensitive_entry(line)


@pytest.mark.parametrize("template", [
    "/read /private {}", "/ler /PRÍVADO:{}", "/ask /private {}", "/perguntar /privado={}",
    "/unknown /private {}", "/inexistente /privado {}", "/model private:{}", "/modelo PRIVADO={}",
    "first\n/private {}", "primeira linha\n/ler /privado {}", "/ask %2Fprivate%20{}",
])
@pytest.mark.parametrize("retry", [False, True])
def test_plain_terminal_stops_before_dispatch_even_when_retrying(
        template, retry, tmp_path, monkeypatch, language, capsys):
    marker = uuid4().hex
    line = template.format(marker)
    state = terminal.Session(data_dir=tmp_path, use_sources=False)
    dispatch = Mock(return_value=True)
    monkeypatch.setattr(state, "_execute", dispatch)
    state.failed_line = line if retry else "Earlier public question?"
    with pytest.raises(prompt_privacy.SensitivePrompt) as caught:
        state.execute("try again" if retry else line)
    assert str(caught.value) == prompt_privacy.BLOCKED
    dispatch.assert_not_called()
    assert not state.failed_line and not state.chat.history and not state.transcript
    assert not any(capsys.readouterr())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("template", [
    "/read /private {}", "/ler /privado:{}", "/ask %2Fprivate%20{}", "first\n/private {}",
    "/invalid /private {}", "/inexistente /privado {}", "/model private:{}", "/modelo PRIVADO={}",
])
@pytest.mark.parametrize("paste", [False, True])
def test_sensitive_input_is_masked_and_a_public_command_survives(template, paste, language):
    marker = uuid4().hex
    line = template.format(marker)
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        editor._session.history.append_string("/help")
        # A terminal delivers LF as Enter outside a bracketed paste.
        head, newline, rest = line.partition("\n")
        keys = _paste(line) if paste else head + (_paste(newline + rest) if newline else "")
        pipe.send_text(keys + "\r")
        with pytest.raises(prompt_privacy.SensitivePrompt) as caught:
            editor.read("repo", ".", "model")
        assert marker not in str(caught.value)
        assert not editor.bring_back(line)
        assert editor._session.history.get_strings() == ["/help"]
        assert not editor._session.default_buffer.text and not editor._session.search_buffer.text
        assert not editor._session.app.clipboard.get_data().text
        pipe.send_text("\x1b[A\r")
        assert editor.read("repo", ".", "model") == "/help"
    assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("opening", ["", "\x12", "\x13"])
@pytest.mark.parametrize("template", ["/read /private {}", "/ler /PRÍVADO:{}", "/invalid /private {}"])
def test_private_confirmation_is_never_accepted_or_displayed(opening, template, language):
    marker = uuid4().hex
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        editor._session.history.append_string("/help")
        pipe.send_text(opening + _paste(template.format(marker)) + "\r\r")
        assert editor.confirm("Continue?") == ""
        pipe.send_text("/status\r")
        assert editor.read("repo", ".", "model") == "/status"
        assert editor._session.history.get_strings() == ["/help", "/status"]
    assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("template", [
    "/read /private {}", "/ler /privado:{}", "/ask %2Fprivate%20{}", "/model private:{}",
    "/invalid /private {}", "notes\n/private {}",
])
def test_one_shot_prompt_uses_the_same_guard(template, language, tmp_path, monkeypatch, capsys):
    marker = uuid4().hex
    send = Mock(return_value=("Simulated", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--authorized", "--prompt", template.format(marker)]) == 1
    send.assert_not_called()
    out, err = capsys.readouterr()
    assert not out and marker not in err
    assert err.strip() == {
        "en": "ANACONDA: Possible sensitive data in a message. Edit the question.",
        "pt": "ANACONDA: Possíveis dados sensíveis em uma mensagem. Edite a pergunta.",
    }[language]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("line, keep", [
    ("/read private/store.py", True), ("/ler privado/caso.py", True), ("/repo /private", True),
    ("/read /private/source.py", True), ("/help /private", True), ("/ajuda /privado", True),
    ("/ask private static int tamanho() { return 4; }", False), ("/perguntar Como usar /private aqui?", False),
    ("Is /private the right command?", False), ("Veja /privado no manual", False),
    ("class Example {\nprivate:\n    int id;\n};", False),
    ("class Source {\n    private static final int SIZE = 3;\n}", False),
])
def test_paths_command_help_and_private_declarations_are_public(line, keep, language):
    assert not prompt_privacy.sensitive_entry(line)
    history = CommandHistory()
    history.append_string(line)
    assert history.get_strings() == ([line] if keep else [])
    assert history.bring_back(line) is not keep
    with create_pipe_input() as pipe:
        editor = _editor(pipe, StringIO())
        pipe.send_text(_paste(line) + "\r")
        assert editor.read("repo", ".", "model") == line


@pytest.mark.parametrize("opening", ["\x12", "\x13"])
@pytest.mark.parametrize("template", ["/read /private {}", "/ler /PRÍVADO:{}", "/invalid /private {}"])
def test_incremental_search_cannot_keep_a_private_command(opening, template, language):
    marker = uuid4().hex
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        editor._session.history.append_string("/help")
        pipe.send_text(opening + _paste(template.format(marker)) + "\r\r")
        with pytest.raises(prompt_privacy.SensitivePrompt):
            editor.read("repo", ".", "model")
        assert editor._session.history.get_strings() == ["/help"]
        assert not editor._session.search_buffer.history.get_strings()
        assert not editor._session.search_buffer.text and not editor._session.default_buffer.text
        assert not editor._session.app.clipboard.get_data().text
        pipe.send_text("\x1b[A\r")
        assert editor.read("repo", ".", "model") == "/help"
    assert marker[:8] not in screen.getvalue()


def _assert_forgotten(session, marker):
    assert marker not in repr(session.history.get_strings())
    assert marker not in session.app.clipboard.get_data().text
    for buffer in (session.default_buffer, session.search_buffer):
        assert not buffer.text
        assert marker not in repr(buffer.history.get_strings())
        buffer.undo()
        assert not buffer.text
        buffer.redo()
        assert not buffer.text
        # prompt_toolkit's document cache and its separate eviction queue both use the text as a key.
        cache = getattr(buffer, "_document_cache", {})
        assert marker not in repr(cache) and marker not in repr(getattr(cache, "_keys", ()))


@pytest.mark.parametrize("opening", ["", "\x12", "\x13"])
@pytest.mark.parametrize("confirm", [False, True])
def test_retired_editor_has_no_secret_in_undo_or_document_cache(
        opening, confirm, language, monkeypatch):
    marker = uuid4().hex
    screen = StringIO()
    sessions = []
    create = console_ui.ProtectedSession

    def remember(*args, **kwargs):
        session = create(*args, **kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr(console_ui, "ProtectedSession", remember)
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        editor._session.history.append_string("/help")
        pipe.send_text(opening + _paste("password=" + marker) + "\r\r")
        if confirm:
            assert editor.confirm("OK?") == ""
            retired = sessions[-1]
        else:
            with pytest.raises(prompt_privacy.SensitivePrompt):
                editor.read("repo", ".", "model")
            retired = sessions[0]
        assert retired is not editor._session
        _assert_forgotten(retired, marker)
        pipe.send_text("\x1b[A\r")
        assert editor.read("repo", ".", "model") == "/help"
    assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt, RuntimeError])
@pytest.mark.parametrize("field", ["observed", "unrendered", "search"])
def test_interrupt_before_enter_forgets_queued_suffix_across_restart(
        interrupt, field, language, monkeypatch):
    from prompt_toolkit.document import Document
    from prompt_toolkit.input.typeahead import store_typeahead
    from prompt_toolkit.key_binding import KeyPress
    from prompt_toolkit.keys import Keys

    marker = uuid4().hex
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        old = editor._session
        old.history.append_string("/help")
        assert editor.bring_back("Previous public question?")

        def interrupted(*, pre_run):
            buffer = old.search_buffer if field == "search" else old.default_buffer
            buffer.reset(document=Document("senha=" + marker))
            if field == "observed":
                buffer.on_text_changed.fire()
            # The application stores excess input per terminal, independently of the old session.
            store_typeahead(pipe, [KeyPress(Keys.BracketedPaste, "/read " + marker), KeyPress(Keys.ControlM)])
            raise interrupt

        monkeypatch.setattr(old, "prompt", interrupted)
        with pytest.raises(interrupt) as caught:
            editor.read("repo", ".", "model")
        assert marker not in str(caught.value)
        assert old.history.get_strings() == ["/help"]
        editor.clear_history()
        pipe.send_text("/status\r")
        assert editor.read("repo", ".", "model") == "/status"
        assert editor._session.history.get_strings() == ["/status"]
        _assert_forgotten(old, marker)
    assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("confirm", [False, True])
def test_text_returned_without_a_change_notification_is_still_checked(confirm, language, monkeypatch):
    marker = uuid4().hex
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        with monkeypatch.context() as patch:
            patch.setattr(console_ui.ProtectedSession, "prompt", lambda *args, **kwargs: "token=" + marker)
            if confirm:
                assert editor.confirm("OK?") == ""
            else:
                with pytest.raises(prompt_privacy.SensitivePrompt):
                    editor.read("repo", ".", "model")
        pipe.send_text("/help\r")
        assert editor.read("repo", ".", "model") == "/help"
        assert editor._session.history.get_strings() == ["/help"]
    assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("opening", ["", "senha=hidden-value\x15", "password=hidden-value\x03"])
def test_a_new_public_command_keeps_ordinary_typeahead_after_a_correction(opening, language):
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        pipe.send_text(opening + "/help\r/read public.py\r")
        assert editor.read("repo", ".", "model") == "/help"
        pipe.send_text("/status\r")
        assert editor.read("repo", ".", "model") == "/read public.py"
        assert editor._session.history.get_strings() == ["/help", "/read public.py"]
    assert "hidden-value" not in screen.getvalue()


@pytest.mark.parametrize("template", [
    "texto\nprivado: {}", "line\nprivate:{}", "texto\nprivado={}", "text\nprivate={}",
    "/read '/private {}'", '/ler "/privado {}"', "/read %22%2Fprivate%20{}%22",
    '/bad "/private {}"', "/ask /read /private {}", "/ask /read private:{}",
    "/bad /broken /privado {}", "/read --private={}", "/ler privado : {}", "/read private = {}",
])
def test_quoted_chained_or_multiline_private_arguments_do_not_survive_a_paste(template):
    marker = uuid4().hex
    line = template.format(marker)
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        pipe.send_text(_paste(line) + "\r")
        with pytest.raises(prompt_privacy.SensitivePrompt):
            editor.read("repo", ".", "model")
        assert not editor.bring_back(line)
        assert editor._session.history.get_strings() == []
    assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("line", [
    'class Example {\nprivate: int count;\n};', '/read "/private/build output/mod.py"',
    '/ler "privado/pasta pública/arquivo.py"', '/repo "/private"', '/ask How does /private work?',
    'class Foo {\nprivate val source: String = "demo"\n}',
])
def test_public_quoted_paths_and_visibility_labels_remain_usable(line):
    assert not prompt_privacy.sensitive_entry(line)
    with create_pipe_input() as pipe:
        editor = _editor(pipe, StringIO())
        pipe.send_text(_paste(line) + "\r")
        assert editor.read("repo", ".", "model") == line


@pytest.mark.parametrize("kind", [tuple, dict, bytes, type(None)])
@pytest.mark.parametrize("confirm", [False, True])
def test_unexpected_editor_reply_fails_closed_before_render_or_retry(monkeypatch, kind, confirm):
    marker = uuid4().hex
    value = {tuple: (marker,), dict: {"field": marker}, bytes: marker.encode(), type(None): None}[kind]
    screen = StringIO()
    with create_pipe_input() as pipe:
        editor = _editor(pipe, screen)
        with monkeypatch.context() as patch:
            patch.setattr(console_ui.ProtectedSession, "prompt", lambda *args, **kwargs: value)
            if confirm:
                assert editor.confirm("OK?") == ""
            else:
                with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
                    editor.read("repo", ".", "model")
                assert marker not in str(failure.value)
        pipe.send_text("/help\r")
        assert editor.read("repo", ".", "model") == "/help"
        assert editor._session.history.get_strings() == ["/help"]
    assert marker not in screen.getvalue()
