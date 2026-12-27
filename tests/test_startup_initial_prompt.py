"""The first interactive question discloses restored choices before sending."""
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import chat_prompt, cli, console_preferences, i18n, model_ui, providers, terminal, theme
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError, SKILLS


ASTRA = "gpt-6.3-astra"


@pytest.fixture
def synthetic_startup(monkeypatch, tmp_path):
    events = []
    ui = Mock(inline_choices=True)
    ui.read.side_effect = EOFError
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    monkeypatch.setattr(terminal, "repository_root", lambda _: None)
    monkeypatch.setattr(terminal, "repository_state", lambda _: None)
    monkeypatch.setattr(terminal.moved_profile, "offer", lambda _: True)
    monkeypatch.setattr(terminal.source_offer, "offered", lambda *_: None)
    waiter = SimpleNamespace(active=False, paused=nullcontext)
    monkeypatch.setattr(terminal, "_working", lambda *_, **__: nullcontext(waiter))

    @contextmanager
    def receipt(*_args, **_kwargs):
        yield "synthetic", {"identity_status": "unreported"}

    monkeypatch.setattr(chat_prompt, "conversation_receipt", receipt)

    def emit(*blocks):
        events.append(("display", blocks, theme.render_text(blocks, theme.mode())))

    monkeypatch.setattr(terminal, "emit", emit)

    def run(*, level="persistent", skill="code-review", flags=(), failure=False, keep_open=True, visual=True):
        monkeypatch.setattr(console_preferences, "load", lambda *_: {
            "model": ASTRA, "effort": level, "skill": skill,
        })

        def send(prompt, model, *, authorized, blue, effort, deadline, schema):
            events.append(("send", (model, effort, str(prompt)), ""))
            if failure:
                raise ProviderError("transport_error", "Synthetic provider failure.")
            return Reply("Synthetic answer.", execution={"reported_model": model})

        monkeypatch.setattr(providers.get("codex"), "_complete", send)
        if not visual:
            monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
            monkeypatch.setattr(terminal.prompt_privacy, "read_line", Mock(side_effect=EOFError))
        profile = tmp_path / "profile"
        if visual:
            assert cli.main(["--console", "--ledger-dir", str(profile), *flags, "--prompt", "Explain unit tests."]) == 0
        else:
            assert terminal.session(data_dir=profile, model=ASTRA, effort=level, skill=skill,
                                    command=("/perguntar", "Explain unit tests."), keep_open=keep_open) == 0
        assert not profile.exists()
        return events, ui

    return run


def occurrences(events, block_type, attribute, value):
    return [(index, rendered) for index, (kind, blocks, rendered) in enumerate(events) if kind == "display"
            for block in blocks if isinstance(block, block_type) and getattr(block, attribute) == value]


@pytest.mark.parametrize("width", [24, 79])
@pytest.mark.parametrize("level", ["persistent", "high"])
@pytest.mark.parametrize("failure", [False, True])
def test_initial_question_discloses_restored_choices_before_provider(
        synthetic_startup, rich_tty, width, level, failure):
    rich_tty(width=width)
    with i18n.using("en"):
        events, ui = synthetic_startup(level=level, failure=failure)
    sent, = [(index, payload) for index, (kind, payload, _) in enumerate(events) if kind == "send"]
    position, (model, requested_effort, prompt) = sent
    assert (model, requested_effort) == (ASTRA, level)
    assert SKILLS["code-review"] in prompt
    focus, = occurrences(events, theme.Field, "label", "Active focus")
    assert focus[0] < position and "code-review" in focus[1]
    effort, = occurrences(events, theme.Field, "label", "Requested effort")
    assert effort[0] < position and level in "".join(effort[1].split())
    assert all(theme.cells(line) <= width for line in effort[1].splitlines())
    warnings = occurrences(events, theme.Note, "text", model_ui.PERSISTENT_NOTE)
    assert len(warnings) == (level == "persistent")
    if warnings:
        assert warnings[0][0] < position
        assert model_ui.PERSISTENT_NOTE in " ".join(warnings[0][1].split())
    assert ui.read.called


def test_explicit_initial_options_are_disclosed_instead_of_saved_ones(synthetic_startup, rich_tty):
    rich_tty(width=24)
    flags = ("--model", ASTRA, "--effort", "persistent", "--skill", "context-builder")
    with i18n.using("en"):
        events, _ = synthetic_startup(level="high", skill="code-review", flags=flags)
    position, (model, effort, prompt) = next((index, payload) for index, (kind, payload, _) in enumerate(events)
                                             if kind == "send")
    focus, = occurrences(events, theme.Field, "label", "Active focus")
    assert focus[0] < position and "context-builder" in "".join(focus[1].split())
    assert (model, effort) == (ASTRA, "persistent") and SKILLS["context-builder"] in prompt
    warning, = occurrences(events, theme.Note, "text", model_ui.PERSISTENT_NOTE)
    assert warning[0] < position


def test_default_focus_is_disclosed_without_inventing_an_effort(synthetic_startup, rich_tty):
    rich_tty(width=24)
    with i18n.using("en"):
        events, _ = synthetic_startup(level=None, skill=None)
    position, (_, effort, _) = next((index, payload) for index, (kind, payload, _) in enumerate(events)
                                    if kind == "send")
    focus, = occurrences(events, theme.Field, "label", "Active focus")
    assert focus[0] < position and "general" in focus[1]
    assert effort is None
    assert not occurrences(events, theme.Field, "label", "Requested effort")
    assert not occurrences(events, theme.Note, "text", model_ui.PERSISTENT_NOTE)


@pytest.mark.parametrize("keep_open", [False, True])
def test_nonvisual_initial_question_keeps_its_previous_output_order(synthetic_startup, rich_tty, keep_open):
    rich_tty(width=79)
    with i18n.using("en"):
        events, _ = synthetic_startup(visual=False, keep_open=keep_open)
    position = next(index for index, (kind, _, _) in enumerate(events) if kind == "send")
    assert not occurrences(events, theme.Field, "label", "Active focus")
    warnings = occurrences(events, theme.Note, "text", model_ui.PERSISTENT_NOTE)
    assert len(warnings) == int(keep_open)
    if warnings:
        assert warnings[0][0] > position
