"""The welcome tracks the command separately from user-provided text."""
import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import console_ui, i18n, terminal, theme


def render(width, height, *, repository="shop", scope=".", model="gpt-6.3-astra", effort=None):
    output = DummyOutput()
    output.get_size = lambda: Size(rows=height, columns=width)
    drawn = []
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui._print = lambda fragments, **kwargs: drawn.extend(fragments)
        ui.welcome(repository, scope, model, provider="codex", effort=effort)
    lines = "".join(value for _, value in drawn).splitlines()
    assert all(theme.cells(line) <= width for line in lines)
    assert len(lines) + 6 <= height
    return lines


@pytest.fixture(autouse=True)
def still(monkeypatch):
    monkeypatch.setattr(console_ui.motion, "intro_allowed", lambda _: False)
    monkeypatch.setattr(console_ui.motion, "reduced_motion", lambda: False)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("field", ["repository", "scope", "model"])
@pytest.mark.parametrize("suffix", ["", "-v2"])
def test_text_inside_fields_cannot_hide_an_action(language, field, suffix):
    with i18n.using(language):
        command = i18n.usage("/effort")
        value = "dir   " + command + suffix
        lines = render(40, 23, **{field: value})
        assert any(value in line for line in lines)
        actions = [line.strip().split()[0] for line in lines if line.strip().startswith("/")]
        expected = [i18n.usage(k).split()[0] for k in ("/login sign-in", "/analyze", "/skill", "/effort", "/help")]
        assert actions == expected


@pytest.mark.parametrize("language", ["en", "pt"])
def test_a_model_name_cannot_hide_the_shortcut_on_the_effort_row(language):
    with i18n.using(language):
        command = i18n.usage("/effort")
        lines = render(40, 23, model="dir   " + command + "-v2", effort="high")
        active, = [line for line in lines if "high" in line]
        assert active.endswith("high   " + command)
        assert not any(line.strip().startswith(command) for line in lines)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("height", [10, 11, 15, 23])
def test_a_hidden_model_row_returns_the_shortcut_to_the_links(language, height):
    with i18n.using(language):
        command = i18n.usage("/effort")
        lines = render(80, height)
        shown, = [line for line in lines if command in line]
        assert shown.count(command) == 1
        if height == 10:
            assert i18n.usage("/help") in shown and "gpt-6.3-astra" not in shown
        else:
            assert "gpt-6.3-astra" in shown


@pytest.mark.parametrize("effort", ["auto", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"])
@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_portuguese_shortcut_never_wraps_away_from_its_value(effort, extra):
    with i18n.using("pt"):
        command = i18n.usage("/effort")
        # Two spaces, the seven-cell label, two spaces, the value, three spaces, then the shortcut.
        needed = 2 + theme.cells("Esforço") + 2 + len(effort) + 3 + theme.cells(command)
        lines = render(needed + extra, 23, effort=effort)
        heading = next(i for i, line in enumerate(lines) if i18n.tr("Get started") in line)
        value, = [line for line in lines[:heading] if line.strip().startswith("Esforço")]
        position, = [i for i, line in enumerate(lines) if command in line]
        # At 30 columns the longer "Repositório" label replaces "Pasta".
        if extra < 0 or needed + extra == 30:
            assert value.endswith(effort) and position > heading
            assert lines[position].strip().startswith(command)
        else:
            assert position < heading and value.endswith(effort + "   " + command)
