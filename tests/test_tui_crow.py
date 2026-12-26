"""Test terminal cancellation, waiting indicators, error handling and text rendering."""
from __future__ import annotations

import io
import sys
import threading

import pytest
from prompt_toolkit.input import create_pipe_input

from anaconda_harness import providers
from anaconda_harness import console_ui, terminal
from anaconda_harness.commands import COMMANDS


def _console(pipe, columns=80):
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output import DummyOutput

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=24, columns=columns)

    return console_ui._ConsoleUI({name: desc for name, (_, desc) in COMMANDS.items()}, input=pipe, output=Output())


# ---------------------------------------------------------------- P0-1 Ctrl+C


def test_ctrl_c_with_text_clears_the_buffer_and_keeps_the_prompt():
    with create_pipe_input() as pipe:
        console = _console(pipe)
        pipe.send_text("abc\x03/sair\r")
        assert console.read("repo", ".", "modelo") == "/sair"


def test_ctrl_c_on_empty_prompt_still_interrupts():  # Round 5 uses two keypresses within two seconds.
    with create_pipe_input() as pipe:
        console = _console(pipe)
        pipe.send_text("\x03\x03")
        with pytest.raises(KeyboardInterrupt):
            console.read("repo", ".", "modelo")


@pytest.mark.parametrize("line, note", [
    ("uma pergunta livre", "Question cancelled."),
    ("/perguntar algo", "Question cancelled."),
    ("/analisar", "Analysis cancelled."),
    ("/auditar", "Review cancelled."),
    ("/login entrar", "Login cancelled."),
])
def test_ctrl_c_during_a_command_cancels_only_the_command(line, note, monkeypatch, capsys):
    session = terminal.Session()

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(session, "ask", interrupt)
    monkeypatch.setattr(session, "local_analysis", interrupt)
    monkeypatch.setattr(session, "audit", interrupt)
    monkeypatch.setattr(providers.codex, "login_chatgpt", interrupt)
    assert session.execute(line) is None
    assert note in capsys.readouterr().out


def test_session_loop_continues_after_a_cancelled_question(monkeypatch, capsys):
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("pergunta\n/sair\n"))

    def interrupt(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(terminal.Conversation, "ask", interrupt)
    assert terminal.session() == 0
    out = capsys.readouterr().out
    assert "Question cancelled." in out and "Goodbye." in out


# ---------------------------------------------------------------- P0-2 / P1-1 crow and palette

from prompt_toolkit.data_structures import Size  # noqa: E402
from prompt_toolkit.output.vt100 import Vt100_Output  # noqa: E402
from prompt_toolkit.utils import get_cwidth  # noqa: E402

from anaconda_harness import motion, theme  # noqa: E402


def _text(fragments):
    return "".join(text for _, text in fragments)


@pytest.mark.parametrize("unicode, still, poses", [
    (True, "◢•▼•◣", ("╲•▼•╱", "─•▼•─", "╱•▼•╲", "─•▼•─")),
    (False, "('v')", ("\\'v'/", "-'v'-", "/'v'\\", "-'v'-")),
])
def test_crow_still_and_flight_poses_have_five_cells(unicode, still, poses):
    m = theme.Mode(rich=True, unicode=unicode)
    assert motion.crow(None, m) == still
    assert [motion.crow(t, m) for t in range(8)] == list(poses) * 2
    assert all(get_cwidth(pose) == 5 for pose in (still, *poses))
    assert unicode or all(pose.isascii() for pose in (still, *poses))


@pytest.mark.parametrize(("compact", "width", "period", "length"), [(False, 5, 24, 6), (True, 3, 12, 5)])
def test_pixel_snake_advances_one_square_per_tick_and_collects_food(compact, width, period, length):
    # Decode the two-by-two quadrants of each printed cell as a tiny game board.
    blocks = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"
    mode = theme.Mode(rich=True)
    boards, food = [], []
    for tick in range(period + 1):
        text = _text(motion.snake_frame(tick, mode, compact=compact))
        assert get_cwidth(text) == width and text.count("▪") <= 1
        food.append(text.find("▪"))
        squares = {(2 * x + bit % 2, bit // 2)
                   for x, cell in enumerate(text.replace("▪", " "))
                   for bit in range(4) if blocks.index(cell) & (1 << bit)}
        assert len(squares) == length
        boards.append(squares)
    assert {-1, 0, width - 1} == set(food)
    assert boards[0] == boards[-1]
    for before, after in zip(boards, boards[1:]):
        assert len(before - after) == len(after - before) == 1
        x, y = next(iter(after - before))
        assert any(abs(x - a) + abs(y - b) == 1 for a, b in before & after)


def test_waiting_for_a_prompt_keeps_the_game_even_with_space_for_a_longer_snake():
    mode = theme.Mode(rich=True)
    for width in (10, 24, 40, 80):
        for tick in range(24):
            status = motion.spinner_frame(tick, 12, width, mode, "Consultando modelo", prompt=True)
            assert _text(motion.snake_frame(tick, mode)) in _text(status)
            assert get_cwidth(_text(status)) < width and "▼" not in _text(status)
        still = motion.spinner_frame(9, 12, width, mode, "Consultando modelo", static=True, prompt=True)
        assert _text(motion.snake_frame(0, mode)) in _text(still)
        local = _text(motion.spinner_frame(2, 12, width, mode, "Indexando"))
        assert motion.crow(None if width == 80 else 2, mode) in local


@pytest.mark.parametrize("color", [False, True])
@pytest.mark.parametrize("unicode", [False, True])
def test_spinner_frame_fits_every_width(color, unicode):
    m = theme.Mode(rich=True, color=color, unicode=unicode)
    # Reserve the last column and two spaces on each side of the 16-cell run.
    status = f"  {motion.crow(None, m)}  Consultando codex {theme.glyph('dot', m)} 1 min 15 s"
    run_width = get_cwidth(status + motion.HINT) + 1 + 2 + 16 + 2
    for width in range(8, 101):
        for t in range(8):
            for static in (False, True):
                frame = motion.spinner_frame(t, 75, width, m, "Consultando codex", static=static)
                text = _text(frame)
                assert get_cwidth(text) < width and "\x1b" not in text and "\n" not in text
                assert motion.crow(None if static or width >= run_width else t, m) in text
                assert not any(char in text for char in "🐍⣀⠤⠒⠉~")
                if not unicode:
                    assert text.isascii()
    wide = _text(motion.spinner_frame(2, 12, 80, theme.Mode(rich=True), "Consultando codex"))
    assert wide.startswith("  ◢•▼•◣  Consultando codex · 12 s") and wide.rstrip().endswith("Ctrl+C cancels")
    assert "Ctrl+C" not in _text(motion.spinner_frame(0, 5, 39, theme.Mode(rich=True), "Consultando codex"))
    assert _text(motion.spinner_frame(0, 5, 20, theme.Mode(rich=True), "x")).strip().startswith("╲•▼•╱")
    narrow = _text(motion.spinner_frame(2, 68, 24, theme.Mode(rich=True), "Indexando o commit local"))
    assert "╱•▼•╲" in narrow and "1 min 08 s" in narrow


@pytest.mark.parametrize("unicode", [False, True])
def test_progress_snake_runs_through_the_gap_without_moving_the_timer_or_hint(unicode):
    mode = theme.Mode(rich=True, color=True, unicode=unicode)
    head, pellet = ("▸", "▪") if unicode else ("o", "*")
    prefix = "  " + motion.crow(None, mode) + "  Indexando " + theme.glyph("dot", mode) + " 12 s"
    lanes = []
    for tick in range(33):
        line = _text(motion.spinner_frame(tick, 12, 80, mode, "Indexando"))
        assert line.startswith(prefix + "  ") and line.endswith("  Ctrl+C cancels")
        assert get_cwidth(line) == 79
        lane = line[len(prefix):-len("Ctrl+C cancels")]
        assert lane.count(head) == 1 and lane.count(pellet) <= 1
        assert len(lane.replace(pellet, "").replace(" ", "")) == 7
        lanes.append(lane)
    assert lanes[:17] == lanes[16:]
    positions = [lane.index(head) for lane in lanes[:16]]
    assert len(set(positions)) == 16
    for before, after in zip(lanes, lanes[1:]):
        old, new = before.index(head), after.index(head)
        assert new == (old + 1 if old < max(positions) else min(positions))
        if before.find(pellet) == new:
            assert pellet not in after
    assert {lane.find(pellet) for lane in lanes} == {-1, max(positions)}
    for opts in ({"static": True}, {"prompt": True}):
        line = _text(motion.spinner_frame(6, 12, 80, mode, "Indexando", **opts))
        end = "12 s" if "prompt" in opts else theme.glyph("ellipsis", mode)
        assert line.split(end)[-1].strip() == motion.HINT


def test_elapsed_label():
    assert [motion.elapsed_label(s) for s in (0.4, 12.9, 65)] == ["", "12 s", "1 min 05 s"]


def _contrast(a, b):
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    low, high = sorted((lum(a), lum(b)))
    return (high + 0.05) / (low + 0.05)


def test_scale_tokens_contrast_on_dark_and_light_backgrounds():
    for index in range(theme.SCALE_COUNT):
        colour = theme.TOKENS[f"scale.{index}"]
        assert _contrast(colour, "#0c0c0c") >= 3 and _contrast(colour, "#ffffff") >= 3, colour
    assert theme.scales(6)[0] == "scale.0" and theme.scales(6)[-1] == "scale.4"


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _waiting(clock=None, color=False, **kw):
    buffer = io.StringIO()
    m = theme.Mode(rich=True, color=color, width=80)
    output = Vt100_Output(buffer, lambda: Size(rows=24, columns=80))
    return motion.Waiting("Consultando codex", output=output, m=m, clock=clock or _Clock(), **kw), buffer


def test_quick_operation_draws_nothing(monkeypatch):
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    waiting, buffer = _waiting()
    with waiting:
        pass
    assert "Consultando" not in buffer.getvalue()


@pytest.mark.parametrize("color", [False, True])
def test_progress_repaint_never_flushes_an_empty_line_between_frames(color):
    writes = []

    class Screen(io.StringIO):
        def write(self, text):
            writes.append(text)
            return super().write(text)

    output = Vt100_Output(Screen(), lambda: Size(rows=24, columns=80))
    with motion.Waiting("Indexando", output=output, m=theme.Mode(rich=True, color=color), delay=60) as waiting:
        waiting.tick()
        writes.clear()
        waiting.tick()
        assert len(writes) == 1
        assert writes[0].startswith("\r\x1b[K") and "Indexando" in writes[0]
    assert "".join(writes[1:]).startswith("\r\x1b[K") and writes[-1].endswith("\x1b[?25h")


def test_frames_use_the_clock_and_ctrl_c_leaves_a_clean_line(monkeypatch):
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    monkeypatch.delenv("ANACONDA_NO_ANIMATION", raising=False)
    clock = _Clock()
    waiting, buffer = _waiting(clock, delay=60)
    with pytest.raises(KeyboardInterrupt), waiting:
        clock.now += 12
        waiting.tick()
        raise KeyboardInterrupt
    raw = buffer.getvalue()
    assert "Consultando codex · 12 s" in raw
    assert raw.endswith("\x1b[?25h") and "\r\x1b[K" in raw[-20:]  # erased, cursor shown
    assert "\x1b[3" not in raw  # no colour without color mode


def test_reduced_motion_draws_one_static_line(monkeypatch):
    monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1")
    waiting, buffer = _waiting(delay=60)
    with waiting:
        waiting.tick()
        assert "◢•▼•◣  Consultando codex…" in buffer.getvalue()
        assert "⣀" not in buffer.getvalue()


@pytest.mark.parametrize("pause_first", [False, True])
def test_reduced_motion_restores_status_after_consent(monkeypatch, pause_first):
    monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1")
    ready, ticked = threading.Event(), threading.Event()
    waiting, buffer = _waiting(wait=lambda _: not ready.wait(3))
    tick = waiting.tick

    def observe():
        tick()
        ticked.set()

    monkeypatch.setattr(waiting, "tick", observe)
    with waiting:
        if not pause_first:
            ready.set()
            assert ticked.wait(2)
            assert "Consultando codex" in buffer.getvalue()
        with waiting.paused():
            if pause_first:
                ready.set()
                assert ticked.wait(2)
                assert "Consultando codex" not in buffer.getvalue()
            mark = len(buffer.getvalue())
            ticked.clear()
        assert ticked.wait(2)
        assert "Consultando codex" in buffer.getvalue()[mark:]
        ticked.clear()
        assert motion.announce("Consultando modelo local")
        assert ticked.wait(2)
        assert buffer.getvalue().count("Consultando modelo local") == 1
    assert not waiting._thread.is_alive()
    assert not motion.announce("fim")


@pytest.mark.parametrize("unicode", [True, False])
def test_static_status_stays_on_one_line_in_a_narrow_terminal(monkeypatch, unicode):
    monkeypatch.setenv("ANACONDA_NO_ANIMATION", "1")
    m = theme.Mode(rich=True, unicode=unicode, width=18)
    buffer = io.StringIO()
    output = Vt100_Output(buffer, lambda: Size(rows=24, columns=18))
    with motion.Waiting("Consultando modelo local", output=output, m=m, delay=60) as waiting:
        waiting.tick()
        line = buffer.getvalue().removeprefix("\x1b[?25l")
        assert get_cwidth(line) < 18
        assert line.startswith("◢•▼•◣" if unicode else "('v')")
        assert unicode or line.isascii()


def test_paused_erases_and_holds_the_line(monkeypatch):
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    waiting, buffer = _waiting(delay=60)
    with waiting:
        waiting.tick()
        with waiting.paused():
            mark = len(buffer.getvalue())
            waiting.tick()
            assert buffer.getvalue()[mark:] == ""


def test_plain_and_ci_never_animate(monkeypatch):
    assert not motion.Waiting("x", stream=io.StringIO()).active
    monkeypatch.setenv("CI", "true")
    assert not motion.Waiting("x", m=theme.Mode(rich=True), stream=io.StringIO()).active


def test_ask_pauses_the_snake_while_confirming(monkeypatch):
    events = []

    class Fake:
        def __init__(self, label, **kw):
            assert kw["prompt"] is True
            events.append(("start", label))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            events.append(("stop",))

        def paused(self):
            from contextlib import contextmanager

            @contextmanager
            def held():
                events.append(("pause",))
                yield
                events.append(("resume",))
            return held()

    monkeypatch.setattr(motion, "Waiting", Fake)
    session = terminal.Session()
    monkeypatch.setattr(session, "confirm_sources", lambda context: events.append(("confirm",)) or True)

    def ask(question, settings, source, *, confirm, data_dir):
        confirm(None)
        return {"answer": "ok"}

    monkeypatch.setattr(session.chat, "ask", ask)
    session.ask("pergunta")
    assert events == [("start", "Contacting Codex CLI · Ctrl+C cancels"), ("pause",), ("confirm",), ("resume",), ("stop",)]


# ---------------------------------------------------------------- P0-3 erros


def test_errors_plain_keep_the_prefix_and_rich_split_the_instruction(rich_tty):
    blocks = terminal._error_blocks(ValueError("Feche as aspas do argumento e tente novamente. Use /ajuda ler."))
    assert [type(b).__name__ for b in blocks] == ["Note", "Line"]
    assert blocks[0].text == "Feche as aspas do argumento e tente novamente." and "ANACONDA" not in blocks[0].text
    assert blocks[1].text == "  Use /ajuda ler." and blocks[1].style == "muted"
    unknown = terminal._error_blocks(ValueError("Comando desconhecido. Você quis dizer /analisar? Digite /ajuda."))
    assert unknown[0].text == "Comando desconhecido · quis dizer /analisar?"


def test_errors_in_plain_are_unchanged():
    assert terminal._error_blocks(ValueError("x. Use /y.")) == [terminal.Note("ANACONDA: x. Use /y.", "error")]


# Instructional output

from anaconda_harness.commands import COMMAND_GROUPS, first_steps  # noqa: E402


def test_first_steps_are_ordered_and_free_of_jargon():
    steps = first_steps()
    assert [usage for usage, _ in steps][:3] == ["/login sign-in", "/analyze", "/skill"]
    text = " ".join(description for _, description in steps).casefold()
    assert not any(word in text for word in ("ledger", "lente", "envelope"))
    assert first_steps("claude-code")[0][0] == "/login claude-code"


def test_help_lists_every_command_once_and_no_other():
    listed = [name for names in COMMAND_GROUPS.values() for name in names]
    assert sorted(listed) == sorted(COMMANDS)


def test_rich_help_starts_with_copyable_examples(rich_tty, capsys):
    terminal._help()
    out = capsys.readouterr().out
    assert out.index("Exemplos para copiar") < out.index("/repo")
    for name in COMMANDS:
        assert name in out


def test_next_step_hint_only_in_rich(rich_tty, monkeypatch, capsys, tmp_path):
    session = terminal.Session(repo=tmp_path)
    monkeypatch.setattr(session, "execute_command", lambda *args, **kw: None)
    session.execute("/analisar")
    assert "Use /report for the details." in capsys.readouterr().out
    rich_tty  # noqa: B018
    monkeypatch.setattr(terminal, "_rich", lambda: False)
    session.execute("/analisar")
    assert capsys.readouterr().out == ""


# Reviewer checklist, items 2 through 4


def test_no_color_toolbar_keeps_reverse_video(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    with create_pipe_input() as pipe:
        console = _console(pipe)
    attrs = console._session.style.get_attrs_for_style_str("class:bottom-toolbar")
    assert attrs.reverse


def test_color_toolbar_keeps_its_own_background(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    with create_pipe_input() as pipe:
        console = _console(pipe)
    assert not console._session.style.get_attrs_for_style_str("class:bottom-toolbar").reverse


@pytest.mark.parametrize("width", [8, 20, 30, 39])
def test_rich_cli_help_never_exceeds_the_width(width):
    from anaconda_harness import cli
    text = cli._build_parser().format_help(theme.Mode(True, False, True, width))
    too_long = [line for line in text.splitlines() if get_cwidth(line) > width]
    assert not too_long, too_long[:3]


def test_welcome_fits_below_eight_columns():
    with create_pipe_input() as pipe:
        console = _console(pipe, columns=5)
        assert console._mode().width == theme.MIN_WIDTH


# ---------------------------------------------------------------- P1-2..P2-1


@pytest.mark.parametrize("width", [8, 20, 40, 64, 100])
@pytest.mark.parametrize("unicode", [False, True])
def test_opening_snake_draws_the_rule_and_collects_the_last_point(width, unicode):
    m = theme.Mode(rich=True, color=True, unicode=unicode)
    frames = motion.intro_frames(width, m)
    rule_length = min(width - 1, 64)
    rule = theme.glyph("rule", m)
    assert len(frames) == 7 and _text(frames[-1]) == rule * rule_length
    positions = []
    head, pellet = ("▸", "▪") if unicode else ("o", "*")
    for frame in frames[:-1]:
        text = _text(frame)
        assert get_cwidth(text) == rule_length and text.count(head) == 1
        pos = text.index(head)
        positions.append(pos)
        assert text[pos + 1:] == (" " * (rule_length - pos - 2) + pellet if pos < rule_length - 1 else "")
        trail = text[:pos].lstrip(rule)
        assert rule not in trail and " " not in trail and len(trail) >= 4
    assert positions == sorted(positions)
    assert not _text(frames[0]).startswith(rule) and positions[-1] == rule_length - 1
    assert _text(frames[-2]).startswith(rule)


def test_intro_never_plays_in_ci_or_with_reduced_motion(monkeypatch):
    m = theme.Mode(rich=True, color=True, width=80)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("CI", "1")
    assert not motion.intro_allowed(m)
    monkeypatch.delenv("CI")
    monkeypatch.setenv("ANACONDA_NO_ANIMATION", "1")
    assert not motion.intro_allowed(m)
    monkeypatch.delenv("ANACONDA_NO_ANIMATION")
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    assert motion.intro_allowed(m) and not motion.intro_allowed(theme.Mode(rich=True, color=False, width=80))


def test_wordmark_letters_use_the_scales():
    with create_pipe_input() as pipe:
        head = _console(pipe)._wordmark(80)
    assert head[0][1] == "🐦‍⬛ "
    letters = [style for style, text in head[1:9]]
    assert "".join(text for _, text in head[1:9]) == "ANACONDA"
    assert letters[0] == "class:scale.0 bold" and letters[-1] == "class:scale.4 bold"


def test_prompt_arrow_warns_after_a_failure_and_recovers():
    with create_pipe_input() as pipe:
        console = _console(pipe)
        console.mark_error()
        assert console._message()[-1] == ("class:warn", "! › ")  # Round 5 adds a glyph alongside color.
        console.mark_error(False)
        assert console._message()[-1] == ("class:prompt", "› ")


def test_farewell_rich_counts_in_english(rich_tty, capsys):
    session = terminal.Session()
    session.execute("/contexto")
    session.execute("/sair")
    out = capsys.readouterr().out
    assert "🐦‍⬛  Goodbye.  1 command" in out and "min" not in out
    assert _text(motion.farewell(theme.Mode(rich=True), 0, 0)) == "  🐦‍⬛  Goodbye.\n"
    assert _text(motion.farewell(theme.Mode(rich=True, unicode=False), 3, 12)).startswith("  ('v')  Goodbye.  3 commands | 12 min")


def test_toolbar_puts_the_destination_first():
    from prompt_toolkit.document import Document
    with create_pipe_input() as pipe:
        console = _console(pipe, columns=100)
        console._session.default_buffer.reset(document=Document(""))
        status = _text(console._toolbar()).strip()
    assert status.startswith("codex · fontes Git desativadas") and status.endswith("Tab completar · /ajuda")


# Review cases M1 to M3, B1 to B3 and E2E-1


def test_activity_during_the_crow_becomes_its_label_and_never_hits_stderr(monkeypatch):
    from anaconda_harness import display
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    monkeypatch.delenv("ANACONDA_NO_ANIMATION", raising=False)
    log = []

    class Err(io.StringIO):
        def isatty(self):
            return True

        def write(self, text):
            log.append(("stderr", text))
            return len(text)

    monkeypatch.setattr(sys, "stderr", Err())
    waiting, buffer = _waiting(delay=60)
    with waiting:
        display.activity("Contacting Codex · gpt · Ctrl+C cancels")
        waiting.tick()
    assert log == []
    assert "Contacting Codex · gpt" in buffer.getvalue() and "para cancelar" not in buffer.getvalue()
    display.activity("Contacting Codex · gpt · Ctrl+C cancels")  # Preserve the previous behavior without the crow.
    assert "".join(text for _, text in log) == "Contacting Codex · gpt · Ctrl+C cancels\n"


def test_crow_reads_the_width_on_every_tick(monkeypatch):
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    columns = [80]
    buffer = io.StringIO()
    output = Vt100_Output(buffer, lambda: Size(rows=24, columns=columns[0]))
    waiting = motion.Waiting("Consultando codex", output=output, m=theme.Mode(rich=True, width=80), delay=60)
    with waiting:
        waiting.tick()
        assert "Ctrl+C cancels" in buffer.getvalue()
        mark = len(buffer.getvalue())
        columns[0] = 30
        waiting.tick()
        assert "Ctrl+C" not in buffer.getvalue()[mark:]


@pytest.mark.parametrize("prompt", [False, True])
def test_progress_respects_a_window_resized_below_the_layout_minimum(monkeypatch, prompt):
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    monkeypatch.delenv("ANACONDA_NO_ANIMATION", raising=False)
    columns = 80
    buffer = io.StringIO()
    output = Vt100_Output(buffer, lambda: Size(rows=24, columns=columns))
    with motion.Waiting("Preparando", output=output, m=theme.Mode(rich=True), delay=60, prompt=prompt) as waiting:
        waiting.tick()
        for columns in (7, 4, 1, 80):
            mark = len(buffer.getvalue())
            waiting.tick()
            raw = buffer.getvalue()[mark:]
            assert raw.startswith("\r\x1b[K")
            line = raw.removeprefix("\r\x1b[K").removeprefix("\x1b[?25l")
            assert get_cwidth(line) < columns
            if columns == 4:
                assert line == (_text(motion.snake_frame(2, waiting.m, compact=True)) if prompt else "╱▼╲")
            if columns == 80:
                assert "Preparando" in line and line.endswith(motion.HINT)


def test_crow_thread_error_stops_drawing_without_traceback(monkeypatch):
    monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
    hooked = []
    monkeypatch.setattr(threading, "excepthook", lambda args: hooked.append(args))
    waiting, buffer = _waiting(delay=0, interval=0.01)
    monkeypatch.setattr(waiting, "tick", lambda: (_ for _ in ()).throw(RuntimeError("falha")))
    with waiting:
        waiting._thread.join(timeout=2)
    assert hooked == [] and buffer.getvalue().endswith("\x1b[?25h")


def test_failed_spinner_start_does_not_register_a_stale_status(monkeypatch):
    def unavailable(_):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(motion, "_current", [])
    monkeypatch.setattr(threading.Thread, "start", unavailable)
    waiting, _ = _waiting()
    with waiting:
        assert not waiting.active
        assert not motion.announce("Operação local")
    assert not motion.announce("Próximo turno")


@pytest.mark.parametrize("started", [False, True])
def test_ctrl_c_while_starting_the_spinner_stops_the_thread(monkeypatch, started):
    start = threading.Thread.start

    def interrupt(thread):
        if started:
            start(thread)
        raise KeyboardInterrupt

    waiting, _ = _waiting(delay=60)
    monkeypatch.setattr(threading.Thread, "start", interrupt)
    try:
        with pytest.raises(KeyboardInterrupt), waiting:
            pytest.fail("the command should have been cancelled")
        assert not waiting._thread.is_alive()
        assert not motion.announce("Próximo turno")
    finally:
        waiting._stop.set()
        if started:
            waiting._thread.join(timeout=1)


def test_thread_start_must_not_turn_a_cancel_into_a_display_failure(monkeypatch):
    start = threading.Thread.start
    waiting, _ = _waiting(delay=60)
    workers = []

    def interrupted_start(worker):
        start(worker)
        workers.append(worker)
        try:
            raise KeyboardInterrupt
        except KeyboardInterrupt:
            # A signal during Condition.wait() can leave the lock released on CPython 3.12.
            raise RuntimeError("release unlocked lock")

    monkeypatch.setattr(threading.Thread, "start", interrupted_start)
    try:
        with pytest.raises(KeyboardInterrupt), waiting:
            pytest.fail("the interrupted command ran")
        assert not workers[0].is_alive()
        assert not motion.announce("Próximo turno")
    finally:
        waiting._stop.set()
        for worker in workers:
            worker.join(timeout=1)


def test_cancel_during_join_still_restores_input_and_cursor(monkeypatch):
    waiting, buffer = _waiting(delay=60)
    restored = []
    monkeypatch.setattr(motion, "_hide_typed_keys", lambda: None)
    monkeypatch.setattr(motion, "_show_typed_keys", lambda: restored.append(True))

    def interrupted_join(**kwargs):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt), waiting:
        waiting.tick()
        monkeypatch.setattr(waiting._thread, "is_alive", lambda: True)
        monkeypatch.setattr(waiting._thread, "join", interrupted_join)
    assert restored and buffer.getvalue().endswith("\x1b[?25h")
    assert not motion.announce("Próximo turno")


def test_erasing_the_spinner_cannot_prevent_confirmation(monkeypatch):
    def disconnected():
        raise OSError("terminal indisponível")

    waiting, buffer = _waiting(delay=60)
    with waiting:
        waiting.tick()
        monkeypatch.setattr(waiting.output, "erase_end_of_line", disconnected)
        with waiting.paused():
            assert buffer.getvalue().endswith("\x1b[?25h")
            mark = len(buffer.getvalue())
            waiting.tick()
            assert len(buffer.getvalue()) == mark
    assert not waiting._thread.is_alive()


def test_spinner_cleanup_cannot_mask_an_interrupted_turn(monkeypatch):
    def disconnected():
        raise OSError("terminal indisponível")

    waiting, buffer = _waiting(delay=60)
    with pytest.raises(KeyboardInterrupt), waiting:
        waiting.tick()
        monkeypatch.setattr(waiting.output, "erase_end_of_line", disconnected)
        raise KeyboardInterrupt
    assert buffer.getvalue().endswith("\x1b[?25h")
    assert not waiting._thread.is_alive()


def test_ctrl_c_in_apply_says_that_nothing_was_applied(monkeypatch, capsys):
    from anaconda_harness import patch_ui
    session = terminal.Session()
    monkeypatch.setattr(patch_ui, "handle_patch", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
    assert session.execute("/aplicar abc") is None
    assert "Cancelled. Nothing was applied." in capsys.readouterr().out  # test_implementation proves that the files return
    assert session.execute("/testar abc") is None and "Tests cancelled. Nothing was applied." in capsys.readouterr().out


def test_hidden_break_refusal_names_the_character_and_line():
    from anaconda_harness.patching import validate_patch
    from anaconda_harness.policy import ScopePolicy
    diff = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\x0cy = 3\n")
    reason = " ".join(validate_patch(diff, {"a.py"}, ScopePolicy()).reasons)
    assert "quebra de linha" in reason and "\\x0c" in reason and "linha 6" in reason


def test_short_placeholder_on_narrow_terminals():
    with create_pipe_input() as pipe:
        wide, narrow = _console(pipe, columns=80), _console(pipe, columns=30)
    assert _text(wide._placeholder()) == "Ask a question or type /skill"
    assert _text(narrow._placeholder()) == "Command or question"
