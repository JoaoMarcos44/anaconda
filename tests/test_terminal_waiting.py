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
                keys = steps.pop(0)[1]
                os.write(master, keys.encode() if isinstance(keys, str) else keys)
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
        import select
        from anaconda_harness import private_prompt
        original = private_prompt._read_posix
        def finish(fd, prompt):
            value = original(fd, prompt)
            print("SECOND_CHUNK", flush=True)
            assert select.select([0], [], [], 5)[0]
            if {interrupt!r}:
                raise KeyboardInterrupt()
            return value
        private_prompt._read_posix = finish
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


@pytest.mark.parametrize(("mode", "keys", "status"), [
    ("normal", b"\x04", 1),
    ("normal", b"draft-marker\x04\x04", 1),
    ("normal", b"draft-marker\xf0\x9f\x04\x04", 1),
    ("normal", b"draft-marker\x03", 130),
    ("no-signals", b"draft-marker\x03\r", 130),
    ("custom-interrupt", b"draft-marker\x03\r", 130),
    ("muted", "Como revisar ação 🐍 [privado]draft-marker[/privado]?\r", 0),
    pytest.param("limit", "á" * 2047 + "\r", 0, id="4094-utf8-bytes"),
    pytest.param("overflow", "á" * 2047 + "x\r", 1, id="4095-ambiguous-bytes"),
    pytest.param("overflow", "Q" * 5000 + "\r", 1, id="5000-pasted-bytes"),
])
def test_private_requires_enter_even_with_prior_authorization(tmp_path, mode, keys, status):
    output = _session(f"""
        import json
        from anaconda_harness import cli, i18n, providers, terminal
        attrs = termios.tcgetattr(0)
        if {mode!r} == "no-signals":
            attrs[3] &= ~termios.ISIG
        elif {mode!r} == "custom-interrupt":
            attrs[6][termios.VINTR] = b"\\x1d"
        elif {mode!r} == "muted":
            attrs[3] = (attrs[3] & ~termios.ECHO) | termios.ECHONL
        termios.tcsetattr(0, termios.TCSANOW, attrs)
        before = termios.tcgetattr(0)
        sent = []
        def complete(wire, *args, **kwargs):
            sent.append(json.loads(wire.splitlines()[-1])["content"])
            return "OK", None
        terminal.client_present = lambda _: True
        providers.codex.complete = complete
        i18n.choose("pt")
        result = cli.main(["privado", "--authorized", "--ledger-dir", {str(tmp_path)!r}])
        expected = ["Como revisar ação 🐍 <redacted>?"] if {status} == 0 else []
        if {mode!r} == "limit":
            expected = ["á" * 2047]
        print("RESULT", result, sent == expected, termios.tcgetattr(0) == before, flush=True)
        print("PUBLIC", input("NEXT_PUBLIC ") == "/help", flush=True)
    """, [("Pergunta oculta (uma linha): ", keys), ("NEXT_PUBLIC ", "/help\r")])
    assert "draft-marker" not in output and "Como revisar" not in output and "áá" not in output and "QQQ" not in output
    assert f"RESULT {status} True True" in output
    assert "PUBLIC True" in output
    if status:
        assert not list(tmp_path.iterdir())
    if mode == "overflow":
        assert "4094 bytes UTF-8" in output and "Encurte a pergunta" in output


@pytest.mark.parametrize(("reply", "status"), [
    ("\x03", 130), ("\x04", 1), ("yes\x04", 1), ("sim\x04", 1),
    ("yes\x04\x04", 1), ("sim\x04\x04", 1), ("no\r", 1), ("yes\r", 0),
    ("no\r/exit\r", 1), ("yes\r/exit\r", 0),
])
def test_private_consent_accepts_only_the_fresh_answer_and_preserves_next_commands(tmp_path, reply, status):
    output = _session(f"""
        import json
        from anaconda_harness import cli, providers, terminal
        before = termios.tcgetattr(0)
        sent = []
        def complete(wire, *args, **kwargs):
            sent.append(json.loads(wire.splitlines()[-1])["content"])
            return "Done.", None
        providers.codex.complete = complete
        terminal.client_present = lambda _: True
        result = cli.main(["private", "--ledger-dir", {str(tmp_path)!r}])
        expected = ["How to review opção 🐍 <redacted>?"] if {status} == 0 else []
        print("RESULT", result, sent == expected, termios.tcgetattr(0) == before, flush=True)
        first = input("PUBLIC_FIRST ")
        second = input("PUBLIC_SECOND ")
        print("READS", first == "/help", second == "/status", flush=True)
    """, [("Hidden question (one line): ", "How to review opção 🐍 [private]sample-inside[/private]?\ryes\rqueued-inside"),
          ("Type yes to send (Enter cancels): ", reply), ("PUBLIC_FIRST ", "/help\r"), ("PUBLIC_SECOND ", "/status\r")])
    assert all(term not in output for term in ("sample-inside", "queued-inside", "How to review"))
    assert f"RESULT {status} True True" in output and "READS True True" in output
    if status:
        assert not list(tmp_path.iterdir())


def test_plain_script_keeps_its_final_line_without_a_newline(monkeypatch):
    import io
    from anaconda_harness import prompt_privacy
    monkeypatch.setattr(sys, "stdin", io.StringIO("first\nlast"))
    assert prompt_privacy.read_line("") == "first"
    assert prompt_privacy.read_line("") == "last"
    with pytest.raises(EOFError):
        prompt_privacy.read_line("")
