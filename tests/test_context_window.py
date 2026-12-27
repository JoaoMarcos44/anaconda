"""The visible context is a local snapshot, never an implicit request or an account lookup."""
import io
from unittest.mock import Mock

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import cli, codex_models, console_ui, experiment_tokens, terminal
from anaconda_harness.conversation import Conversation, GitScope, Prompt, SourceContext


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("The context meter must only inspect the in-memory session")

    monkeypatch.setattr(codex_models, "catalog", fail)
    monkeypatch.setattr(Conversation, "ask", fail)
    monkeypatch.setattr(Prompt, "submit", fail)
    monkeypatch.setattr(GitScope, "revision", fail)
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (experiment_tokens.estimate_tokens, "bytes/4"))


def test_window_reports_exact_serialized_bytes_without_exposing_text(tmp_path, capsys):
    session = terminal.Session(data_dir=tmp_path / "profile", use_sources=True, skill="code-review")
    chat = session.chat
    chat.history = [("How?", "Details 🌱" * 170), ("Q\"\\\n", "café")]
    chat.compact()
    chat.context = SourceContext(None, ("not-displayed.rs",), "hidden code 🌱")
    chat.approved = True
    chat.last_usage = {"input_tokens": 1056, "cached_input_tokens": 700, "output_tokens": 11}
    chat.last_provider = "codex"
    history = chat.history.copy()
    notes = chat.excerpts
    import json
    lines = [session.chat_settings().instructions, chat.context.text]
    for role, content in (("history_excerpts", "\n".join(notes)), ("user", history[0][0]), ("assistant", history[0][1])):
        lines.append(json.dumps({"role": role, "content": content}, ensure_ascii=False, separators=(",", ":")))
    expected = len("\n".join(lines).encode())
    session.execute("/context-window")
    out = capsys.readouterr().out
    assert f"{expected:,} / 32,000 UTF-8 bytes" in out
    assert f"{32_000 - expected:,} bytes" in out and f"{(expected + 3) // 4:,} tokens" in out and "bytes/4" in out
    assert "1 full turn" in out and "1 excerpt" in out
    assert "Active focus: code-review" in out
    assert "Last reported input" in out and "1,056 tokens" in out and "1,756" not in out
    assert "Model window" in out and "unknown" in out and "/models" in out
    assert "hidden code" not in out and "Details" not in out and "not-displayed.rs" not in out and "café" not in out
    assert chat.history == history and chat.excerpts == notes and chat.approved
    assert not list(tmp_path.iterdir())


def test_mapped_window_is_scoped_to_the_current_model_and_catalog(monkeypatch, capsys):
    catalog = Mock(return_value={"models": [
        {"id": "gpt-a", "reasoning_efforts": [], "default_reasoning_effort": None,
         "context_window": 128000, "max_context_window": 400000},
        {"id": "gpt-b", "reasoning_efforts": [], "default_reasoning_effort": None, "max_context_window": 64000},
    ]})
    monkeypatch.setattr(codex_models, "catalog", catalog)
    session = terminal.Session(model="gpt-a")
    session.execute("/window")
    assert "unknown" in capsys.readouterr().out
    catalog.assert_not_called()
    session.execute("/models")
    capsys.readouterr()
    session.execute("/context-window")
    out = capsys.readouterr().out
    assert "Model window: 128,000 tokens" in out and "Maximum window: 400,000 tokens" in out
    assert "Estimated space" in out and "before provider overhead" in out
    session.execute("/model 2")
    session.execute("/context-window")
    out = capsys.readouterr().out
    assert "128,000" not in out and "Maximum window: 64,000 tokens" in out and "Model window: unknown" in out
    assert "Estimated space" not in out
    session.execute("/model custom")
    session.execute("/context-window")
    assert "64,000" not in capsys.readouterr().out
    session.execute("/model 1")
    catalog.assert_called_once_with()
    catalog.side_effect = ValueError("unavailable")
    with pytest.raises(ValueError):
        session.execute("/models")
    session.execute("/context-window")
    assert "128,000" not in capsys.readouterr().out and not session.model_windows
    catalog.side_effect = None
    session.execute("/models")
    session.execute("/provider claude-code")
    capsys.readouterr()
    session.execute("/context-window")
    out = capsys.readouterr().out
    assert not session.model_windows and "128,000" not in out and "/models" not in out


@pytest.mark.parametrize("budget", [0, 1, 120])
def test_tiny_budgets_never_show_negative_space_or_divide_by_zero(budget, capsys):
    session = terminal.Session(budget=budget)
    session.execute("/context-window")
    out = capsys.readouterr().out
    assert "Remaining: 0 bytes" in out and "over budget" in out and "/budget" in out


def test_claude_partial_usage_is_not_counted_as_a_total(capsys):
    session = terminal.Session(provider="claude-code", model="claude-test")
    session.chat.last_provider = "claude-code"
    session.chat.last_usage = {"input_tokens": 10, "cached_input_tokens": 13, "cache_creation_input_tokens": 5}
    session.chat.last_usage_source = "assistant_message"
    session.execute("/context-window")
    out = capsys.readouterr().out
    assert "Last reported input: unavailable" in out and "28 tokens" not in out
    session.chat.last_usage_source = "result"
    session.execute("/context-window")
    assert "Last reported input: 28 tokens" in capsys.readouterr().out


def test_tokenizer_is_optional_and_used_only_for_the_explicit_panel(monkeypatch, capsys):
    from anaconda_harness.context_window import indicator

    session = terminal.Session()
    counter = Mock(return_value=987)
    factory = Mock(return_value=(counter, "tiktoken:cl100k_base"))
    monkeypatch.setattr(experiment_tokens, "token_counter", factory)
    label = indicator(session)
    assert "Local" in label and "%" in label and "~" in label
    factory.assert_not_called()
    session.execute("/context-window")
    text = capsys.readouterr().out
    assert "987 tokens" in text and "tiktoken:cl100k_base" in text
    counter.assert_called_once_with(session.chat_settings().instructions)


def test_indicator_updates_after_compaction_and_clearing():
    from anaconda_harness.context_window import indicator

    state = terminal.Session()
    initial = indicator(state)
    state.chat.history = [("long request", "details " * 500), ("latest", "ok")]
    full = indicator(state)
    assert full != initial
    state.execute("/compact")
    assert indicator(state) not in (initial, full)
    state.execute("/clear")
    assert indicator(state) == initial


@pytest.mark.parametrize("width", [23, 40, 80, 120])
def test_toolbar_keeps_the_meter_legible_at_common_terminal_widths(width):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=25, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text("\r")
        ui.read("repo", ".", "gpt-a", context_indicator="Local 17% | ~1,375/128,000 tokens")
        status = "".join(text for _, text in ui._toolbar())
    assert get_cwidth(status) <= width and "Local 17%" in status and "…" not in status
    if width >= 80:
        assert "1,375/128,000 tokens" in status and "Git off" in status


@pytest.mark.parametrize("width", [24, 45, 100])
def test_active_focus_is_shown_when_it_fits_and_disappears_when_disabled(width):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=25, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        for selected in ("code-review", "regression-review", None):
            pipe.send_text("\r")
            ui.read("repo", ".", "gpt-a", skill=selected, effort="high")
            line = "".join(text for _, text in ui._message()).splitlines()[0]
            assert get_cwidth(line) <= width and "repo" in line and "gpt-a" in line
            if width >= 45:
                assert "high" in line
            if selected and width == 100:
                assert f"Focus {selected}" in line
            elif not selected:
                assert "Focus" not in line
            if "Focus" in line:
                assert selected in line
            assert ui._completer.current_model == "gpt-a"


def test_plain_session_and_one_shot_are_local_and_discoverable(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(terminal, "interactive_console", lambda *_: None)
    prompts = []
    commands = iter(["/skill", "/code-review", "/context-window", "/skill off", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or next(commands))
    assert terminal.session() == 0
    assert all("Local" in prompt and "/context-window" in prompt for prompt in prompts)
    assert "Focus code-review" in prompts[2] and "Focus code-review" not in prompts[-1]
    out = capsys.readouterr().out
    assert "Review skills" in out and "/help skills" in out and "Context window" in out
    assert cli.main(["context-window"]) == 0 and "Model window" in capsys.readouterr().out


def test_typing_a_question_keeps_the_snapshot_visible_without_echoing_question_text():
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=25, columns=90))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        # A leading "private" is a command that rejects inline text.
        question = "a private question"
        pipe.send_text(question + "\r")
        assert ui.read("repo", ".", "gpt-a", sources=True, context_indicator="Local 17% | ~1,375/128,000 tokens") == question
        status = "".join(text for _, text in ui._toolbar())
    assert "codex" in status and "Git on" in status and "Local 17%" in status and "1,375" in status
    assert "private" not in status and get_cwidth(status) <= 90
