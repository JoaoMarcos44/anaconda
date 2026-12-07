"""Render untrusted text in a terminal."""
import unicodedata


def safe_text(value: object, *, keep_newlines: bool = False) -> str:
    result = []
    for char in str(value):
        code = ord(char)
        if keep_newlines and char == "\n":
            result.append(char)
        elif code < 32 or 127 <= code < 160 or unicodedata.category(char) in {"Cf", "Cs"}:
            result.append(f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}")
        else:
            result.append(char)
    return "".join(result)
