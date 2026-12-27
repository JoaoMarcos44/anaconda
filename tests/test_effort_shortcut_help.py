"""The two-number shortcut belongs to the menu, not the slash command."""
import pytest

from anaconda_harness import i18n, terminal, theme


@pytest.mark.parametrize("locale,level", [("en", "level"), ("pt", "nível")])
@pytest.mark.parametrize("width", [79, 100])
def test_effort_help_explains_menu_numbers_above_the_prompt(locale, level, width, rich_tty, capsys, tmp_path,
                                                           monkeypatch):
    monkeypatch.setenv("LINES", "24")
    rich_tty(width=width)
    with i18n.using(locale):
        state = terminal.Session(data_dir=tmp_path / "profile")
        state.execute("/help effort")
        lines = capsys.readouterr().out.splitlines()
        # Reserve five rows on a 24-row screen for the prompt and toolbar.
        assert len(lines) <= 19
        assert all(theme.cells(line) <= width for line in lines)
        example, = [line.casefold() for line in lines if "2 3" in line]
        assert "menu" in example and level in example
        assert i18n.usage("/effort") + " 2 3" not in example
        assert not state.data_dir.exists()
