"""A paste in the Windows console stays in one piece, whatever the size of the parts that the console gives."""
import random
import sys
import types

import pytest
from prompt_toolkit.key_binding import KeyPress
from prompt_toolkit.keys import Keys

from anaconda_harness import windows_input
from anaconda_harness.windows_input import PasteReader

ENTER = KeyPress(Keys.ControlM, "\r")


def keys_of(text):
    return [ENTER if char == "\n" else KeyPress(char, char) for char in text]


class Console:
    """Groups of keys, each one with the milliseconds since the one before it."""

    def __init__(self, *events):
        self.now, self.events = 0.0, []
        at = 0.0
        for gap, keys in events:
            at += gap
            self.events.append((at, keys if isinstance(keys, list) else keys_of(keys)))
        self.waits = 0

    def read(self):
        if self.events and self.events[0][0] <= self.now:
            return self.events.pop(0)[1]
        return []

    def wait(self, milliseconds):
        self.waits += 1
        if self.events and self.events[0][0] <= self.now + milliseconds:
            self.now = max(self.now, self.events[0][0])
            return True
        self.now += milliseconds
        return False

    def run(self):
        reader, found = PasteReader(self.read, self.wait, lambda: self.now / 1000), []
        while self.events:
            self.now = max(self.now, self.events[0][0])
            found += reader.keys()
        return [(key.key, key.data) if key.key == Keys.BracketedPaste else key.data for key in found]


def paste(text):
    return (Keys.BracketedPaste, text.replace("\n", "\r"))


def test_typed_keys_are_ordinary_and_enter_sends():
    assert Console((0, "o"), (90, "i"), (90, "\n")).run() == ["o", "i", "\r"]
    assert Console((0, "a"), (60, []), (60, "\n"), (70, [])).run() == ["a", "\r"]  # the release of a key comes without a letter


def test_an_enter_alone_waits_only_once():
    console = Console((0, "\n"))
    assert console.run() == ["\r"] and console.waits == 1


@pytest.mark.parametrize("size", [1, 2, 7, 1024])
@pytest.mark.parametrize("end", ["", "\n", "\n\n"])
def test_a_long_error_is_one_paste(size, end):
    text = "Traceback (most recent call last):\n" + '  File "C:\\loja\\a.py", line 3, in f\n' * 80 + "ValueError: x" + end
    parts = [text[start:start + size] for start in range(0, len(text), size)]
    found = Console(*[(3, part) for part in parts]).run()
    typed = [key for key in found if isinstance(key, str)]
    assert "\r" not in typed and "".join(key if isinstance(key, str) else key[1] for key in found) == text.replace("\n", "\r")
    assert len(typed) <= (34 if size == 1 else 0)  # until the first line break, letters that come one by one are typed ones


def test_random_parts_never_send_half_of_the_text():
    chance = random.Random(5)
    for _ in range(300):
        text = "".join(chance.choice("ab \n\n") for _ in range(chance.randint(20, 200)))
        parts, start = [], 0
        while start < len(text):
            size = chance.randint(1, 30)
            parts.append((chance.choice([0, 1, 5, 20]), text[start:start + size]))
            start += size
        if text[0] == "\n" or "\n" in parts[0][1] and len(set(parts[0][1])) == 1:
            continue
        found = Console((0, "xy"), *parts).run()
        assert "\r" not in [key for key in found if isinstance(key, str)], text


@pytest.mark.parametrize("size", [128, 1024, 4096, 16_384])
def test_single_line_paste_reaches_the_privacy_check_as_one_edit(size):
    text = "A" * (size - 1) + ' senha="illustration"'
    chunks = [(1, text[i:i + 1024]) for i in range(0, len(text), 1024)]
    assert Console(*chunks, (120, "\n")).run() == [paste(text), "\r"]


def test_a_text_batch_does_not_consume_control_keys_or_shortcuts():
    assert Console((0, "hi"), (160, "\n")).run() == ["h", "i", "\r"]
    text = "x" * 96
    for key in (KeyPress(Keys.ControlI, "\t"), KeyPress(Keys.ControlC, "\x03"),
                KeyPress(Keys.ControlX, "\x18"), KeyPress(Keys.Up, "\x1b[A")):
        assert Console((0, [*keys_of(text), key, *keys_of("abc")])).run() == [*text, key.data, "a", "b", "c"]


@pytest.mark.parametrize("line", [
    "senha\tvalor", "usuario\tsenha\nana\tvalor", "/read senha\tvalor", "CPF\tvalor",
])
def test_an_excel_paste_cannot_lose_its_label_to_tab_completion(line):
    tab = KeyPress(Keys.ControlI, "\t")
    keys = [tab if key.data == "\t" else key for key in keys_of(line)]
    split = keys.index(tab)
    for offset in (0, split, split + 1, len(keys)):
        parts = [(0, part) for part in (keys[:offset], keys[offset:]) if part]
        assert Console(*parts, (120, "\n")).run() == [paste(line), "\r"]


@pytest.mark.parametrize("line", [
    "senha\t<redacted>", "login\tpassword\nuser\t<redacted>", "id\tnome\n1\tAna", "name\tage\nPat\t40\n",
])
def test_a_pasted_table_preserves_its_separators_after_redaction(line):
    keys = [KeyPress(Keys.ControlI, "\t") if key.data == "\t" else key for key in keys_of(line)]
    assert Console((0, keys), (120, "\n")).run() == [paste(line), "\r"]


def test_tab_can_still_complete_a_command_or_path():
    tab = KeyPress(Keys.ControlI, "\t")
    for text in ("/hel", "/read src/", "/read token"):
        keys = [*keys_of(text), tab]
        assert Console((0, keys)).run() == [*text, "\t"]


def test_a_long_line_can_end_between_the_two_halves_of_a_character():
    text = "z" * 100
    first, last = KeyPress("\ud835", "\ud835"), KeyPress("\udde6", "\udde6")
    assert Console((0, [*keys_of(text), first]), (1, [last, *keys_of("enha")])).run() == [paste(text + "𝗦enha")]
    # After a gap the other half may arrive on its own. Keep both until the editor can join them.
    actual = Console((0, [*keys_of(text), first]), (120, [last, *keys_of("enha")])).run()
    assert "".join(actual) == text + "\ud835\udde6enha"


def test_the_keys_that_are_not_text_keep_their_place():
    control_c = KeyPress(Keys.ControlC, "\x03")
    assert Console((0, [*keys_of("a\nb"), control_c, *keys_of("c")])).run() == [paste("a\nb"), "\x03", paste("c")]
    assert Console((0, [KeyPress(Keys.Up, "\x1b[A")])).run() == ["\x1b[A"]


def test_the_two_halves_of_an_emoji_are_joined():
    halves = [KeyPress("\ud83d", "\ud83d")], [KeyPress("\ude00", "\ude00")]
    assert Console((0, "oi\n"), (1, halves[0]), (1, halves[1])).run() == [paste("oi\n😀")]
    assert Console((0, "oi\n"), (1, halves[0])).run() == [paste("oi\n\ufffd")]


def test_an_endless_paste_stops(monkeypatch):
    now = [0.0]

    def read():
        now[0] += 0.5
        return keys_of("a\n")
    keys = PasteReader(read, lambda ms: True, lambda: now[0]).keys()
    assert len(keys) == 1 and now[0] < 15


def test_the_input_of_the_console_uses_it(monkeypatch):
    """The modules of prompt_toolkit for Windows do not open elsewhere, so these stand for them."""
    parts = [keys_of("um erro\n"), keys_of("na linha 3\n")]
    source, loop = types.ModuleType("prompt_toolkit.input.win32"), types.ModuleType("prompt_toolkit.eventloop.win32")

    class ConsoleInputReader:
        def __init__(self, recognize_paste=True):
            self.recognize_paste, self.handle = recognize_paste, 7

        def read(self):
            return iter(parts.pop(0) if parts else [])

    class Base:
        def __init__(self):
            self.base = True

    class Win32Input(Base):
        def __init__(self):
            raise AssertionError("the reader of VT text must not open")

        def read_keys(self):
            return list(self.console_input_reader.read())

    source.ConsoleInputReader, source.Win32Input, source._Win32InputBase = ConsoleInputReader, Win32Input, Base
    loop.wait_for_handles = lambda handles, timeout: handles[0] if parts else None
    monkeypatch.setitem(sys.modules, "prompt_toolkit.input.win32", source)
    monkeypatch.setitem(sys.modules, "prompt_toolkit.eventloop.win32", loop)
    native = windows_input.native_input()
    assert not native._use_virtual_terminal_input and not native.console_input_reader.recognize_paste
    assert [(key.key, key.data) for key in native.read_keys()] == [paste("um erro\nna linha 3\n")]
