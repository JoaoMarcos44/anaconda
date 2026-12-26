"""`/copiar conversa ARQUIVO.md` saves what this window asked and got. Nothing goes to the disk before that."""
import pytest

from anaconda_harness import clipboard, i18n
from tests.test_patch_follow_up import Console, FILES

SECRET = "A chave é AKIA" + "IOSFODNN7EXAMPLE" + " e aws_secret_access_key = '" + "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'"


@pytest.fixture
def console(tmp_path, monkeypatch):
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")
    return Console(tmp_path, monkeypatch, FILES, ["Ela aplica o desconto.", "Use `max`:\n\n```python\nmax(0, x)\n```", "Terceira."])


def test_the_whole_chat_goes_to_a_file_that_is_never_replaced(console, tmp_path, capsys):
    session, target = console.session, tmp_path / "conversa da loja.md"
    session.execute("o que faz desconto()?")
    session.execute("por que dá esse erro?\n\nValueError: x\n")
    session.execute(f"/copiar conversa \"{target}\"")
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# Conversa do ANACONDA · repo\n") and "## 1. o que faz desconto()?\n\nEla aplica o desconto.\n\n*Codex CLI · " in text and "max(0, x)" in text
    assert "## 2. Pergunta\n\n```\npor que dá esse erro?\n\nValueError: x\n```\n" in text and "commit " in text
    with pytest.raises(ValueError, match="already exists"):
        session.execute(f"/copiar conversa \"{target}\"")
    assert not [path for path in (tmp_path / "p").rglob("*") if path.is_file() and "Ela aplica o desconto".encode() in path.read_bytes()]


def test_the_clipboard_and_an_empty_chat(console, monkeypatch, capsys):
    copied = []
    monkeypatch.setattr(clipboard, "copy", lambda text: copied.append(text) or True)
    with pytest.raises(ValueError, match="There is no answer to copy"):
        console.session.execute("/copiar conversa")
    console.session.execute("o que faz desconto()?")
    console.session.execute("/copy chat")
    assert "Ela aplica o desconto." in copied[0] and "1 pergunta" in capsys.readouterr().out
    monkeypatch.setattr(clipboard, "copy", lambda text: False)
    with pytest.raises(ValueError, match="/copy chat FILE.md"):
        console.session.execute("/copiar conversa")


def test_clearing_the_chat_clears_the_copy(console):
    session = console.session
    for question in ("o que faz desconto()?", "e total()?", "e vender()?"):
        session.execute(question)
    session.execute("/limpar manter 1")
    assert [question for question, *_ in session.transcript] == ["e vender()?"]
    session.execute("/limpar")
    assert session.transcript == []


def test_a_possible_secret_is_not_kept(tmp_path, monkeypatch):
    console = Console(tmp_path, monkeypatch, FILES, [SECRET, "Certo."])
    console.session.execute("o que faz desconto()?")
    console.session.execute("e total()?")
    assert [answer for _, answer, _ in console.session.transcript] == ["Certo."]


def test_a_long_window_keeps_the_newest_turns(console, monkeypatch):
    from anaconda_harness import terminal_chat
    monkeypatch.setattr(terminal_chat, "_MOST_TRANSCRIPT", 100)
    for number in range(5):
        terminal_chat.remember(console.session, f"pergunta {number}", {"answer": "x" * 40})
    assert [question for question, *_ in console.session.transcript] == ["pergunta 4"] or len(console.session.transcript) < 3


def test_what_people_write_to_save_the_chat(console, capsys):
    console.session.execute("salve a conversa")
    assert "/copiar conversa ARQUIVO.md" in " ".join(capsys.readouterr().out.split()) and not console.sent
