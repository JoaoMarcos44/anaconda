"""The optional menu guide must leave the compact F1 shortcuts unchanged."""
import pytest
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints, i18n


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("unicode", [False, True])
@pytest.mark.parametrize("rows", [11, 12, 20])
def test_f1_describes_model_pages_and_row_keys_together_or_neither(language, unicode, rows):
    with i18n.using(language):
        for width in range(18, 121):
            view = "".join(s for _, s in console_hints.quick_help_lines(width, rows, unicode=unicode))
            lines = [line for line in view.splitlines() if line.strip()]
            assert all(get_cwidth(line) <= width for line in lines)
            related = [line for line in lines if "PgUp" in line or "Ctrl+P" in line]
            if width <= 51 or rows < 12:
                assert not related
            elif width >= 76:
                assert len(related) == 1
            if related:
                assert len(related) == 1
                assert "PgUp/PgDn" in related[0] and "Ctrl+P/Ctrl+N" in related[0]
                assert ("Mudar de linha" if language == "pt" else "Move one row") in related[0]
                assert len(lines) == 7 and lines[-1] == related[0]
                assert [line.split()[0] for line in lines[1:-1]] == [
                    "Tab", "↑↓" if unicode else "Up/Down", "Ctrl+C", "Ctrl+L", "Ctrl+D",
                ]
