"""A private question must not send a second, unmarked copy of its own marked prose."""
from unittest.mock import Mock
from weakref import ref

import pytest

from anaconda_harness import console_ui, private_prompt, prompt_privacy, providers, terminal


@pytest.mark.parametrize("outside", [
    "Reunião Ômega", "REUNIÃO  ÔMEGA", "reuniao omega", "Reunia\u0303o O\u0302mega",
    "REUNIAO\u00a0\tOMEGA", "Ｒeunião\u200b Ômega",
])
@pytest.mark.parametrize("command,tag", [("/privado", "confidencial"), ("/private", "confidential")])
def test_private_copy_stops_before_consent_or_receipt(
        tmp_path, monkeypatch, capsys, command, tag, outside):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    note = "Reunião Ômega"
    line = f"Veja {outside}. [private]Outra nota[/private] e [{tag}]  {note}  [/{tag}]"
    confirm, send = Mock(return_value=True), Mock(return_value=("Resposta fictícia", None))
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", lambda: line)
    monkeypatch.setattr(providers.codex, "complete", send)

    with pytest.raises(prompt_privacy.SensitivePrompt) as exc:
        state.execute(command)
    assert str(exc.value) == prompt_privacy.BLOCKED and exc.value.__context__ is None
    confirm.assert_not_called()
    send.assert_not_called()
    assert not state.failed_line and not state.chat.history and not state.transcript
    assert not list(tmp_path.iterdir())
    output = "".join(capsys.readouterr())
    assert all(marker not in output for marker in (outside, note, "Outra nota"))


@pytest.mark.parametrize("hidden,visible", [
    ("x", "Compare X e Y"), ("á", "Chave A"), ("mar", "Somar mar"), ("Straße", "STRASSE"),
    ("\ud83c\udf42", "Folha 🍂"), ("Orla Sul", "Mapa de orla sul!"), ("Ilha Sul", "ilha sul"),
])
def test_copy_after_the_mark_is_also_blocked(hidden, visible):
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.without_private(f"Dados [privado]{hidden}[/privado]. {visible}")


def test_block_does_not_keep_the_hidden_question_alive():
    class Question(str):
        pass

    question = Question("Confira Orla Sul. [private]Orla Sul[/private]")
    original = ref(question)
    with pytest.raises(prompt_privacy.SensitivePrompt) as caught:
        prompt_privacy.without_private(question)
    del question
    assert original() is None
    assert str(caught.value) == prompt_privacy.BLOCKED


@pytest.mark.parametrize("hidden,visible", [
    ("a", "Como alterar dados?"), ("x", "Explique o exemplo"), ("mar", "Somar números"),
    ("redacted", "Campo"), ("", "Exemplo"), ("  ", "Exemplo de campo vazio"),
    ("…", "Mostre ..."), ("...", "Mostre …"), ("{}", "Escreva {}"),
    ("Ilha Sul", "Ilha Norte"), ("Farol", "Mostre [private]FAROL[/private]"),
])
def test_partial_words_masks_and_empty_examples_stay_usable(hidden, visible):
    question = f"{visible} [private]{hidden}[/private]"
    expected = visible.replace("[private]FAROL[/private]", "<redacted>") + " <redacted>"
    assert prompt_privacy.without_private(question) == expected
