"""`/copiar` puts the answer, or one code block of it, in the clipboard or in a file."""
import base64
import ctypes
import io
import sys

import pytest

from anaconda_harness import clipboard, terminal
from anaconda_harness.chat_context import _GUIDE
from anaconda_harness.commands import parse_command

ANSWER = "Troque:\n\n```go\nfunc A() {\n\treturn 1\n}\n```\n\ne depois:\n\n```\nx\x1b[31m\u202e = 2\n```\n"


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    session = terminal.Session(repo=tmp_path, data_dir=tmp_path / "p")
    session.last_answer = ANSWER
    return session


@pytest.fixture
def copied(monkeypatch):
    texts = []
    monkeypatch.setattr(clipboard, "copy", lambda text: texts.append(text) or True)
    return texts


def test_the_answer_or_one_code_block(session, copied, capsys):
    for line in ("/copiar", "/copiar 1", "/copy 2", "/copiar  1 "):
        session.execute(line)
    assert copied == [clipboard.clean(ANSWER), "func A() {\n\treturn 1\n}\n", "x[31m = 2\n", "func A() {\n\treturn 1\n}\n"]
    out = capsys.readouterr().out
    assert "Answer copied to the clipboard: 13 lines." in out and "Code block 1 copied to the clipboard: 3 lines." in out and "Code block 2 copied to the clipboard: 1 line." in out


@pytest.mark.parametrize("line, message", [("/copiar 3", "has 2 code blocks"), ("/copiar 0", "has 2 code blocks"), ("/copiar 99999999999999", "has 2 code blocks"), ("/copiar código", "has 2 code blocks")])
def test_a_number_that_the_answer_does_not_have(session, copied, line, message):
    with pytest.raises(ValueError, match=message):
        session.execute(line)
    assert not copied


@pytest.mark.parametrize("selector", ["11", "#11", "0000011", "#0000011", "0" * 5000 + "11"])
def test_copy_uses_the_entire_displayed_block_number(session, copied, tmp_path, selector, capsys):
    session.last_answer = "".join(f"```python\nvalue = {n}\n```\n" for n in range(1, 12))
    session.execute(f"/copy {selector}")
    assert copied == ["value = 11\n"] and "Code block 11" in capsys.readouterr().out
    session.execute(f"/copy {selector} result.py")
    assert (tmp_path / "result.py").read_bytes() == b"value = 11\n"
    assert [item.name for item in tmp_path.iterdir()] == ["result.py"]


@pytest.mark.parametrize("selector", ["#0", "#3", "0000019", "-1", "+2", "２", "#２", "9" * 5000])
def test_invalid_block_selectors_never_copy_another_block_or_create_a_file(session, copied, tmp_path, selector):
    for suffix in ("", " result.py"):
        with pytest.raises(ValueError, match="has 2 code blocks"):
            session.execute(f"/copy {selector}{suffix}")
    assert not copied and not list(tmp_path.iterdir())


def test_a_file_path_can_still_start_with_a_hash_or_a_number(session, copied, tmp_path):
    for filename in ("#2.md", "2.md", "./#2"):
        session.execute(f"/copy {filename}")
        assert (tmp_path / filename).read_text(encoding="utf-8") == clipboard.clean(ANSWER)
    assert not copied


def test_copying_a_quoted_block_strips_only_its_markdown_margin(session, copied):
    session.last_answer = "> ~~~sh\n> printf 'done'\n> > output.txt\n> ~~~\n~~~ts\nconst x = 1\n~~~"
    session.execute("/copy 1")
    session.execute("/copy 2")
    assert copied == ["printf 'done'\n> output.txt\n", "const x = 1\n"]


def test_the_only_block_needs_no_number(session, copied):
    session.last_answer = "a\n```\nb\n```"
    session.execute("/copiar código")
    assert copied == ["b\n"]
    session.last_answer = "sem nada"
    with pytest.raises(ValueError, match="no code block"):
        session.execute("/copiar 1")


def test_a_file_instead_of_the_clipboard(session, tmp_path, copied, capsys):
    session.execute("/copiar 1 a.go")
    session.execute('/copiar "minha resposta.md"')
    assert (tmp_path / "a.go").read_bytes() == b"func A() {\n\treturn 1\n}\n" and (tmp_path / "minha resposta.md").read_text(encoding="utf-8") == clipboard.clean(ANSWER)
    assert not copied and f"Saved: {tmp_path / 'a.go'}" in capsys.readouterr().out
    with pytest.raises(ValueError, match="escreva: aplique o código 2 em a.go|type: apply code 2 to a.go"):
        session.execute("/copiar 2 a.go")
    assert "func A" in (tmp_path / "a.go").read_text(encoding="utf-8")


def test_the_diff_of_a_patch(session, copied, tmp_path, capsys):
    from anaconda_harness import ledger
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\r\n+x = 2\r\n"
    with pytest.raises(ValueError, match="no patch in the local history"):
        session.execute("/copiar patch")
    old, new = (ledger.record_patch(session.data_dir, commit_base="a" * 40, request_sha256="b" * 64, files=["a.py"]) for _ in range(2))
    ledger.transition_patch(session.data_dir, old, "VALIDADO", outcomes={"diff": "velho\n"})
    ledger.transition_patch(session.data_dir, new, "VALIDADO", outcomes={"diff": diff})
    for line in ("/copiar patch", f"/copiar patch {new[6:14]}", f"/copiar {new}"):
        session.execute(line)
    assert copied == [diff.replace("\r\n", "\n")] * 3 and f"Patch {new[6:14]} copied to the clipboard: 6 lines." in capsys.readouterr().out
    session.execute(f"/copiar patch {old[6:14]}")
    assert copied[-1] == "velho\n"
    session.execute("/copiar patch correcao.diff")
    assert (tmp_path / "correcao.diff").read_bytes() == diff.encode()  # with the line endings that Git needs


def test_a_patch_without_a_diff(session, copied):
    from anaconda_harness import ledger
    pid = ledger.record_patch(session.data_dir, commit_base="a" * 40, request_sha256="b" * 64, files=["a.py"])
    with pytest.raises(ValueError, match="does not contain a diff"):
        session.execute(f"/copiar patch {pid[6:14]}")


def test_nothing_to_copy(session, copied):
    session.execute("/limpar")
    with pytest.raises(ValueError, match="no answer to copy"):
        session.execute("/copiar")


def test_a_clipboard_that_does_not_answer_points_to_a_file(session, monkeypatch):
    monkeypatch.setattr(clipboard, "copy", lambda _text: False)
    with pytest.raises(ValueError, match="/copy N FILE"):
        session.execute("/copiar 1")


def test_the_word_also_opens_a_question():
    assert parse_command("/copiar 2") == ("/copiar", "2") and parse_command("copiar 2") == ("/copiar", "2") and parse_command("copiar") == ("/copiar", "")
    for text in ("copiar a função total para outro arquivo", "copy the function to a new file", "copie o código"):
        assert parse_command(text) is None


def test_the_command_costs_only_its_name_in_the_prompt():
    assert "/copy" in _GUIDE.splitlines()[-1].split() and "/copiar" not in _GUIDE


def test_controls_never_reach_the_clipboard():
    assert clipboard.clean("a\r\nb\rc\x1b]0;t\x07\x00\x9b\u202e\u2066\ufeff\td é 日本 👩‍💻\n") == "a\nb\nc]0;t\td é 日本 👩‍💻\n"


# ------------------------------------------------------------------------------------------------------------------ the system

@pytest.mark.parametrize("environment, program, encoding", [({"WAYLAND_DISPLAY": "w"}, "wl-copy", "utf-8"), ({"DISPLAY": ":0"}, "xclip", "utf-8"), ({"WSL_DISTRO_NAME": "Ubuntu"}, "clip.exe", "utf-16-le")])
def test_the_program_of_the_desktop(tmp_path, monkeypatch, environment, program, encoding):
    for name in ("WAYLAND_DISPLAY", "DISPLAY", "WSL_DISTRO_NAME", "TERM_PROGRAM"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "platform", "linux")
    calls = []
    executable = str(tmp_path / program)
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: executable if name == program else None)
    monkeypatch.setattr(clipboard.subprocess, "run", lambda command, **options: calls.append((command[0], options["input"])) or type("Done", (), {"returncode": 0})())
    assert clipboard.copy("é\n") and calls == [(executable, ("é\r\n" if program == "clip.exe" else "é\n").encode(encoding))]


def test_a_terminal_that_accepts_the_text(monkeypatch):
    class Screen(io.StringIO):
        def isatty(self):
            return True
    for name in ("WAYLAND_DISPLAY", "DISPLAY", "WSL_DISTRO_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("TERM_PROGRAM", "WezTerm")
    screen = Screen()
    assert clipboard.copy("olá", screen) and base64.b64decode(screen.getvalue()[len("\x1b]52;c;"):-1]).decode() == "olá"
    assert not clipboard.copy("a" * 100_000, screen) and not clipboard.copy("a", io.StringIO())
    monkeypatch.setenv("TERM_PROGRAM", "outro")
    monkeypatch.setenv("TERM", "xterm-256color")
    assert not clipboard.copy("a", Screen())


class Library:
    """The functions of Windows that `_windows` calls, over memory of this process."""

    def __init__(self, **answers):
        self.calls, self.answers, self.memory, self.busy = [], answers, None, answers.get("busy", 0)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def function(*arguments):
            self.calls.append(name)
            if name == "OpenClipboard" and self.busy:
                self.busy -= 1
                return 0
            if name == "GlobalAlloc":
                self.memory = ctypes.create_string_buffer(arguments[1])
                return 7
            if name == "GlobalLock":
                return ctypes.addressof(self.memory)
            return self.answers.get(name, 1)
        setattr(self, name, function)
        return function


@pytest.mark.parametrize("answers, done", [({}, True), ({"busy": 3}, True), ({"SetClipboardData": 0}, False), ({"CreateWindowExW": 0}, False)])
def test_windows_gets_the_text_as_unicode(monkeypatch, answers, done):
    library = Library(**answers)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: library, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert clipboard.copy("ação\n\tfim 👍") is done
    if "CreateWindowExW" not in answers:
        assert library.memory.raw == "ação\r\n\tfim 👍".encode("utf-16-le") + b"\0\0"
        assert library.calls[-2:] == ["CloseClipboard", "DestroyWindow"] and ("GlobalFree" in library.calls) is not done
        assert library.calls.index("EmptyClipboard") < library.calls.index("SetClipboardData")


def test_a_clipboard_that_stays_busy(monkeypatch):
    library = Library(busy=10_000)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: library, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert not clipboard.copy("a") and "EmptyClipboard" not in library.calls and library.calls[-1] == "DestroyWindow"


def test_a_text_that_is_too_large():
    assert not clipboard.copy("a" * (clipboard.MAX_TEXT + 1))


@pytest.mark.parametrize("action", ["copy", "save", "show", "apply"])
@pytest.mark.parametrize("side", ["+", "-"])
def test_a_preexisting_diff_is_checked_again_before_reuse(session, tmp_path, capsys, copied, action, side):
    from hashlib import sha256
    from uuid import uuid4
    from anaconda_harness import implementation, ledger, ledger_patches, patch_prompt

    marker = uuid4().hex
    lines = [prefix + ('senha = "' + marker + '"' if prefix == side else 'senha = os.getenv("PIN")') for prefix in "-+"]
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n" + "\n".join(lines) + "\n"
    pid = ledger.record_patch(session.data_dir, commit_base="a" * 40, request_sha256="b" * 64,
                              diff_sha256=sha256(diff.encode()).hexdigest(), files=["a.py"])
    # The public writer now refuses this diff. Build a sealed receipt in the historical
    # on-disk format so this test still starts with the raw value in the profile.
    legacy = ledger.transition_patch(session.data_dir, pid, "VALIDADO")
    store = ledger_patches._store(session.data_dir)
    with store.connect() as conn, store.transaction(conn):
        ledger_patches._save_patch(conn, {**legacy, "desfechos": {"diff": diff}}, new=False)
    stored = ledger.patch_record(session.data_dir, pid)
    assert ledger.verify_patch(stored)["status"] == "verified"
    assert stored["desfechos"]["diff"] == diff and marker in stored["desfechos"]["diff"]
    with pytest.raises(patch_prompt.SensitivePatch) as error:
        if action == "apply":
            implementation.validated_diff(session.data_dir, pid)
        else:
            session.execute({"copy": "/copy patch", "save": "/copiar patch secret.diff", "show": "/patches " + pid}[action])
    captured = capsys.readouterr()
    assert marker not in str(error.value) + captured.out + captured.err
    assert not copied
    assert not (tmp_path / "secret.diff").exists()
    assert ledger.patch_record(session.data_dir, pid)["estado"] == "VALIDADO"
