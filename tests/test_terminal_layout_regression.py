"""Literal paths and localized shell guidance must survive narrow terminal layouts."""
from unittest.mock import Mock

import pytest
from prompt_toolkit.document import Document
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import i18n, providers, terminal, theme
from anaconda_harness.experiment_data import fixture_repository
from tests.test_anaconda_console_ui import console_input


def _field_value(rows, label):
    """Remove only the label column, including its continuation indent."""
    start = next(i for i, line in enumerate(rows) if line.startswith(label))
    part = rows[start][len(label):]
    indent = len(rows[start]) - len(part.lstrip())
    pieces = [rows[start][indent:]]
    for line in rows[start + 1:]:
        if not line.startswith(" " * indent):
            break
        pieces.append(line[indent:])
    return "".join(pieces)


@pytest.mark.parametrize("width", [40, 52, 79, 120])
def test_rich_repository_fields_wrap_without_losing_path_characters(tmp_path, monkeypatch, capsys, width):
    repo = tmp_path / "loja com  espaços"
    scope = "catalogo de itens/arquivos  com espaços/estoque"
    fixture_repository(repo, {scope + "/items.py": "stock = 5\n"}, "Scope with spaces")
    monkeypatch.setattr(theme, "mode", lambda stream=None: theme.Mode(rich=True, width=width, color=False))
    session = terminal.Session(repo=repo, scope=scope, data_dir=tmp_path / "profile")
    with i18n.using("pt"):
        session.execute("/repo")
    rows = capsys.readouterr().out.splitlines()
    assert all(theme.cells(row) <= width for row in rows)
    assert _field_value(rows, "Repositório") == str(repo)
    assert _field_value(rows, "Escopo") == scope
    assert "Fontes Git na conversa" in "\n".join(rows)


@pytest.mark.parametrize("language,full", [("en", "run in a terminal"), ("pt", "execute no terminal")])
@pytest.mark.parametrize("program,action", [
    ("rsi", "status"), ("/rsi", "cycle"), ("ANACONDA.EXE rsi", "check-cases"),
    ("anaconda-audit rsi", "avaliar-diff"), ("/rsi", "evaluate-diff"),
])
def test_typed_shell_command_never_looks_incomplete_or_like_a_chat_question(
        monkeypatch, program, action, language, full):
    send = Mock(side_effect=AssertionError("unexpected chat"))
    monkeypatch.setattr(providers.codex, "complete", send)
    hidden = "PATH_NOT_FOR_THE_TOOLBAR"
    with i18n.using(language), console_input() as (console, _, output):
        console._session.default_buffer.reset(document=Document(f"{program} {action} --repo {hidden}"))
        command = f"anaconda rsi {action}"
        for width in range(8, 121):
            output.columns = width
            parts = console._toolbar()
            text = "".join(value for _, value in parts)
            assert get_cwidth(text) <= width
            assert hidden not in text and "…" not in text and "codex" not in text
            if len(command) <= width:
                assert command in text
            else:
                assert "terminal" in text.lower() and "anaconda" not in text
            if len(command) + len(" · terminal") <= width:
                assert "terminal" in text
            if len(command) + len(" · ") + len(full) + 2 <= width:
                assert full in text
            if language == "en":
                assert "execute no terminal" not in text
    send.assert_not_called()
