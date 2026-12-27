"""Printable terminal text stays cheap, control characters stay quoted."""
import unicodedata

import pytest

from anaconda_harness.display import safe_text


@pytest.mark.parametrize("line", [
    "src/" + "module/" * 10_000 + "main.py",
    ("A\u0301rvore \u65e5\u672c \U0001f680 " * 1_000).strip(),
    "  unchanged printable text  ",
], ids=["long-path", "unicode", "spaces"])
def test_printable_text_can_be_returned_without_a_second_copy(line):
    assert safe_text(line) is line
    assert safe_text(line, keep_newlines=True) is line


@pytest.mark.parametrize("keep", [False, True])
def test_escape_all_c0_c1_and_representative_nonprinting_unicode(keep):
    codes = (*range(32), *range(127, 160), 0xAD, 0x61C, 0x200D, 0x2028, 0x2029, 0x202E, 0x2067,
             0xD800, 0xDC00, 0xDFFF, 0xFEFF, 0xE0001)
    assert all(n < 160 or unicodedata.category(chr(n)) in {"Cf", "Cs", "Zl", "Zp"} for n in codes)
    source = "begin|" + "|".join(map(chr, codes)) + "|end"
    expected = "|".join("\n" if keep and n == 10 else f"\\u{n:04x}" if n < 65536 else f"\\U{n:08x}"
                        for n in codes)
    assert safe_text(source, keep_newlines=keep) == "begin|" + expected + "|end"


def test_nonprinting_characters_outside_the_existing_policy_are_preserved():
    value = "\u00a0\u3000\ue000\U000f0000"
    assert not value.isprintable()
    assert safe_text(value) == value


def test_convert_once_and_never_trust_an_override_of_isprintable():
    class Untrusted(str):
        def __str__(self):
            return self

        def isprintable(self):
            return True

    class Message:
        calls = 0

        def __str__(self):
            self.calls += 1
            return Untrusted("before\x1b[2Jafter")

    item = Message()
    assert safe_text(item) == r"before\u001b[2Jafter"
    assert item.calls == 1
