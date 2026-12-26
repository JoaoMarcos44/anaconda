"""Keys typed during a wait, and consent given before its question, on a real POSIX terminal."""
import os
import select
import subprocess
import sys
import textwrap
import time

import pytest

termios = pytest.importorskip("termios")

_SETUP = """
import sys, termios, time
sys.path.insert(0, {root!r})
from anaconda_harness import console_ui, motion, theme
def echo():
    return bool(termios.tcgetattr(0)[3] & termios.ECHO)
"""


def _session(body, steps, *, seconds=20):
    """Run ``body`` on a pseudo-terminal. ``steps`` are ``(text to wait for, keys to send)``; returns the raw output."""
    import fcntl
    import struct

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = _SETUP.format(root=root) + textwrap.dedent(body)
    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    environment = {key: value for key, value in os.environ.items() if key not in {"CI", "NO_COLOR", "TERM", "COLUMNS", "LINES"}}
    environment |= {"TERM": "xterm-256color", "PYTHONUTF8": "1", "ANACONDA_LANG": "en"}

    def own_terminal():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    process = subprocess.Popen([sys.executable, "-c", code], stdin=slave, stdout=slave, stderr=slave, env=environment,
                               preexec_fn=own_terminal)
    os.close(slave)
    output, deadline, steps = b"", time.monotonic() + seconds, list(steps)
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    data = os.read(master, 65536)
                except OSError:  # the child closed the terminal
                    break
                if not data:
                    break
                output += data
                if b"\x1b[6n" in data:
                    os.write(master, b"\x1b[1;1R")
            elif process.poll() is not None:
                break
            while steps and steps[0][0].encode() in output:
                os.write(master, steps.pop(0)[1].encode())
        assert not steps, output.decode(errors="replace")
        process.wait(timeout=10)
        return output.decode(errors="replace")
    finally:
        process.kill()
        process.wait()
        os.close(master)


@pytest.mark.parametrize("encoding", ["ascii", "cp1252", "cp850"])
def test_plain_tty_keeps_its_code_page_and_displays_unrepresentable_paths(tmp_path, encoding):
    from anaconda_harness.experiment_data import fixture_repository
    repo = tmp_path / "repo"
    fixture_repository(repo, {"测试.py": "x = 1\n"}, "terminal")
    output = _session(f"""
        import os
        from anaconda_harness import launcher
        os.chdir({str(repo)!r})
        os.environ["TERM"] = "dumb"
        os.environ["PYTHONIOENCODING"] = {encoding!r}
        sys.stdout.reconfigure(encoding={encoding!r}, errors="strict")
        sys.argv = ["anaconda", "--console"]
        status = launcher.main()
        print("CLOSED", status, sys.stdout.encoding)
    """, [("anaconda> ", "/index\r/exit\r")])
    assert f"CLOSED 0 {encoding}" in output and "codec can't encode" not in output
    assert r"\u6d4b\u8bd5.py" in output


def test_keys_typed_while_waiting_stay_out_of_the_status_line_and_reach_the_next_prompt():
    output = _session("""
        before = echo()
        with motion.Waiting("Reading", delay=0) as waiting:
            hidden = not echo()
            time.sleep(1.5)
            with waiting.paused():
                shown = echo()
            again = not echo()
        print("STATE", before, hidden, shown, again, echo(), flush=True)
        print("NEXT", input().upper(), flush=True)
    """, [("Reading", "typed ahead\r")])
    assert "STATE True True True True True" in output
    assert "typed ahead" not in output.split("STATE")[0]
    assert "NEXT TYPED AHEAD" in output


def test_the_terminal_shows_keys_again_after_an_interruption():
    output = _session("""
        try:
            with motion.Waiting("Reading", delay=0):
                time.sleep(10)
        except KeyboardInterrupt:
            print("STATE", echo(), flush=True)
    """, [("Reading", "\x03")])
    assert "STATE True" in output
    assert "^C" not in output  # it would wrap the status line and leave it on screen


def test_a_consent_typed_before_its_question_does_not_count():
    output = _session("""
        console = console_ui.interactive_console({"/help": ""})
        with console_ui.active(console):
            with motion.Waiting("Reading", delay=0) as waiting:
                time.sleep(1.5)
                with waiting.paused():
                    answer = console_ui.ask("Type yes to send: ")
        print("ANSWER", repr(answer), flush=True)
    """, [("Reading", "yes\r"), ("to send: ", "no\r")])
    assert "ANSWER 'no'" in output


@pytest.mark.parametrize("interrupt", [False, True])
def test_hidden_input_keeps_echo_off_until_the_remaining_paste_has_been_discarded(interrupt):
    output = _session(f"""
        import getpass, select
        from anaconda_harness import private_prompt
        original = getpass.getpass
        def finish(prompt):
            value = original(prompt)
            print("SECOND_CHUNK", flush=True)
            assert select.select([0], [], [], 5)[0]
            if {interrupt!r}:
                raise KeyboardInterrupt()
            return value
        getpass.getpass = finish
        try:
            value = private_prompt.read_hidden()
            assert value == "first-marker"
        except KeyboardInterrupt:
            assert {interrupt!r}
        print("RESTORED", echo(), flush=True)
        print("CONFIRM", input("NEXT_RESPONSE "), flush=True)
    """, [("Hidden question (one line): ", "first-marker\r"),
          ("SECOND_CHUNK", "queued-marker\r"), ("NEXT_RESPONSE ", "no\r")])
    assert "first-marker" not in output and "queued-marker" not in output
    assert "RESTORED True" in output and "CONFIRM no" in output


def test_a_line_pasted_with_the_private_command_is_never_replayed(tmp_path):
    output = _session(f"""
        from pathlib import Path
        from anaconda_harness import private_prompt, prompt_privacy, terminal
        root = Path({str(tmp_path)!r})
        state = terminal.Session(repo=root, data_dir=root)
        terminal.client_present = lambda _: True
        console = console_ui.interactive_console({{"/help": "", "/private": ""}})
        with console_ui.active(console):
            assert console.read("repo", ".", "model") == "/private"
            try:
                private_prompt.ask(state, authorized=False)
            except prompt_privacy.SensitivePrompt:
                print("NEW_PROMPT", flush=True)
            line = console.read("repo", ".", "model")
        print("RECOVERED", line == "/help", echo(), flush=True)
    """, [("\x1b[?2004h", "/private\r/ask queued-marker\r"),
          ("Hidden question (one line): ", "senha=hidden-marker\r"), ("NEW_PROMPT", "/help\r")])
    assert "RECOVERED True True" in output
    assert "queued-marker" not in output and "hidden-marker" not in output
    assert not list(tmp_path.iterdir())


def test_a_wait_without_a_terminal_changes_nothing(monkeypatch):
    from anaconda_harness import motion

    monkeypatch.setattr(sys, "stdin", None)
    motion._hide_typed_keys()
    assert motion._terminal_keys is None
    motion._show_typed_keys()
