"""A live context estimate must not obscure where a pending question will go."""
import io

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints, console_ui, i18n, terminal
from tests.test_console_choices import _prompt_timeout


@pytest.mark.parametrize("locale", ["pt", "en"])
@pytest.mark.parametrize("sources", [False, True])
@pytest.mark.parametrize("destination", ["codex", "claude-code", "codex · Daybreak Blue"])
def test_question_keeps_provider_and_git_state_as_the_meter_shrinks(locale, sources, destination):
    minimum = destination.replace("Daybreak Blue", "Blue")
    with i18n.using(locale):
        git = i18n.word("Git on" if sources else "Git off")
        long_git = i18n.tr("com fontes Git" if sources else "sem fontes Git")
        indicator = i18n.tr("Local 107% | ~123,456/128,000 tokens")
        meter = indicator.partition(" | ")[0]
        for width in range(get_cwidth(f"{minimum} {git}"), 101):
            parts = console_hints.question_toolbar(width, destination, sources, indicator)
            text = "".join(value for _, value in parts)
            values = [value for style, value in parts if style == "class:bottom-toolbar.value"]
            assert minimum in values or destination in values
            assert git in text or long_git in text
            assert "…" not in text and get_cwidth(text) <= width
            if width >= get_cwidth(f"{minimum} {git} {meter}"):
                assert meter in text
            if width >= get_cwidth(f"{destination} {git} {indicator}"):
                assert destination in values and indicator in values
            if "~" in text:
                assert indicator in values


def test_question_resizing_restores_token_counts_without_echoing_the_question():
    width = 90
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=24, columns=width))
    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        question = "why is the sky blue?"
        pipe.send_text(question + "\r")
        assert ui.read("repo", ".", "model", sources=False,
                       context_indicator="Local 17% | ~1,375/128,000 tokens") == question
        for width in (90, 40, 23, 90):
            text = "".join(value for _, value in ui._toolbar())
            assert "codex" in text and "Git off" in text and "Local 17%" in text
            assert ("~1,375/128,000 tokens" in text) == (width == 90)
            assert question not in text and get_cwidth(text) <= width


@pytest.mark.parametrize("locale", ["pt", "en"])
@pytest.mark.parametrize("sources", [False, True])
def test_idle_meter_keeps_git_and_model_controls_at_40_columns(locale, sources):
    with i18n.using(locale):
        indicator = i18n.tr("Local 17% | ~1,375/128,000 tokens")
        for width in range(40, 101):
            parts = console_hints.idle_toolbar(width, "codex \xb7 Daybreak Blue", sources, indicator)
            text = "".join(value for _, value in parts)
            assert get_cwidth(text) <= width
            assert i18n.word("Git on" if sources else "Git off") in text
            assert indicator.partition(" | ")[0] in text
            assert "  /skill" in text and i18n.usage("/effort") in text
            if width >= 60:
                assert "codex" in text or indicator in text
