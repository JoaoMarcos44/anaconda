"""Exercise the actual VT100 renderer, input buffer and terminal cell layout."""

import io
import re

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, i18n, motion, terminal, theme
from anaconda_harness.review import DEFAULT_MODELS


@pytest.mark.parametrize("width", [23, 24, 40, 80, 116])
@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_welcome_leaves_room_for_the_complete_prompt(width, provider):
    stream = io.StringIO()
    output = Vt100_Output(stream, lambda: Size(rows=23, columns=width))
    path = "C:/projetos/" + "pasta-longa/" * 10 + "loja"
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui.welcome(path, ".", DEFAULT_MODELS[provider], provider=provider)

    # Strip VT control sequences, including the private cursor and autowrap modes.
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", stream.getvalue())
    lines = text.strip().splitlines()
    assert lines[0].startswith("🐦‍⬛ ANACONDA")
    assert all(get_cwidth(line) <= width for line in lines)
    assert len(lines) + 1 + 5 <= 23  # space, framed input with context, toolbar
    assert any(line.strip().endswith("loja") and "…" in line for line in lines)
    assert "root" in text.lower() and provider in text and DEFAULT_MODELS[provider] in text
    actions = lines[lines.index("▸ Get started") + 1:]
    expected = ["/login", "/analyze", "/skill", "/help"]
    if provider == "codex" and width in (23, 24, 40):
        expected.insert(-1, "/effort")
    elif provider == "codex":
        assert any(DEFAULT_MODELS[provider] in line and "/effort" in line for line in lines)
    assert text.count("/effort") == int(provider == "codex")
    assert [line.split()[0] for line in actions] == expected


@pytest.mark.parametrize("language", ["en", "pt"])
def test_welcome_sizes_paths_with_the_translated_label_column(monkeypatch, language):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=48))
    fragments = []
    path = "p" * 30 + "/src"
    with i18n.using(language), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui, "_print", lambda parts, **kw: fragments.extend(parts))
        ui.welcome(path, path, "gpt-6.3-astra")
        lines = "".join(text for _, text in fragments).splitlines()
        for label in ("Repository", "Scope"):
            line = next(line for line in lines if line.strip().startswith(i18n.tr(label)))
            assert line.endswith("/src") and get_cwidth(line) <= 48
            if language == "en":
                assert path in line


def test_input_frame_uses_one_editing_row_at_rest_and_expands_for_wrapped_text():
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=32, columns=40))
    heights = []

    def observe(app):
        if not app.is_done:
            window = app.layout.current_window
            rows = window.preferred_height(width=38, max_available_height=32)
            heights.append((app.current_buffer.text, rows.max, window.render_info.window_height))

    question = "Como calcular o total de itens de uma loja sem arredondar cada posição?"
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui._session.app.after_render += observe
        pipe.send_text(question + "\r")
        assert ui.read("loja", ".", "modelo") == question
        assert ("", 1, 1) in heights
        pipe.send_text("\r")
        assert ui._session.prompt(default=question) == question
        assert any(text == question and rows >= 2 for text, _, rows in heights)


@pytest.mark.parametrize(("provider", "blue"), [("codex", False), ("claude-code", False), ("codex", True)])
@pytest.mark.parametrize("sources", [False, True])
def test_small_terminal_keeps_help_and_git_state_readable(provider, blue, sources):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=23))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text("/ajuda\r")
        assert ui.read("loja", ".", "modelo", provider=provider, sources=sources, blue=blue) == "/ajuda"
        ui._session.default_buffer.reset()
        idle = "".join(value for _, value in ui._toolbar())
        assert "Tab" in idle and "/ajuda" in idle and "…" not in idle
        pipe.send_text("Como somar?\r")
        assert ui.read("loja", ".", "modelo", provider=provider, sources=sources, blue=blue) == "Como somar?"
        status = "".join(value for _, value in ui._toolbar())
        assert provider in status and "Git" in status and "…" not in status
        assert ("Blue" in status) == blue
        expected = ("com fontes Git", "Git on") if sources else ("sem fontes Git", "Git off")
        assert any(label in status for label in expected)


@pytest.mark.parametrize("locale", ["en", "pt"])
@pytest.mark.parametrize(("provider", "blue"), [("codex", False), ("claude-code", False), ("codex", True)])
@pytest.mark.parametrize("sources", [False, True])
def test_toolbar_translates_before_fitting_its_git_state(locale, provider, blue, sources):
    width = 80
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=24, columns=width))
    with i18n.using(locale), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text("2 + 2?\r")
        ui.read("loja", ".", "modelo", provider=provider, sources=sources, blue=blue)
        for width in (23, 24, 40, 80):
            for text in ("", "2 + 2?"):
                ui._session.default_buffer.reset(document=Document(text))
                hint = "".join(value for _, value in ui._toolbar())
                assert get_cwidth(hint) <= width and "…" not in hint
                if text:
                    assert provider in hint and ("Blue" in hint) == blue
                    if width == 80:
                        assert ("Question for" if locale == "en" else "Pergunta para") in hint
                else:
                    assert "Tab" in hint and ("/help" if locale == "en" else "/ajuda") in hint
                if locale == "en":
                    labels = ("Git sources on", "with Git sources", "Git on") if sources else (
                        "Git sources off", "without Git sources", "Git off")
                    assert "completar" not in hint and "fontes" not in hint
                else:
                    labels = ("fontes Git ativas", "com fontes Git", "com Git") if sources else (
                        "fontes Git desativadas", "sem fontes Git", "sem Git")
                assert any(label in hint for label in labels), hint


@pytest.mark.parametrize("width", [23, 39, 79])
def test_path_hint_names_the_required_command_without_truncation(width):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        for command in ("/ler ", "/escopo ", "/slice ", "/read "):
            pipe.send_text(command + "\r")
            assert ui.read("loja", ".", "modelo") == command
            hint = "".join(value for _, value in ui._toolbar())
            required = "/index" if command in ("/slice ", "/read ") else "/indexar"
            assert "Tab" in hint and required in hint.split() and "…" not in hint
            assert get_cwidth(hint) <= width


@pytest.mark.parametrize(("width", "rows"), [(24, 12), (42, 14), (80, 16)])
def test_short_windows_keep_the_crow_and_room_for_the_prompt(width, rows):
    stream = io.StringIO()
    output = Vt100_Output(stream, lambda: Size(rows=rows, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui.welcome("loja", "src", "modelo")
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", stream.getvalue())
    assert text.startswith("🐦‍⬛ ANACONDA")
    assert len(text.strip().splitlines()) + 6 <= rows


@pytest.mark.parametrize(("width", "provider"), [(23, "codex"), (40, "codex"), (43, "claude-code"), (75, "codex")])
@pytest.mark.parametrize("sources", [False, True])
def test_idle_bar_keeps_source_state_alongside_the_shortcuts(width, provider, sources):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=24, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text("\r")
        ui.read("loja", ".", "modelo", provider=provider, sources=sources)
        status = "".join(value for _, value in ui._toolbar())
    labels = ("fontes Git ativas", "Git on") if sources else ("fontes Git desativadas", "Git off")
    assert any(label in status for label in labels)
    assert "Tab" in status and "/ajuda" in status and "…" not in status
    assert width < 40 or provider in status
    assert get_cwidth(status) <= width


def test_animation_prioritizes_the_operation_and_duration_over_an_incomplete_hint():
    label = "Preparing Git sources · Ctrl+C cancels"
    for width in (38, 44, 55, 80):
        frame = motion.spinner_frame(3, 12, width, theme.Mode(rich=True), label)
        text = "".join(value for _, value in frame)
        assert "•▼•" in text and "12 s" in text and get_cwidth(text) < width
        assert "Ctrl" not in text or text.endswith("Ctrl+C cancels")
        if width >= 44:
            assert "Preparing Git sources" in text


@pytest.mark.parametrize(("command", "usage"), [("/ler", "/ler CAMINHO[:LINHA]"), ("/read", "/read PATH[:LINE]")])
def test_indexed_read_hint_keeps_the_line_syntax_in_a_small_window(command, usage):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=20, columns=24))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text(f"{command} exemplo.py\r")
        ui.read("loja", ".", "modelo", paths=("exemplo.py",))
        text = "".join(value for _, value in ui._toolbar())
    assert usage in text and "…" not in text and get_cwidth(text) <= 24


@pytest.mark.parametrize("width", [23, 24, 40, 80])
def test_command_hints_never_cut_off_an_argument_or_leave_brackets_open(width, capsys):
    commands = terminal.completion_commands()
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=20, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(commands, input=pipe, output=output)
        for command in commands:
            ui._session.default_buffer.reset(document=Document(command))
            hint = "".join(text for _, text in ui._toolbar())
            assert get_cwidth(hint) <= width and "…" not in hint, (command, hint)
            assert hint.count("[") == hint.count("]"), (command, hint)
        if width <= 40:
            for command in ("/login", "/checkpoint"):
                ui._session.default_buffer.reset(document=Document(command))
                hint = "".join(text for _, text in ui._toolbar())
                help_line = hint[hint.index("/help "):].strip()
                terminal.Session().execute(help_line)
                assert command in capsys.readouterr().out


def test_time_and_crow_remain_visible_after_a_minute_in_a_narrow_window():
    frame = motion.spinner_frame(2, 68, 24, theme.Mode(rich=True), "Indexando o commit local")
    text = "".join(value for _, value in frame)
    assert "•▼•" in text and "1 min 08 s" in text and get_cwidth(text) < 24


@pytest.mark.parametrize(("width", "elapsed", "duration"), [(10, 4, "4s"), (12, 68, "1:08"), (17, 675, "11:15")])
def test_compact_flight_keeps_elapsed_time_readable(width, elapsed, duration):
    for tick in range(4):
        frame = motion.spinner_frame(tick, elapsed, width, theme.Mode(rich=True), "Analisando o repositório")
        text = "".join(value for _, value in frame)
        assert "•▼•" in text and text.endswith(duration)
        assert get_cwidth(text) < width


@pytest.mark.parametrize(("command", "unit"), [("/orcamento", "bytes UTF-8"), ("/budget", "UTF-8 bytes")])
@pytest.mark.parametrize("width", [40, 80])
def test_budget_toolbar_explains_the_unit_without_cutting_off_the_hint(command, unit, width):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=20, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text(command + " 4096\r")
        ui.read("loja", ".", "modelo")
        hint = "".join(value for _, value in ui._toolbar())
    assert command in hint and unit in hint and "…" not in hint and get_cwidth(hint) <= width


@pytest.mark.parametrize("width", [24, 80])
def test_retired_destination_shows_how_to_resume_before_typing_a_question(width):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=20, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        for line in ("", "Quanto custa?", "/perguntar Quanto custa?", "/implementar Corrija o total",
                     "achados importantes na loja?"):
            pipe.send_text(line + "\r")
            assert ui.read("loja", ".", "modelo", provider="claude") == line
            hint = "".join(value for _, value in ui._toolbar())
            assert "/provedor" in hint and "Pergunta para" not in hint
            assert "…" not in hint and get_cwidth(hint) <= width
        for line, verb in (("anaconda update", "/update"), ("codex login", "codex login")):
            pipe.send_text(line + "\r")
            assert ui.read("loja", ".", "modelo", provider="claude") == line
            assert verb in "".join(value for _, value in ui._toolbar())


@pytest.mark.parametrize("width", [23, 80])
def test_retired_destination_shows_the_active_language(width):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=20, columns=width))
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        for line in ("", "How much?", "/ask How much?"):
            pipe.send_text(line + "\r")
            assert ui.read("loja", ".", "modelo", provider="claude") == line
            hint = "".join(value for _, value in ui._toolbar())
            assert "Choose /provider" in hint
            assert "…" not in hint and get_cwidth(hint) <= width
            if width == 80:
                assert "codex or claude-code" in hint


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("provider, model, effort", [
    ("codex", "gpt-6.3-astra", "persistent"), ("claude-code", "claude-sonnet-4-6", None),
])
def test_active_focus_stays_visible_across_resizes_without_moving_the_editor(monkeypatch, language, provider, model, effort):
    width, rows = 40, 18
    out = Vt100_Output(io.StringIO(), lambda: Size(rows=rows, columns=width))
    with i18n.using(language), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=out)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        for skill in (*terminal.SKILLS, None):
            ui.read("work", ".", model, provider=provider, effort=effort, skill=skill)
            for width in (40, 100, 40):
                frames = []
                for question in ("", "Explain this", "/help", ""):
                    ui._session.default_buffer.reset(Document(question))
                    lines = "".join(text for _, text in ui._message()).splitlines()
                    assert all(get_cwidth(line) <= width - 4 for line in lines)
                    assert "work" in lines[0] and model in lines[0]
                    if effort:
                        assert effort in lines[0]
                    if skill:
                        assert "\n".join(lines).count(i18n.tr(f"Focus {skill}")) == 1
                    assert len(lines) == (3 if skill and width == 40 else 2)
                    frames.append((lines[:-1], get_cwidth(lines[-1])))
                assert all(frame == frames[0] for frame in frames)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [23, 24, 26, 28, 30, 32])
def test_narrow_headers_identify_every_active_skill_and_use_real_shortcuts(monkeypatch, language, width):
    from anaconda_harness.commands import parse_command

    out = Vt100_Output(io.StringIO(), lambda: Size(rows=16, columns=width))
    with i18n.using(language), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=out)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        for skill in terminal.SKILLS:
            ui.read("repo", ".", "gpt-6.3-astra", effort="high", skill=skill)
            lines = "".join(text for _, text in ui._message()).splitlines()
            assert all(get_cwidth(line) <= width - 4 for line in lines)
            context_rows = 1 if "gpt-6.3-astra" in lines[0] else 2
            assert "gpt-6.3-astra" in lines[context_rows - 1] and "high" in lines[0]
            focus_rows = lines[context_rows:-1]
            assert 1 <= len(focus_rows) <= 2
            focus = "".join(line.strip() for line in focus_rows)
            assert focus in {skill, "/" + skill, i18n.tr(f"Focus {skill}")}, (skill, lines)
            if focus.startswith("/"):
                assert parse_command(focus) == ("/skill", skill)
            if len(focus_rows) == 2:
                assert focus_rows[0].endswith("-"), lines


@pytest.mark.parametrize("height", [8, 12, 15, 17, 18, 20, 24])
def test_focus_row_reserves_room_for_the_complete_prompt(monkeypatch, height):
    width = 40
    out = Vt100_Output(io.StringIO(), lambda: Size(rows=height, columns=width))
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=out)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        monkeypatch.setattr(motion, "intro_allowed", lambda _: False)
        drawn = []
        monkeypatch.setattr(ui, "_print", lambda parts, **kw: drawn.extend(parts))
        args = ("work", ".", "claude-sonnet-4-6")
        options = dict(provider="claude-code", skill="regression-review")
        ui.welcome(*args, **options)
        ui.read(*args, **options)
        prompt = "".join(text for _, text in ui._message()).splitlines()
        assert len(prompt) == (2 if height == 8 else 3)
        welcome = "".join(text for _, text in drawn).strip().splitlines()
        assert len(welcome) + len(prompt) + 4 <= height
        assert all(get_cwidth(line) <= width for line in welcome)


def test_focus_is_visible_after_help_and_not_retained_after_enter():
    frames = []
    stream = io.StringIO()
    out = Vt100_Output(stream, lambda: Size(rows=18, columns=40))
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=out)
        ui.welcome("work", ".", "claude-sonnet-4-6", after_command=True, provider="claude-code", skill="regression-review")

        def observe(app):
            screen = app.renderer.last_rendered_screen
            if app.is_done:  # prompt_toolkit has already released the rendered screen.
                frames.append((True, "".join(text for _, text in ui._message())))
            elif screen is not None:
                frames.append((False, "\n".join("".join(row[x].char for x in range(40))
                                                  for _, row in sorted(screen.data_buffer.items()))))

        ui._session.app.after_render += observe
        pipe.send_text("Follow up\r")
        assert ui.read("work", ".", "claude-sonnet-4-6", provider="claude-code", skill="regression-review") == "Follow up"
    live = [text for done, text in frames if not done]
    assert live and all("Focus regression-review" in text and "claude-sonnet-4-6" in text for text in live)
    assert frames[-1][0] and "Focus regression-review" not in frames[-1][1]


def test_continuing_after_an_initial_command_leaves_the_result_visible():
    stream = io.StringIO()
    output = Vt100_Output(stream, lambda: Size(rows=24, columns=80))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui.welcome("loja", ".", "modelo", after_command=True)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", stream.getvalue())
    assert text.startswith("🐦‍⬛ ANACONDA") and len(text.strip().splitlines()) == 1


def test_reduced_motion_keeps_the_prompt_visible_and_still_explains_cancellation(monkeypatch):
    monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1")
    stream = io.StringIO()
    size = Size(rows=17, columns=80)
    output = Vt100_Output(stream, lambda: size)
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui.welcome("loja", ".", "modelo")
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", stream.getvalue())
    assert "reduced motion" in text and len(text.strip().splitlines()) + 6 <= size.rows
    status = motion.spinner_frame(0, 0, 80, theme.Mode(rich=True),
                                  "Preparing Git sources · Ctrl+C cancels", static=True)
    assert "Ctrl+C cancels" in "".join(value for _, value in status)


@pytest.mark.parametrize("width, height, status, effort, language", [
    (50, 19, "none", None, "en"), (52, 18, "empty", None, "en"),
    (80, 20, "none", "persistent", "en"), (44, 19, "empty", "persistent", "en"),
    (40, 17, "none", "persistent", "pt"), (28, 17, "none", None, "en"),
    (24, 11, "empty", None, "en"), (48, 19, "empty", "persistent", "pt"),
])
def test_startup_preserves_the_title_prompt_and_wrapped_notices(
        monkeypatch, tmp_path, width, height, status, effort, language):
    fragments = []
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=height, columns=width))
    mode = theme.Mode(rich=True, width=width - 1)
    monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1")
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, status))
    monkeypatch.setattr(terminal, "emit", lambda *blocks: fragments.extend(theme.render(blocks, mode)))
    monkeypatch.setattr(theme, "mode", lambda *_: mode)
    with i18n.using(language), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui, "_print", lambda parts, **kw: fragments.extend(parts))
        monkeypatch.setattr(ui, "read", lambda *args, **kw: "/exit")
        monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
        assert terminal.session(data_dir=tmp_path, model="gpt-6.3-astra", effort=effort,
                                skill="code-review" if effort else None) == 0
        report = "".join(text for _, text in fragments)
        lines = report.splitlines()
        assert lines[0].startswith("🐦‍⬛ ANACONDA")
        assert len(lines) + 6 <= height, report
        assert all(get_cwidth(line) <= width for line in lines), report
        message = ("No Git repository here. Use /repo PATH or type “List local repositories”." if status == "none"
                   else "This repository has no commits. Create an initial commit before inspecting sources.")
        assert " ".join(report.split()).count(i18n.tr(message)) == 1
        if effort:
            assert report.count("Ctrl+C") == 1 and "24" in report
        if width >= 48:
            assert "/skill" in report and i18n.usage("/effort") in report


@pytest.mark.parametrize("width", [40, 41, 52, 80, 120])
@pytest.mark.parametrize("failed", [False, True])
def test_context_and_editable_line_share_the_picker_inset(width, failed):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=24, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui._context = ("shop", "src", "gpt-small · high")
        ui.mark_error(failed)
        positions = []
        for value in ("", "f", "/effort", "a long question"):
            ui._session.default_buffer.reset(Document(value))
            context, prompt = "".join(t for _, t in ui._message()).splitlines()
            assert context.startswith(" ◆ shop · src · "), context
            assert prompt.startswith(" ") and prompt.endswith("! › " if failed else "› ")
            assert get_cwidth(context) <= width - 4
            positions.append(get_cwidth(prompt))
        assert len(set(positions)) == 1


@pytest.mark.parametrize("width", [40, 54, 80])
@pytest.mark.parametrize("failed", [False, True])
def test_wrapped_question_aligns_with_first_character_inside_both_borders(width, failed):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=24, columns=width))
    text = "Q" * 133
    frames = []

    def record(app):
        screen = app.renderer.last_rendered_screen
        if not app.is_done and screen is not None and app.current_buffer.text == text:
            rows = ["".join(cells[x].char for x in range(width)) for _, cells in sorted(screen.data_buffer.items())]
            frames.append([row for row in rows if "Q" in row])

    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui._context = ("shop", ".", "gpt-small")
        ui.mark_error(failed)
        ui._session.app.after_render += record
        pipe.send_text("\r")
        assert ui._session.prompt(default=text) == text
    assert frames
    for rows in frames:
        assert len(rows) > 1 and "".join("Q" * row.count("Q") for row in rows) == text
        assert len({row.index("Q") for row in rows}) == 1, rows
        assert all(row.startswith("│ ") and row.endswith(" │") for row in rows), rows
