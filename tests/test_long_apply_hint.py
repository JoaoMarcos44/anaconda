"""Apply suggestions keep their language even with many destination paths."""
from types import SimpleNamespace

import pytest

from anaconda_harness import apply_answer, i18n, terminal_chat


@pytest.mark.parametrize("language", ["en", "pt", "source"])
@pytest.mark.parametrize("insert", [False, True], ids=["replace", "insert"])
@pytest.mark.parametrize("count", [1, 80], ids=["short", "long"])
@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_apply_offer_keeps_language_and_literal_paths(monkeypatch, capsys, request, language, insert, count, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    paths = [f"src/{chr(97 + index // 26)}{chr(97 + index % 26)}/long_component_name.ts"
             for index in range(count)]
    planned = SimpleNamespace(files=dict.fromkeys(paths), changes=[SimpleNamespace(inserts=insert)])
    monkeypatch.setattr(apply_answer, "plan", lambda session: planned)
    session = SimpleNamespace(last_answer="```ts\nfunction f() {}\n```", one_shot=False, apply_offered=False)

    with i18n.using(language):
        terminal_chat.offer_to_apply(session)
        output = capsys.readouterr().out
        terminal_chat.offer_to_apply(session)
        assert not capsys.readouterr().out

    names = ", ".join(paths)
    if language == "en":
        prefix = "To insert the code in " if insert else "To change the function in "
        suffix = ", type apply this. You'll see a diff first." if insert else ", type apply this. The diff comes first."
    else:
        prefix = "Para inserir o código em " if insert else "Para trocar a função em "
        suffix = ", escreva aplique isso. O diff aparece antes."
    assert " ".join((prefix + names + suffix).split()) in " ".join(output.split())
    assert session.apply_offered


@pytest.mark.parametrize("field,value", [("one_shot", True), ("apply_offered", True), ("last_answer", "No code")])
def test_apply_offer_respects_session_controls(monkeypatch, capsys, field, value):
    session = SimpleNamespace(last_answer="```ts\nfunction f() {}\n```", one_shot=False, apply_offered=False)
    setattr(session, field, value)
    monkeypatch.setattr(apply_answer, "plan", lambda _: pytest.fail("unexpected plan"))
    terminal_chat.offer_to_apply(session)
    assert not capsys.readouterr().out


def test_long_unrelated_text_is_not_translated():
    original = "Texto de outra pessoa. " * 100
    with i18n.using("en"):
        assert i18n.tr(original) == original
