"""Interactive line sessions remember choices without a visual terminal UI."""
import io
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex_models, console_preferences, console_ui, terminal
from anaconda_harness.review import DEFAULT_MODELS, SKILLS


SAVED = {"model": "test-model", "effort": "high", "skill": "code-review"}


class Stream(io.StringIO):
    def __init__(self, text="", *, tty):
        super().__init__(text)
        self.tty = tty

    def isatty(self):
        return self.tty


@pytest.fixture
def line_terminal(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(codex_models, "catalog", Mock(side_effect=AssertionError("unexpected catalog request")))
    visual_ui = Mock(side_effect=AssertionError("unexpected visual console"))
    monkeypatch.setattr(console_ui, "_ConsoleUI", visual_ui)
    session_class = terminal.Session
    monkeypatch.setattr(session_class, "ask", Mock(side_effect=AssertionError("unexpected provider request")))
    sessions = []

    def make_session(**kwargs):
        state = session_class(**kwargs)
        sessions.append(state)
        return state

    monkeypatch.setattr(terminal, "Session", make_session)

    def run(lines=(), *, options=(), stdin_tty=True, stdout_tty=True, command=(), ask=None):
        source = Stream("".join(line + "\n" for line in lines), tty=stdin_tty)
        output = Stream(tty=stdout_tty)
        args = ["--ledger-dir", str(profile), *options]
        if command:
            args.extend(command)
        else:
            args.insert(0, "--console")
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdin", source)
            patch.setattr(sys, "stdout", output)
            if ask is not None:
                patch.setattr(session_class, "ask", ask)
            assert console_ui.interactive_terminal() is (stdin_tty and stdout_tty)
            status = cli.main(args)
        assert status == 0, output.getvalue()
        visual_ui.assert_not_called()
        return sessions[-1], output.getvalue()

    return profile, run


def seed_choices(profile):
    console_preferences.save_model(profile, "codex", SAVED["model"], SAVED["effort"])
    console_preferences.save_skill(profile, "codex", SAVED["skill"])


def choices(state):
    return state.model, state.effort, state.skill


def test_tty_line_sessions_save_and_restore_confirmed_choices(line_terminal):
    profile, run = line_terminal
    first, _ = run(["/model test-model", "/effort high", "/skill code-review", "/exit"])
    assert choices(first) == ("test-model", "high", "code-review")
    assert console_preferences.load(profile, "codex") == SAVED

    second, _ = run(["/exit"])
    assert second is not first
    assert choices(second) == ("test-model", "high", "code-review")
    assert console_preferences.load(profile, "codex") == SAVED


@pytest.mark.parametrize("confirm", [False, True])
def test_tty_effort_picker_saves_only_a_confirmed_pair(line_terminal, monkeypatch, confirm):
    profile, run = line_terminal
    seed_choices(profile)
    models = [{"id": "test-model", "reasoning_efforts": ["high"]},
              {"id": "other-model", "reasoning_efforts": ["low", "high"]}]
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": models})
    state, output = run(["/effort", "2", "2" if confirm else "", "/exit"])
    assert "Choose a model" in output and "Choose effort" in output and "other-model" in output
    assert "Handle a small, well-defined change." in output
    expected = {"model": "other-model", "effort": "low", "skill": SAVED["skill"]} if confirm else SAVED
    assert choices(state) == (expected["model"], expected["effort"], expected["skill"])
    assert console_preferences.load(profile, "codex") == expected


def test_tty_does_not_read_preferences_from_an_unconfirmed_profile(line_terminal, monkeypatch):
    profile, run = line_terminal
    seed_choices(profile)
    offer = Mock(return_value=False)
    load = Mock(side_effect=AssertionError("unconfirmed profile was read"))
    monkeypatch.setattr(terminal.moved_profile, "offer", offer)
    monkeypatch.setattr(console_preferences, "load", load)
    state, _ = run(["/exit"])
    assert choices(state) == (DEFAULT_MODELS["codex"], None, None)
    offer.assert_called_once_with(profile)
    load.assert_not_called()


@pytest.mark.parametrize("stdin_tty,stdout_tty", [(True, True), (True, False), (False, True), (False, False)])
def test_tty_read_loop_waits_for_a_busy_profile_only_when_interactive(
        line_terminal, monkeypatch, stdin_tty, stdout_tty):
    from anaconda_harness import locking

    _, run = line_terminal
    observed = []
    monkeypatch.setattr(cli, "_attended", lambda: False)  # stderr can be redirected independently.

    def ask(state, question, **kwargs):
        observed.append(locking._PATIENT.get())

    run(["/ask Explain this.", "/exit"], ask=ask, stdin_tty=stdin_tty, stdout_tty=stdout_tty)
    assert observed == [stdin_tty and stdout_tty]
    assert not locking._PATIENT.get()


def test_tty_line_picker_is_printed_and_its_choice_is_saved(line_terminal):
    profile, run = line_terminal
    number = str(tuple(SKILLS).index("code-review") + 1)
    state, output = run(["/skill", number, "/exit"])
    assert "Type a number and press Enter" in output and "/code-review" in output
    assert state.skill == "code-review"
    assert console_preferences.load(profile, "codex") == {"skill": "code-review"}


@pytest.mark.parametrize("stdin_tty,stdout_tty", [(False, True), (True, False), (False, False)])
def test_redirected_streams_neither_restore_nor_replace_choices(line_terminal, stdin_tty, stdout_tty):
    profile, run = line_terminal
    seed_choices(profile)
    stream_options = {"stdin_tty": stdin_tty, "stdout_tty": stdout_tty}

    initial, _ = run(["/exit"], **stream_options)
    assert choices(initial) == (DEFAULT_MODELS["codex"], None, None)
    changed, _ = run(["/model other-model", "/effort low", "/skill context-builder", "/exit"], **stream_options)
    assert choices(changed) == ("other-model", "low", "context-builder")
    assert console_preferences.load(profile, "codex") == SAVED


@pytest.mark.parametrize("options,expected", [
    (("--model", "test-model"), ("test-model", "high", "code-review")),
    (("--model", "other-model"), ("other-model", None, "code-review")),
    (("--effort", "low"), ("test-model", "low", "code-review")),
    (("--skill", "context-builder"), ("test-model", "high", "context-builder")),
    (("--model", "other-model", "--effort", "low", "--skill", "context-builder"),
     ("other-model", "low", "context-builder")),
])
def test_explicit_startup_options_override_saved_choices_only_for_the_session(line_terminal, options, expected):
    profile, run = line_terminal
    seed_choices(profile)
    state, _ = run(["/exit"], options=options)
    assert choices(state) == expected
    assert console_preferences.load(profile, "codex") == SAVED


@pytest.mark.parametrize("command,expected", [
    (("model", "other-model"), ("other-model", None, None)),
    (("effort", "low"), (DEFAULT_MODELS["codex"], "low", None)),
    (("skill", "context-builder"), (DEFAULT_MODELS["codex"], None, "context-builder")),
])
def test_one_shot_commands_do_not_use_or_change_saved_choices(line_terminal, command, expected):
    profile, run = line_terminal
    seed_choices(profile)
    state, _ = run(command=command)
    assert state.one_shot
    assert choices(state) == expected
    assert console_preferences.load(profile, "codex") == SAVED


def test_tty_initial_prompt_discloses_recovered_effort_before_sending(line_terminal, monkeypatch):
    profile, run = line_terminal
    console_preferences.save_model(profile, "codex", "gpt-6.3-astra", "persistent")
    console_preferences.save_skill(profile, "codex", "code-review")
    sent = []
    monkeypatch.setattr(terminal, "repository_root", lambda *_: None)
    monkeypatch.setattr(terminal, "repository_state", lambda *_: None)

    def ask(state, question, **kwargs):
        sent.append((question, choices(state), sys.stdout.getvalue()))

    _, output = run(["/exit"], options=("--prompt", "Explain the total."), ask=ask)
    (question, selected, before), = sent
    assert question == "Explain the total."
    assert selected == ("gpt-6.3-astra", "persistent", "code-review")
    assert "persistent" in before and "24 hours" in before and "code-review" in before
    assert output.count("24 hours") == 1


def test_tty_provider_switch_keeps_temporary_overrides_separate(line_terminal):
    profile, run = line_terminal
    seed_choices(profile)
    console_preferences.save_model(profile, "claude-code", "claude-example", None)
    console_preferences.save_skill(profile, "claude-code", "context-builder")
    state, output = run(["/provider claude-code", "/provider codex", "/exit"], options=("--effort", "low"))
    assert "claude-example" in output and "context-builder" in output
    assert choices(state) == ("test-model", "low", "code-review")
    assert console_preferences.load(profile, "codex") == SAVED
    assert console_preferences.load(profile, "claude-code") == {
        "model": "claude-example", "effort": None, "skill": "context-builder",
    }
