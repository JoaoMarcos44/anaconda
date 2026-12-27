"""Keep context counts legible as a model's capacity becomes available."""
import io

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints, console_ui, i18n, terminal
from tests.test_console_choices import _prompt_timeout


@pytest.mark.parametrize("source,translated", [
    ("Local 17% | ~1,375/128,000 tokens", "Contexto 17% | ~1.375/128.000 tokens"),
    ("Local 1% | ~414/1,048,576 tokens", "Contexto 1% | ~414/1.048.576 tokens"),
    ("Local over budget | ~12,345/8,000 tokens", "Contexto acima do limite | ~12.345/8.000 tokens"),
    ("Local 17% | ~1,375 tokens", "Contexto 17% | ~1.375 tokens"),
    ("Local 50% | ~128/256 tokens", "Contexto 50% | ~128/256 tokens"),
    ("model-v1.3/128,000", "model-v1.3/128,000"),
])
def test_switching_languages_only_translates_number_fields(source, translated):
    with i18n.using("pt"):
        assert i18n.tr(source) == translated
    with i18n.using("en"):
        assert i18n.tr(source) == source


@pytest.mark.parametrize("locale,amount", [("pt", "1.375/128.000"), ("en", "1,375/128,000")])
def test_prompt_and_question_share_the_localized_model_window_after_resize(locale, amount):
    width = 120
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=25, columns=width))
    with i18n.using(locale), create_pipe_input() as keys, _prompt_timeout(keys):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=keys, output=output)
        indicator = "Local 17% | ~1,375/128,000 tokens"
        for question in ("", "detalhes?"):
            keys.send_text(question + "\r")
            assert ui.read("store", ".", "model-v1.3", context_indicator=indicator) == question
            for width in (120, 42, 120):
                bar = "".join(text for _, text in ui._toolbar())
                assert ("~" + amount + " tokens" in bar) == (width == 120)
                assert get_cwidth(bar) <= width
                assert "17%" in bar


@pytest.mark.parametrize("locale", ["pt", "en"])
@pytest.mark.parametrize("sources", [False, True])
@pytest.mark.parametrize("provider", ["codex", "codex \xb7 Daybreak Blue", "claude-code"])
def test_budget_warning_survives_resizes_without_displacing_git_or_hotkeys(locale, sources, provider):
    with i18n.using(locale):
        git = i18n.word("Git on" if sources else "Git off")
        overflow = i18n.tr("Local over budget | ~12,345/128,000 tokens")
        label = overflow.partition(" | ")[0]
        at_limit = i18n.tr("Local 100% | ~8,000/128,000 tokens")
        for width in (*range(40, 113), 40):
            for render in (console_hints.idle_toolbar, console_hints.question_toolbar):
                parts = render(width, provider, sources, overflow)
                text = "".join(value for _, value in parts)
                assert get_cwidth(text) <= width and "\u2026" not in text
                assert git in text
                assert label in text or "Local >100%" in text
                if width >= 80:
                    assert overflow in text
                if "~" in text:
                    assert overflow in text
                if render == console_hints.idle_toolbar:
                    assert "  /skill" in text
                    assert (i18n.usage("/effort") in text) == provider.startswith("codex")
                else:
                    assert provider.split()[0] in text
                    assert ("Blue" in text) == ("Blue" in provider)
                normal = "".join(s for _, s in render(width, provider, sources, at_limit))
                assert get_cwidth(normal) <= width and git in normal
                assert at_limit.partition(" | ")[0] in normal and ">" not in normal


@pytest.mark.parametrize("locale", ["pt", "en"])
@pytest.mark.parametrize("sources", [False, True])
def test_small_idle_budget_warning_keeps_the_source_state_before_secondary_shortcuts(locale, sources):
    with i18n.using(locale):
        git = i18n.word("Git on" if sources else "Git off")
        warning = i18n.tr("Local over budget | ~9,999 tokens")
        for width in range(23, 40):
            parts = console_hints.idle_toolbar(width, "codex", sources, warning)
            line = "".join(value for _, value in parts)
            assert get_cwidth(line) <= width and "\u2026" not in line
            assert git in line
            assert warning.partition(" | ")[0] in line or "Local >100%" in line
            if "/skill" in line:
                assert "  /skill" in line
