"""Hidden input is local, ephemeral and independent of normal chat state."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import getpass
import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import uuid4
import warnings

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import cli, console_ui, private_prompt, prompt_privacy, providers, terminal
from anaconda_harness.commands import parse_command
from anaconda_harness.conversation import Conversation
from anaconda_harness.display import Cancelled


@pytest.fixture
def fake_terminal(monkeypatch):
    hidden = Mock(return_value="Como faço?")
    send = Mock(return_value=("Texto de saída.", None))
    confirm = Mock(return_value=True)
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(private_prompt, "_hidden_line", nullcontext)
    monkeypatch.setattr(getpass, "getpass", hidden)
    return hidden, send, confirm


@pytest.mark.parametrize("alias", ["/private", "/privado", "private", "privado"])
def test_hidden_prompt_is_isolated_from_context_copy_and_receipt(tmp_path, fake_terminal, capsys, alias):
    hidden, send, confirm = fake_terminal
    first, second, unmarked = (uuid4().hex for _ in range(3))
    hidden.return_value = f"Como mudar senha=[privado]{first}[/privado]? E [private]{second}[/private]? Ref {unmarked}"
    public = Conversation(history=[("before", "original")], approved=True)
    public._meant["before"] = "earlier"
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path, use_sources=True, chat=public, last_answer="original")
    state.transcript.append(("before", "original", "codex"))
    before = deepcopy(public)
    assert parse_command(alias) == ("/privado", "")
    state.execute(alias)
    confirm.assert_called_once_with()
    hidden.assert_called_once()
    send.assert_called_once()
    wire = send.call_args.args[0]
    assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": "Como mudar senha=<redacted>? E <redacted>? Ref " + unmarked}
    assert first not in wire and second not in wire and "original" not in wire
    assert state.chat is public and state.chat == before
    assert state.last_answer == "original" and state.transcript == [("before", "original", "codex")]
    assert not state.failed_line and state.use_sources
    captured = capsys.readouterr()
    assert "Texto de saída." in captured.out
    assert all(token not in captured.out + captured.err for token in (first, second, unmarked))
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files and any(b"conversation" in p.read_bytes() for p in files)
    for path in files:
        data = path.read_bytes()
        for token in (first, second, unmarked, "Texto de saída."):
            assert token not in path.name and token.encode() not in data and token.encode("utf-16le") not in data


@pytest.mark.parametrize("question", [
    "a [privado]{} sem fechar", "a [/private]{}", "[private]{}[/privado]", "[privado][privado]{}[/privado][/privado]",
    "[Private {}[/private]", "[] [ privado]{}[/privado]", "[privado]{}[/privado]", "senha={}",
    "[private]ok[/private] DB_PASSWORD={}", "cpf: {}", "Bearer {}", "cliente {}@example.invalid",
])
def test_a_bad_marker_or_unmarked_secret_stops_before_consent(tmp_path, fake_terminal, capsys, question):
    hidden, send, confirm = fake_terminal
    marker = uuid4().hex
    hidden.return_value = question.format(marker)
    state = terminal.Session(data_dir=tmp_path, repo=tmp_path)
    only_hidden = question == "[privado]{}[/privado]"
    expected = ValueError if only_hidden else prompt_privacy.SensitivePrompt
    with pytest.raises(expected) as error:
        state.execute("/private")
    hidden.assert_called_once()
    if only_hidden:
        assert str(error.value) == "Digite uma pergunta."
        assert state.failed_line == "/private"
    else:
        assert str(error.value) == prompt_privacy.BLOCKED
        assert not state.failed_line
    assert not state.chat.history and not state.last_answer and not state.transcript
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err + str(error.value)
    confirm.assert_not_called()
    send.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_declining_sends_and_writes_nothing_even_with_an_approved_chat(tmp_path, fake_terminal):
    hidden, send, confirm = fake_terminal
    confirm.return_value = False
    state = terminal.Session(data_dir=tmp_path, chat=Conversation(approved=True))
    with pytest.raises(Cancelled):
        state.execute("/privado")
    assert state.chat.approved and not list(tmp_path.iterdir())
    send.assert_not_called()
    hidden.assert_called_once()
    confirm.assert_called_once()


@pytest.mark.parametrize("label", [
    "/prívado ", "/prívate ", "/pri\u0301vado ", "Prívado ", "prívaTe ",
    "ｐｒｉｖａｄｏ ", "priv\u200bado ", "／ＰＲＩＶＡＴＥ ", "privado= ", "/private= ",
    "privado: ", "/private: ", "privado\t", "private%20",
])
def test_private_arguments_never_reach_normal_chat_retry_or_arrow_history(label, tmp_path, fake_terminal, capsys):
    from anaconda_harness.console_history import CommandHistory

    hidden, send, confirm = fake_terminal
    marker = uuid4().hex
    line = label + marker
    state = terminal.Session(data_dir=tmp_path)
    state.ask = Mock()
    with pytest.raises(prompt_privacy.SensitivePrompt):
        state.execute(line)
    history = CommandHistory()
    history.append_string(line)
    assert not history.bring_back(line) and not history.get_strings() and not state.failed_line
    state.ask.assert_not_called()
    send.assert_not_called()
    confirm.assert_not_called()
    hidden.assert_not_called()
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("tag", ["prívado", "priva\u0301te", "ｐｒｉｖａｄｏ", "pri\u200bvate"])
def test_nonstandard_private_tags_cannot_be_sent_literally(tag):
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.without_private(f"Confira [{tag}]{uuid4().hex}[/{tag}].")


@pytest.mark.parametrize("label", [
    "/read \ud835\udde6enha=", "/read " + r"\ud835\udde6enha=", "/read \ud835\udde6enha%3D",
    "/read \ud835\udde3assword=", "/read \ud835\udde7oken=", "/read \ud835\udde6enha: ",
])
def test_split_windows_characters_cannot_hide_a_credential_from_the_editor(label):
    from anaconda_harness.console_history import CommandHistory

    marker = uuid4().hex
    line = label + marker
    history = CommandHistory()
    history.append_string(line)
    assert not history.get_strings()
    assert not history.bring_back(line)
    assert prompt_privacy.sensitive_entry(line)
    assert prompt_privacy.reply(line).get("answer_withheld")


def test_windows_read_boundary_does_not_expose_the_end_of_a_long_paste():
    from prompt_toolkit.key_binding import KeyPress
    from anaconda_harness.windows_input import PasteReader

    marker = uuid4().hex
    chunks = iter(["Z " * 511 + " \ud835", "\udde6enha=" + marker])
    available = iter([True, False])

    def keys():
        return [KeyPress(c, c) for c in next(chunks)]

    reader = PasteReader(keys, lambda _: next(available))
    text = "".join(key.data for key in reader.keys())
    assert prompt_privacy.sensitive_entry(text)


@pytest.mark.parametrize("path", [
    r"src\notas\total@abril.py", r"src\relatorios\renda@ano.go", r"tests\new@site.ts",
    r"src\\notas\\total@abril.py", r"src\x64@build.cpp", r"tests\u1234@mock.rs",
])
def test_escaped_controls_cannot_turn_a_windows_path_into_an_email(path):
    line = f'Compare "{path}"'
    assert not prompt_privacy.sensitive_entry(line)
    assert not prompt_privacy.sensitive_literal(line)
    assert prompt_privacy.without_private(line) == line
    assert prompt_privacy.sensitive(line + r"\nCPF: " + uuid4().hex)
    assert prompt_privacy.sensitive(line + r"\tAuthorization\tBasic " + uuid4().hex)
    assert prompt_privacy.sensitive_literal(line + r'\nCPF: "' + uuid4().hex + '"')
    assert prompt_privacy.sensitive(line + " " + uuid4().hex + "%40example.test")


def test_private_keywords_and_file_paths_survive_outside_a_private_command():
    source = "private static int tamanho() { return 4; }"
    assert not prompt_privacy.sensitive(source)
    assert prompt_privacy.reply(source) == {"answer": source}
    assert not prompt_privacy.sensitive_entry("private/store.py contains cache code")
    assert not prompt_privacy.sensitive_entry("/read privado/caso.py")
    assert not prompt_privacy.sensitive_entry("Como trocar o acesso privado?")
    assert not prompt_privacy.sensitive_entry("/privado   ")


def test_never_accept_a_question_after_the_command(tmp_path, fake_terminal, capsys):
    hidden, send, confirm = fake_terminal
    marker = uuid4().hex
    state = terminal.Session(data_dir=tmp_path)
    for alias in ("/private", "/privado", "private", "privado"):
        with pytest.raises(prompt_privacy.SensitivePrompt) as error:
            state.execute(alias + " " + marker)
        assert not state.failed_line and marker not in str(error.value)
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err
    send.assert_not_called()
    confirm.assert_not_called()
    hidden.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("word", ["private", "privado"])
def test_cli_authorization_is_not_a_privacy_override(tmp_path, fake_terminal, capsys, word):
    hidden, send, confirm = fake_terminal
    marker = uuid4().hex
    hidden.return_value = "password=" + marker
    args = [word, "--ledger-dir", str(tmp_path), "--authorized"]
    assert cli.main(args) == 1
    denied = capsys.readouterr()
    assert denied.err.strip() == "ANACONDA: Possible sensitive data in a message. Edit the question."
    assert marker not in denied.out + denied.err
    hidden.assert_called_once()
    assert not list(tmp_path.iterdir())
    send.assert_not_called()
    hidden.return_value = "Como configuro [private]" + marker + "[/private]?"
    assert cli.main(args) == 0
    confirm.assert_not_called()
    send.assert_called_once()
    assert marker not in send.call_args.args[0]
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err


def test_no_exposed_readline_fallback(tmp_path, fake_terminal, monkeypatch):
    hidden, send, confirm = fake_terminal
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    with pytest.raises(ValueError, match="echo"):
        private_prompt.read_hidden()
    hidden.assert_not_called()

    def insecure(_):
        warnings.warn("unavailable", getpass.GetPassWarning, stacklevel=1)
        pytest.fail("an echoed read must never be attempted")

    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    hidden.side_effect = insecure
    with pytest.raises(ValueError, match="echo"):
        terminal.Session(data_dir=tmp_path).execute("/private")
    assert not list(tmp_path.iterdir())
    send.assert_not_called()
    confirm.assert_not_called()


@pytest.mark.parametrize("authorized", [False, True])
@pytest.mark.parametrize("clear_error", [False, True])
def test_windows_hidden_prompt_never_consumes_input_queued_during_setup(tmp_path, monkeypatch, capsys,
                                                                     authorized, clear_error):
    stale, tail = (uuid4().hex for _ in range(2))
    pending, discarded = [], []
    windows = SimpleNamespace(name="nt", open=Mock(return_value=37), close=Mock(), O_RDWR=2, O_BINARY=32768)

    def prepare(provider):
        # A second chunk of a paste arrives *after* the editor discarded its typeahead.
        pending.append(stale)
        return True

    def clear(fd):
        assert fd == 37
        if clear_error:
            raise OSError(stale)
        discarded.extend(pending)
        pending.clear()

    def read(prompt):
        result = pending.pop(0) if pending else "A fresh question"
        pending.append(tail)
        return result

    confirm, send, hidden = Mock(return_value=True), Mock(return_value=("An answer", None)), Mock(side_effect=read)
    monkeypatch.setattr(private_prompt, "os", windows)
    monkeypatch.setattr(private_prompt, "_finish_windows_paste", clear)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", pending.clear)
    monkeypatch.setattr(terminal, "client_present", prepare)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(getpass, "getpass", hidden)
    state = terminal.Session(data_dir=tmp_path)
    if clear_error:
        with pytest.raises(ValueError, match="echo") as error:
            private_prompt.ask(state, authorized=authorized)
        assert stale not in str(error.value)
        hidden.assert_not_called()
        confirm.assert_not_called()
        send.assert_not_called()
        assert not list(tmp_path.iterdir())
    else:
        private_prompt.ask(state, authorized=authorized)
        hidden.assert_called_once()
        assert confirm.call_count == int(not authorized)
        send.assert_called_once()
        wire = send.call_args.args[0]
        assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": "A fresh question"}
        assert stale not in wire and tail not in wire
        assert discarded == [stale, tail]
    windows.close.assert_called_once_with(37)
    captured = capsys.readouterr()
    for marker in (stale, tail):
        assert marker not in captured.out + captured.err
        assert all(marker.encode() not in item.read_bytes() for item in tmp_path.rglob("*") if item.is_file())
    assert not pending and not state.chat.history and not state.transcript and not state.last_answer


@pytest.mark.parametrize("failure", [None, "interrupt", "cleanup"])
def test_windows_hidden_input_closes_the_console_without_posix_modules(monkeypatch, failure):
    opened, closed = Mock(return_value=37), Mock()
    windows = SimpleNamespace(name="nt", open=opened, close=closed, O_RDWR=2, O_BINARY=32768)
    monkeypatch.setattr(private_prompt, "os", windows)
    monkeypatch.setitem(sys.modules, "termios", None)
    monkeypatch.setitem(sys.modules, "tty", None)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    cleanup = Mock(side_effect=[None, OSError] if failure == "cleanup" else None)
    monkeypatch.setattr(private_prompt, "_finish_windows_paste", cleanup)
    read = Mock(return_value="question", side_effect=KeyboardInterrupt if failure == "interrupt" else None)
    monkeypatch.setattr(getpass, "getpass", read)
    if failure:
        with pytest.raises(KeyboardInterrupt if failure == "interrupt" else ValueError):
            private_prompt.read_hidden()
    else:
        assert private_prompt.read_hidden() == "question"
    opened.assert_called_once_with("CONIN$", windows.O_RDWR | windows.O_BINARY)
    assert cleanup.call_args_list == [call(37), call(37)]
    read.assert_called_once()
    closed.assert_called_once_with(37)


def test_continuous_input_cannot_keep_the_console_muted(monkeypatch):
    flush, wait = Mock(), Mock(return_value=True)
    monkeypatch.setattr(private_prompt, "time", Mock(monotonic=Mock(side_effect=[0, 0.5, 1])))
    with pytest.raises(OSError):
        private_prompt._finish_paste(flush, wait)
    assert flush.call_count == wait.call_count == 2


def test_cannot_send_if_the_console_could_not_be_cleared(tmp_path, fake_terminal, monkeypatch, capsys):
    hidden, send, confirm = fake_terminal
    marker = uuid4().hex
    hidden.return_value = f"Check [private]{marker}[/private]"

    @contextmanager
    def failed_cleanup():
        yield
        raise OSError(marker)

    monkeypatch.setattr(private_prompt, "_hidden_line", failed_cleanup)
    with pytest.raises(ValueError, match="echo") as error:
        terminal.Session(data_dir=tmp_path).execute("/private")
    hidden.assert_called_once()
    send.assert_not_called()
    confirm.assert_not_called()
    captured = capsys.readouterr()
    assert marker not in str(error.value) + captured.out + captured.err
    assert not list(tmp_path.iterdir())


def test_plain_input_does_not_add_to_python_history(monkeypatch, capsys):
    stream = io.StringIO("uma linha\r\n")
    stream.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stream)
    monkeypatch.setitem(sys.modules, "readline", Mock())
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("automatic history")))
    assert prompt_privacy.read_line("> ") == "uma linha"
    with pytest.raises(EOFError):
        prompt_privacy.read_line("> ")
    assert capsys.readouterr().out == "> > "


def test_an_interrupt_drops_the_private_turn(tmp_path, fake_terminal):
    hidden, send, confirm = fake_terminal
    hidden.side_effect = KeyboardInterrupt()
    state = terminal.Session(data_dir=tmp_path)
    state.execute("/private")
    assert state.chat == Conversation()
    send.assert_not_called()
    confirm.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("outcome", ["cancel", "blocked", "missing", "valid"])
def test_private_prompt_discards_pending_commands_before_and_after_hidden_input(
        tmp_path, fake_terminal, monkeypatch, outcome):
    from prompt_toolkit.input.typeahead import get_typeahead, store_typeahead
    from prompt_toolkit.key_binding import KeyPress

    hidden, send, confirm = fake_terminal
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path)
    monkeypatch.setattr(terminal, "client_present", lambda _: outcome != "missing")
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source,
                                   output=Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=90)))
        during = []

        def read(*args):
            during.extend(get_typeahead(source))
            store_typeahead(source, [KeyPress("b")])
            if outcome == "cancel":
                raise KeyboardInterrupt()
            return "senha=123" if outcome == "blocked" else "Question"

        hidden.side_effect = read
        store_typeahead(source, [KeyPress("a")])
        with console_ui.active(ui):
            if outcome == "valid":
                private_prompt.ask(state, authorized=False)
                send.assert_called_once()
                confirm.assert_called_once()
            else:
                expected = {"cancel": KeyboardInterrupt, "blocked": prompt_privacy.SensitivePrompt, "missing": ValueError}
                with pytest.raises(expected[outcome]) as error:
                    private_prompt.ask(state, authorized=False)
                if outcome == "missing":
                    hidden.assert_not_called()
                    assert str(error.value) == private_prompt.client_missing(state.provider)
                else:
                    hidden.assert_called_once()
                send.assert_not_called()
                confirm.assert_not_called()
        assert not get_typeahead(source)
        assert not during


def test_private_windows_keys_form_whole_characters_only_outside_the_markers(tmp_path, fake_terminal, capsys):
    hidden, send, confirm = fake_terminal
    marker = uuid4().hex
    hidden.return_value = f"Como usar \ud83d\udd12 para \ud840\udc03 em [privado]\ud83d{marker}[/privado]?"
    state = terminal.Session(data_dir=tmp_path)
    state.execute("/privado")
    confirm.assert_called_once()
    wire = send.call_args.args[0]
    assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": "Como usar 🔒 para 𠀃 em <redacted>?"}
    captured = capsys.readouterr()
    assert marker not in wire + captured.out + captured.err
    assert not state.last_answer and not state.transcript and not state.chat.history


@pytest.mark.parametrize("text, expected", [
    ("Como usar \ud83d {}?", ValueError), ("Como usar \udc03 {}?", ValueError),
    ("\ud835\udde6enha={}", prompt_privacy.SensitivePrompt),
])
def test_incomplete_character_or_reassembled_credential_stops_before_consent(tmp_path, fake_terminal, capsys, text, expected):
    hidden, send, confirm = fake_terminal
    marker = uuid4().hex
    hidden.return_value = text.format(marker)
    state = terminal.Session(data_dir=tmp_path)
    credential = expected is prompt_privacy.SensitivePrompt
    with pytest.raises(expected) as error:
        state.execute("/private")
    assert str(error.value) == (prompt_privacy.BLOCKED if credential else "O prompt contém texto UTF-8 inválido.")
    assert state.failed_line == ("" if credential else "/private")
    hidden.assert_called_once()
    confirm.assert_not_called()
    send.assert_not_called()
    captured = capsys.readouterr()
    assert marker not in str(error.value) + captured.out + captured.err
    assert not state.chat.history and not state.last_answer and not state.transcript
    assert not list(tmp_path.iterdir())


def test_redaction_is_before_encoding_or_a_prompt_budget():
    s = "múltiplo" * 50_000
    assert prompt_privacy.without_private("x[private]" + s + "[/private] e [PRIVADO]ok[/PRIVADO]") == "x<redacted> e <redacted>"


@pytest.mark.parametrize("cut", ["\x15", "\x17", "\x01\x0b"])  # Ctrl+U, Ctrl+W, Home then Ctrl+K
@pytest.mark.parametrize("restore", ["\x19", "\x1f"])  # Ctrl+Y or Undo
@pytest.mark.parametrize("same_prompt", [True, False])
def test_a_cut_before_the_first_render_cannot_recall_a_secret(cut, restore, same_prompt):
    marker = uuid4().hex
    screen = io.StringIO()
    output = Vt100_Output(screen, lambda: Size(rows=23, columns=90))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pasted = "\x1b[200~senha=" + marker + "\x1b[201~"
        pipe.send_text(pasted + cut + ("" if same_prompt else "first\r") + restore + "next\r")
        if not same_prompt:
            assert ui.read("repo", ".", "model") == "first"
        assert ui.read("repo", ".", "model") == "next"
        assert not ui._session.app.clipboard.get_data().text
        assert marker not in screen.getvalue()


def test_cut_and_yank_still_work_for_an_ordinary_question():
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=90)))
        pipe.send_text("hello\x15world \x19\r")
        assert ui.read("repo", ".", "model") == "world hello"


@pytest.mark.parametrize("ending", ["\r", "\t\r", "\x03safe\r"])
def test_deleting_just_the_label_does_not_unmask_or_store_the_value(ending):
    marker = uuid4().hex
    screen = io.StringIO()
    output = Vt100_Output(screen, lambda: Size(rows=23, columns=90))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        # After deleting the label this would be a command eligible for arrow history.
        pipe.send_text("\x1b[200~/read senha=" + marker + "\x1b[201~" + "\x01" + "\x06" * 6 + "\x04" * 6 + ending)
        if ending.startswith("\x03"):
            assert ui.read("repo", ".", "model") == "safe"
        else:
            load = Mock(return_value=())
            with pytest.raises(prompt_privacy.SensitivePrompt):
                ui.read("repo", ".", "model", load_paths=load)
            load.assert_not_called()
        assert ui._session.history.get_strings() == []
        assert marker not in screen.getvalue()


@pytest.mark.parametrize("line", [
    "senha={}", "/read token={}", "/ask X\nBearer {}", "/privado {}",
    "/vault {}", "/cofre {}", "vault {}", "cofre {}", "/perguntar /cofre {}",
    "docker login -p {}", "echo {} | docker login --password-stdin",
    '["setx", "API_KEY", "{}"]', r"net use Z: \\host\share /user:demo {}",
])
def test_pasted_credentials_are_masked_and_removed_from_the_editor(line):
    screen = io.StringIO()
    output = Vt100_Output(screen, lambda: Size(rows=23, columns=90))
    marker = uuid4().hex
    text = line.format(marker)
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui._session.history.append_string("/help")
        pipe.send_text("\x1b[200~" + text + "\x1b[201~\r")
        with pytest.raises(prompt_privacy.SensitivePrompt) as caught:
            ui.read("repo", ".", "model")
        assert marker not in str(caught.value)
        assert not ui.bring_back(text)
        assert ui._session.history.get_strings() == ["/help"]
        assert not ui._session.default_buffer.text
        pipe.send_text("\x1b[A\r")
        assert ui.read("repo", ".", "model") == "/help"
    assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("line", [
    "onde a senha é validada?", "/ask como a chave é apagada?", "Como validar se o CPF é válido?",
    "explain how the password is stored", "onde o token é armazenado no projeto?",
    "How can I use Bearer tokens?", "What happens when my password expires?", "a senha é obrigatória?",
    "Como definir API_KEY=<redacted>?", "api_key = <redacted>", "Authorization: Bearer <redacted>",
    "How does my password manager work?", "the token is not valid", "How do I save my API key safely?",
    "Como redefinir minha senha com segurança?", "Mostre **como** a senha é armazenada.",
    "Onde a **senha** é validada?", "Como usar <password> no XML?", "O que é <senha>?",
    "Como validar CNPJ no código?", "Verifique o CPF no cadastro.", "O CPF no banco é obrigatório?",
    "Minha senha temporária é <redacted>", "Como armazenar minha senha temporária com segurança?",
    "Como inserir o código de autenticação no app?", "Quero alterar o código de autenticação no site.",
    "How do I enter the authentication code correctly?", "What if the authentication code is expired?",
    "Is an authentication code required?", "How is the authentication code generated?",
    "minha senha está vencida", "my passphrase was invalid", "minha chave de API é <redacted>",
    "O token de sessão é válido?", "Onde a senha temporária é armazenada?", "Onde o token do GitHub é validado?",
    "A chave de segurança é obrigatória?", "What if the authentication code is invalid?",
    "my password for the database is <redacted>", "Como validar um CNPJ alfanumérico?",
    "Como redefinir minha credencial com segurança?", "Como trocar minha chave de API com segurança?",
    "How do I update my passphrase safely?", "Como armazenar a senha temporária com segurança?",
    "O que é um código de autenticação?", "How does Basic authentication work?", "Basic example",
    "Como o token de autenticação é validado?", "Qual o formato da matrícula?", "O nome completo é obrigatório?",
    "A senha para o banco é obrigatória?", "Access token management", "redis-cli -a <redacted>",
    "docker login -u ana -p <redacted>", "mysql -p<redacted>", "az login -p '<redacted>'",
    "session.id=<redacted>", "setx TOKEN <redacted>", "Set-Secret -Name demo -Secret '<redacted>'",
    "/ask | senha | <redacted> |", "**senha**: <redacted>", "<senha><redacted></senha>",
])
@pytest.mark.parametrize("paste", [False, True])
def test_questions_about_credentials_work_when_typed_or_pasted(line, paste):
    with create_pipe_input() as pipe:
        output = Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=90))
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text(("\x1b[200~" + line + "\x1b[201~" if paste else line) + "\r")
        assert ui.read("repo", ".", "model") == line


@pytest.mark.parametrize("key", ["\x12", "\x13"])  # Ctrl+R and Ctrl+S
@pytest.mark.parametrize("paste", [True, False])
def test_history_search_cannot_retain_or_echo_a_credential(key, paste):
    marker = uuid4().hex
    text = "senha=" + marker
    screen = io.StringIO()
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(screen, lambda: Size(rows=23, columns=100)))
        ui._session.history.append_string("/help")
        pipe.send_text(key + ("\x1b[200~" + text + "\x1b[201~" if paste else text) + "\r\r")
        with pytest.raises(prompt_privacy.SensitivePrompt):
            ui.read("repo", ".", "model")
        assert ui._session.history.get_strings() == ["/help"]
        assert not ui._session.search_buffer.text
        assert not ui._session.search_buffer.history.get_strings()
        assert not ui._session.default_buffer.text
        assert not ui._session.app.clipboard.get_data().text
        pipe.send_text("\x1b[A\r")
        assert ui.read("repo", ".", "model") == "/help"
    assert marker[:8] not in screen.getvalue()


def test_ordinary_command_search_still_finds_the_previous_command():
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=90)))
        ui._session.history.append_string("/help")
        ui._session.history.append_string("/status")
        pipe.send_text("\x12help\r\r")
        assert ui.read("repo", ".", "model") == "/help"


@pytest.mark.parametrize("key", ["", "\x12", "\x13"])
@pytest.mark.parametrize("ending", ["\r\r", "\x15yes\r\r", "\x03yes\r"])
def test_sensitive_confirmation_cancels_and_drops_queued_input(key, ending):
    marker = uuid4().hex
    screen = io.StringIO()
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(screen, lambda: Size(rows=23, columns=100)))
        ui._session.history.append_string("/help")
        pipe.send_text(key + "\x1b[200~senha=" + marker + "\x1b[201~" + ending)
        assert ui.confirm("Send? ") == ""
        pipe.send_text("\x1b[A\r")
        assert ui.read("repo", ".", "model") == "/help"
        pipe.send_text("yes\r")
        with console_ui.active(ui):
            assert console_ui.agreed("Send? ")
    assert marker[:8] not in screen.getvalue()


def test_clear_history_discards_search_terms_and_the_local_clipboard():
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=100)))
        ui._session.history.append_string("/help")
        pipe.send_text("a question\x15\x12help\r\r")
        assert ui.read("repo", ".", "model") == "/help"
        ui.clear_history()
        assert not ui._session.search_buffer.history.get_strings()
        pipe.send_text("\x19\x1b[A\r")
        assert ui.read("repo", ".", "model") == ""
