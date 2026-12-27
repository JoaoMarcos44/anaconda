"""Keep context counts legible as a model's capacity becomes available."""
import io

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, i18n, terminal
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
