"""Keep the active model and effort visible in the next interactive prompt."""
import io
import re

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, i18n, terminal


MODEL = "gpt-6.3-astra"
WIDTHS = (23, 24, 38, 40, 80)
CONTEXTS = (
    pytest.param("work", ".", id="short-root"),
    pytest.param("repository-with-a-very-long-name-for-layout", ".", id="long-repo"),
    pytest.param("work", "components/nested/" * 6, id="long-scope"),
    pytest.param("work\x1b[31m", "components/\x1b]2;example\x07", id="escaped-controls"),
)


def next_prompts(monkeypatch, *, width, language, repo, scope, effort, skill):
    """Capture the next reads after the caller has handled a question and /help."""
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=16, columns=width))
    submissions = ("Explain unit tests.", "/help", "")
    pending = iter(submissions)
    frames = []
    with i18n.using(language), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)

        def prompt(**_kwargs):
            assert ui._picker is None
            frames.append("".join(text for _, text in ui._message()))
            return next(pending)

        monkeypatch.setattr(ui._session, "prompt", prompt)
        for submitted in submissions:
            assert ui.read(repo, scope, MODEL, effort=effort, skill=skill) == submitted
    return frames[1:]


def assert_safe_fit(frame, width, skill):
    lines = frame.splitlines()
    header = "\n".join(lines[:-1])
    focus = "".join(header.split())
    assert focus.count(skill) == 1
    assert all(get_cwidth(line) <= width - 4 for line in lines)
    focus_rows = 2 if skill == "responsible-disclosure" and width <= 24 else 1
    assert len(lines) <= 3 + focus_rows  # context, optional extra row, focus, editable line
    assert len(lines) + 4 <= 16  # retain room for the frame, editor and toolbar
    assert all(char == "\n" or (ord(char) >= 32 and not 127 <= ord(char) < 160) for char in frame)
    return header


@pytest.mark.parametrize("language", ("en", "pt"))
def test_wide_short_repository_retains_the_documented_single_header(monkeypatch, language):
    frames = next_prompts(monkeypatch, width=80, language=language, repo="work", scope=".",
                          effort="persistent", skill="code-review")
    with i18n.using(language):
        focus = i18n.tr("Focus code-review")
    for frame in frames:
        lines = frame.splitlines()
        assert len(lines) == 2
        assert all(value in lines[0] for value in ("work", MODEL, "persistent", focus))
        assert_safe_fit(frame, 80, "code-review")


@pytest.mark.parametrize("language", ("en", "pt"))
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("repo,scope", CONTEXTS)
@pytest.mark.parametrize("skill", ("code-review", "responsible-disclosure"))
def test_active_pair_survives_after_question_and_help(monkeypatch, language, width, repo, scope, skill):
    frames = next_prompts(monkeypatch, width=width, language=language, repo=repo, scope=scope,
                          effort="persistent", skill=skill)
    assert len(frames) == 2 and frames[0] == frames[1]
    for frame in frames:
        header = assert_safe_fit(frame, width, skill)
        assert header.count(MODEL) == 1
        assert header.count("persistent") == 1


@pytest.mark.parametrize("language", ("en", "pt"))
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("repo,scope", CONTEXTS)
def test_unset_effort_is_not_invented_after_question_and_help(monkeypatch, language, width, repo, scope):
    frames = next_prompts(monkeypatch, width=width, language=language, repo=repo, scope=scope,
                          effort=None, skill="code-review")
    assert len(frames) == 2 and frames[0] == frames[1]
    for frame in frames:
        header = assert_safe_fit(frame, width, "code-review")
        assert header.count(MODEL) == 1
        assert not re.search(r"\b(?:auto|none|minimal|low|medium|high|xhigh|max|ultra|persistent)\b",
                             header, flags=re.IGNORECASE)
