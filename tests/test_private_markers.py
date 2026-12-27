"""Only well-formed markers in a hidden question may omit text."""
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import console_ui, private_prompt, prompt_privacy, providers, review, terminal
from anaconda_harness.console_history import CommandHistory


def marked(tag, value):
    return f"[{tag}]{value}[/{tag}]"


@pytest.mark.parametrize("tag", ["privado", "private"])
@pytest.mark.parametrize("form", [
    "utf-16le", "utf-16be", "html", "html-alias", "json",
    "\u034f", "\u061c", "\u180e", "\u206a", "\ufe0f", "\U000e0100", "\U000e0067",
])
def test_near_markers_never_enter_public_or_hidden_turns(tag, form):
    marker = uuid4().hex
    span = marked(tag, marker)
    if form.startswith("utf-16"):
        span = span.encode(form).decode("utf-8")
    elif form.startswith("html"):
        left, right = ("&lbrack;", "&rbrack;") if form == "html" else ("&lsqb;", "&rsqb;")
        span = span.replace("[", left).replace("]", right).replace("/", "&sol;")
    elif form == "json":
        span = json.dumps(span.encode("utf-16le").decode("utf-8"))
    else:
        span = span.replace("i", "i" + form)
    text = "Compare " + span
    for check in (prompt_privacy.without_private, review.input_bytes, prompt_privacy.check):
        with pytest.raises(prompt_privacy.SensitivePrompt) as error:
            check(text)
        assert str(error.value) == prompt_privacy.BLOCKED
    assert prompt_privacy.sensitive_literal(text)
    assert prompt_privacy.reply(text).get("answer_withheld") is True
    history = CommandHistory()
    history.append_string("/read " + text)
    assert not history.bring_back(text) and not history.get_strings()


@pytest.mark.parametrize("tag", ["private", "privado"])
def test_malformed_marker_stops_before_consent_or_storage(tag, tmp_path, monkeypatch, capsys):
    marker = uuid4().hex
    text = "Compare " + marked(tag, marker).replace("i", "i\ufe0f")
    confirm, send = Mock(return_value=True), Mock(return_value=("OK", None))
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(private_prompt, "read_hidden", lambda: text)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(providers.codex, "complete", send)
    session = terminal.Session(data_dir=tmp_path)
    for line in ("/private", "/ask " + text):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            session.execute(line)
        confirm.assert_not_called()
        send.assert_not_called()
        assert not session.failed_line and not session.chat.history and not session.transcript
        assert not list(tmp_path.iterdir())
        captured = capsys.readouterr()
        assert marker not in captured.out + captured.err


@pytest.mark.parametrize("form", ["utf-8", "utf-16", "utf-16le", "utf-16be"])
def test_encoded_bytes_require_decoding_before_parsing(form):
    text = "Revisão 🔎 " + marked("private", uuid4().hex)
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        prompt_privacy.without_private(text.encode(form))
    assert str(error.value) == prompt_privacy.BLOCKED
    assert prompt_privacy.without_private(text.encode(form).decode(form)) == "Revisão 🔎 <redacted>"


@pytest.mark.parametrize("empty", ["\ufeff", "\u200b", "\u034f", "\u00ad", "\ufe0f", "\U000e0100"])
def test_invisible_padding_does_not_create_a_question(empty):
    text = empty + marked("private", uuid4().hex) + " " + marked("privado", uuid4().hex)
    with pytest.raises(ValueError, match=r"^Digite uma pergunta\.$"):
        prompt_privacy.without_private(text)


@pytest.mark.parametrize("public", [
    "Como comparar a\u0301rvore com ação e o emoji 👩‍💻?",
    "How do I print ✈️ and 𠀃 without changing their code points?",
    "Compare [private_key] with [privateKeys] in private/store.py",
    "Veja [privados] e [privado_atual] em src/privado.py",
    "Example: &lbrack;1, 2&rsqb; &amp; [public]",
])
def test_public_text_and_adjacent_redactions_survive_byte_for_byte(public):
    prompt_privacy.check(public)
    assert not prompt_privacy.sensitive_entry(public)
    assert prompt_privacy.reply(public) == {"answer": public}
    assert review.input_bytes(public) == public.encode("utf-8")
    assert prompt_privacy.without_private(public) == public
    first = marked("PrIvAtE", "\udc00" + uuid4().hex)
    second = marked("PRIVADO", uuid4().hex + "\ud800")
    question = public + " " + first + second + " \ud83d\udd0e"
    expected = public + " <redacted><redacted> 🔎"
    assert review.input_bytes(prompt_privacy.without_private(question)) == expected.encode("utf-8")
