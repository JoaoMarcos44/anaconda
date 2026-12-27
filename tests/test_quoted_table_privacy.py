"""Quoted spreadsheet records must stay private even when one row spans several lines."""
import csv
import io
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, private_prompt, prompt_privacy, providers, terminal
from anaconda_harness.console_history import CommandHistory
from anaconda_harness.conversation import ChatSettings, Conversation


@pytest.fixture
def send(monkeypatch):
    complete = Mock(return_value=("OK", None))
    monkeypatch.setattr(providers.codex, "complete", complete)
    return complete


def table(*rows, delimiter=",", newline="\n"):
    out = io.StringIO(newline="")
    csv.writer(out, delimiter=delimiter, lineterminator=newline, quoting=csv.QUOTE_ALL).writerows(rows)
    return out.getvalue().rstrip("\r\n")


@pytest.mark.parametrize("delimiter,newline,heading", [
    (",", "\n", "API\nKey"), (";", "\r\n", "Nome\r\ncompleto"),
    ("\t", "\r", "Date of\rbirth"), ("|", "\n", "Phone\nNumber"),
    ("\t", "\r\n", "Chave\r\nPix"), (",", "\n", "Código de\nautenticação"),
])
def test_wrapped_headings_block_later_records_before_sending_or_retaining(
        delimiter, newline, heading, tmp_path, send, capsys):
    marker = uuid4().hex
    sheet = table(("id", heading, "role"), ("a", "<redacted>", "qa"),
                  ('b"c' + delimiter + "d", "<redacted>" + newline + marker, "dev"),
                  delimiter=delimiter, newline=newline)
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path)
    history = CommandHistory()
    for text in (sheet, json.dumps({"log": sheet}), json.dumps({"log": json.dumps({"data": sheet})})):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            state.chat.ask(text, ChatSettings(), data_dir=tmp_path)
        with pytest.raises(prompt_privacy.SensitivePrompt):
            state.execute("/ask " + text)
        with pytest.raises(prompt_privacy.SensitivePrompt):
            prompt_privacy.without_private("Veja [privado]item[/privado] " + text)
        assert not history.bring_back(text) and not history.get_strings()
        assert prompt_privacy.reply(text).get("answer_withheld")
    send.assert_not_called()
    assert not state.failed_line and not state.chat.history and not state.transcript
    output = capsys.readouterr()
    assert marker not in output.out + output.err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("field", [
    'log\n{"password": "%s"}', 'nota\r\n"CPF": "%s"', '{"nome completo":"%s"}',
    'id,full name\nitem,%s', 'log\n%s@example.invalid', 'log\n[private]%s[/private]',
])
def test_sensitive_contents_inside_a_quoted_cell_are_not_sent_or_stored(field, send, tmp_path):
    sheet = table(("id", "notes"), ("job", field % uuid4().hex))
    chat = Conversation()
    for text in (sheet, json.dumps({"log": sheet})):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            chat.ask(text, ChatSettings(), data_dir=tmp_path)
        assert prompt_privacy.reply(text).get("answer_withheld")
    send.assert_not_called()
    assert not chat.history and not list(tmp_path.iterdir())


@pytest.mark.parametrize("prefix", ["/ask ", "/perguntar ", "Compare "])
def test_quoted_delimiter_after_an_introduction_keeps_the_column_aligned(prefix):
    marker = uuid4().hex
    sheet = table(("region, zone", "password", "role"), ("east", "<redacted>", "qa"))
    prompt_privacy.check(prefix + sheet)
    assert prompt_privacy.sensitive_entry(prefix + sheet.replace("<redacted>", marker))
    assert prompt_privacy.sensitive_entry(prefix + table(("region, zone", "password"), ("east", marker)))
    assert prompt_privacy.sensitive_entry(prefix + table(("metric\ncalc(x,y)", "senha"), ("item", marker)))


@pytest.mark.parametrize("delimiter,newline", [(",", "\r\n"), (";", "\n"), ("\t", "\r\n"), ("|", "\r")])
def test_multiple_wrapped_captions_keep_the_original_data_rows_aligned(delimiter, newline):
    header = (f"User{newline}name", f"Date{newline}of{newline}birth", f"Chave{newline}Pix", "role")
    first = ("item", "<redacted>", "<redacted>", "qa")
    last = ("next", "<redacted>", "<redacted>", "dev")
    public = "Compare " + table(header, first, last, delimiter=delimiter, newline=newline)
    checked = prompt_privacy._checked_table(public)
    assert checked is not None and checked.count(newline) == public.count(newline)
    start = 1 + sum(cell.count(newline) for cell in header)
    assert checked.splitlines()[start:] == public.splitlines()[start:]
    assert prompt_privacy.without_private(public) == public
    exposed = "Compare " + table(header, first, ("next", "<redacted>", "simulado", "dev"),
                                 delimiter=delimiter, newline=newline)
    for text in (exposed, json.dumps({"log": exposed})):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            prompt_privacy.check(text)


@pytest.mark.parametrize("delimiter,heading", [
    (",", "API\nKey"), (";", "Nome\r\ncompleto"), ("\t", "Phone\nNumber"), ("|", "Date of\nbirth"),
])
def test_public_tables_round_trip_exactly_through_the_mock_client(delimiter, heading, send, tmp_path):
    public = table(("id", "notes"), ("job", 'log\n{"status":"ok"}'), ("item", 'color "blue"'), delimiter=delimiter)
    masked = table(("id", heading, "role"), ("item", "<redacted>", "qa"), delimiter=delimiter)
    for text in (public, masked, "Compare " + masked, json.dumps({"log": public}), json.dumps({"log": masked})):
        chat = Conversation()
        assert chat.ask(text, ChatSettings(), data_dir=tmp_path)["answer"] == "OK"
        assert json.loads(send.call_args.args[0].splitlines()[-1]) == {"role": "user", "content": text}
        assert chat.history == [(text, "OK")]
        assert prompt_privacy.reply(text) == {"answer": text}
    assert send.call_count == 5


def assert_private_receipts(tmp_path, marker):
    receipts = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert receipts
    for path in receipts:
        assert marker not in str(path)
        raw = path.read_bytes()
        assert all(marker.encode(encoding) not in raw for encoding in ("utf-8", "utf-16le", "utf-16be"))


def test_private_table_in_a_reply_is_neither_displayed_nor_forwarded(send, tmp_path, capsys):
    marker = uuid4().hex
    sheet = table(("item", "notes"), ("build", f'log\n"senha": "{marker}"'))
    send.side_effect = [(sheet, None), ("OK", None)]
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path)
    state.ask("Confira a tabela", authorized=True)
    assert not state.last_answer and not state.chat.history and not state.transcript
    state.ask("Next question", authorized=True)
    assert state.chat.history == [("Next question", "OK")]
    assert send.call_count == 2 and all(marker not in call.args[0] for call in send.call_args_list)
    output = capsys.readouterr()
    assert marker not in output.out + output.err
    assert_private_receipts(tmp_path, marker)


@pytest.mark.parametrize("tag", ["private", "privado"])
def test_marked_quoted_table_content_is_omitted_from_the_private_wire_and_receipt(
        tag, send, monkeypatch, tmp_path, capsys):
    marker = uuid4().hex
    sheet = table(("id", "notes"), ("item", f'log\n[{tag}]note "{marker}"[/{tag}]'))
    text = json.dumps({"table": sheet})
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", lambda: text)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path)
    state.execute("/private")
    send.assert_called_once()
    wire = send.call_args.args[0]
    public = table(("id", "notes"), ("item", "log\n<redacted>"))
    assert json.loads(wire.splitlines()[-1])["content"] == json.dumps({"table": public})
    assert not state.chat.history and not state.transcript and not state.last_answer and not state.failed_line
    output = capsys.readouterr()
    assert marker not in wire + output.out + output.err
    assert_private_receipts(tmp_path, marker)


def test_bracketed_multiline_paste_never_reaches_the_editor_history_or_screen():
    marker, screen = uuid4().hex, io.StringIO()
    sheet = table(("host", "API\nKey"), ("box", marker))
    with create_pipe_input() as pipe:
        output = Vt100_Output(screen, lambda: Size(rows=22, columns=120))
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text("\x1b[200~" + sheet + "\x1b[201~\r")
        with pytest.raises(prompt_privacy.SensitivePrompt):
            ui.read("repo", ".", "model")
        assert not ui._session.history.get_strings()
        assert not ui._session.default_buffer.text and not ui._session.app.clipboard.get_data().text
        assert marker[:8] not in screen.getvalue()


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
@pytest.mark.parametrize("intro", ["Resumo:\nCompare ", "Notas:\r\nDados: ", "Info\n  /ask "])
@pytest.mark.parametrize("field", ["password", "Full Name", "token"])
def test_a_later_introduction_cannot_shift_a_quoted_column(delimiter, intro, field, send, tmp_path):
    marker = uuid4().hex
    text = intro + table((f"região{delimiter} zona", field), ("leste", marker), delimiter=delimiter)
    chat = Conversation()
    for variant in (text, json.dumps({"data": text})):
        assert prompt_privacy.sensitive_entry(variant)
        with pytest.raises(prompt_privacy.SensitivePrompt):
            chat.ask(variant, ChatSettings(), data_dir=tmp_path)
        assert prompt_privacy.reply(variant).get("answer_withheld")
    send.assert_not_called()
    assert not chat.history and not list(tmp_path.iterdir())
    masked = text.replace(marker, "<redacted>")
    assert not prompt_privacy.sensitive_entry(masked)
    prompt_privacy.check(masked)


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_a_quoted_continuation_is_not_a_new_introduction(newline):
    title = "zone" + newline + 'Compare "east, west"'
    raw = table(("section", "comment"), ("item", title), newline=newline)
    assert prompt_privacy._checked_table(raw) == raw
    prompt_privacy.check(raw)
    assert prompt_privacy.sensitive_entry(raw + newline + 'token=unit-private-demo')
