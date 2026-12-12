"""Render untrusted text in a terminal."""
import sys
import unicodedata


def safe_text(value: object, *, keep_newlines: bool = False) -> str:
    result = []
    for char in str(value):
        code = ord(char)
        if keep_newlines and char == "\n":
            result.append(char)
        elif code < 32 or 127 <= code < 160 or unicodedata.category(char) in {"Cf", "Cs", "Zl", "Zp"}:
            result.append(f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}")
        else:
            result.append(char)
    return "".join(result)


_GIT_ERRORS = {
    "Git command failed": "O Git não conseguiu ler o repositório. Confira se a pasta é um repositório Git com pelo "
                          "menos um commit (git log).",
    "Git operation timed out": "O Git demorou demais para responder. Tente de novo.",
}
_HISTORY_HINT = {True: " Use /historico.", False: " Use anaconda historico --repo CAMINHO para ver os IDs."}


def human_error(text: str, *, console: bool) -> str:
    """Presentation of an error message: Portuguese for Git's, and the next step where it was typed.

    The exception and its text stay as raised; only what people read changes.
    """
    text = _GIT_ERRORS.get(text, text)
    if text.startswith("ID de análise não encontrado: ") and text.endswith(".") and "Use " not in text:
        text += _HISTORY_HINT[console]
    return text


def activity(message: str) -> None:
    """Acknowledge slow commands on an interactive terminal without affecting JSON or pipes."""
    from . import motion  # lazy: motion imports theme, which imports this module
    if motion.announce(message):  # the snake on screen shows it on its own line, under its lock
        return
    if sys.stderr.isatty():
        print(safe_text(message), file=sys.stderr, flush=True)


def print_answer(answer: str) -> None:
    text = safe_text(answer, keep_newlines=True)
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding and not sys.stdout.isatty():
        text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    print(text)
