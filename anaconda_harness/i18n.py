"""Interface language: which one to use, and the Portuguese catalogue for messages written in English.

The code keeps one source text per message. ``tr`` picks what people read, at the last step before the terminal, so
JSON output, exported reports, stored records, prompts and exception texts never change with the language.

The language comes from ``/idioma`` (this session), ``ANACONDA_LANG`` (``pt``, ``en`` or ``auto``) or the system, in this
order. Portuguese systems get Portuguese. Any other language keeps the source texts. The model is a separate matter: it
answers in the language of the question (see ``chat_context``).

Catalogue (``ui_pt.json``): source text to translation. In the source, ``{}`` is any text and ``{#}`` a number; ``{0}``,
``{1}``... in the translation reuse them, translated too when the catalogue has them. A lone lowercase word is never an
entry, because ``source`` can be somebody's folder: write ``{#} sources`` or the label with its value, ``Scope: root``.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys

ENVIRONMENT = "ANACONDA_LANG"
LANGUAGES = ("pt", "en")
CHOICES = (*LANGUAGES, "auto")
# English names, for the model's instructions when a request has no question to take the language from.
_NAMES = {
    "ar": "Arabic", "ca": "Catalan", "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek", "es": "Spanish",
    "fi": "Finnish", "fr": "French", "gl": "Galician", "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian",
    "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean", "nb": "Norwegian", "nl": "Dutch",
    "pl": "Polish", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "sv": "Swedish", "tr": "Turkish",
    "uk": "Ukrainian", "vi": "Vietnamese", "zh": "Chinese",
}
_MAX_TEXT = 2000  # longer texts are answers, code or test output, never a message of ours
_MAX_DEPTH = 3
_GROUPED = re.compile(r"\d{1,3}(?:,\d{3})+")
_NUMBER = re.compile(r"\d[\d.,]*")
_HOLE = re.compile(r"\{#?\}")
_choice = ""


def _windows_language() -> str:
    try:
        import ctypes
        import locale
        return locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
    except (AttributeError, ImportError, OSError):
        return ""


def _code(value: str) -> str:
    """``pt`` for ``pt_BR.UTF-8``, ``pt-PT`` or ``pt``; empty for ``C`` and ``POSIX``."""
    code = re.split(r"[_.@:-]", value.strip(), maxsplit=1)[0].casefold()
    return "" if code in {"c", "posix"} else code


def system_language() -> str:
    """ISO code of the system language, or empty when the system does not say."""
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):  # POSIX precedence: the first one set decides
        if value := os.environ.get(name, ""):
            return _code(value)
    return _code(_windows_language()) if sys.platform == "win32" else ""


def _chosen() -> str:
    if _choice:
        return "" if _choice == "auto" else _choice
    code = _code(os.environ.get(ENVIRONMENT, ""))
    return code if code in LANGUAGES else ""


def language() -> str:
    """The interface language: ``pt`` or ``en``."""
    return _chosen() or ("pt" if system_language() == "pt" else "en")


def reply_language() -> str:
    """English name of the language for texts that the model writes without a question to follow."""
    return _NAMES.get(_chosen() or system_language(), "English")


def choose(value: str) -> None:
    """Set the language of this session."""
    global _choice
    if value not in CHOICES:
        raise ValueError("Use /idioma [pt|en|auto].")
    _choice = value


@contextmanager
def using(value: str):
    """Show one screen in another language, such as ``/ajuda english``."""
    global _choice
    previous, _choice = _choice, value
    try:
        yield
    finally:
        _choice = previous


class _Template:
    """A source text with holes. Matching runs left to right without backtracking, so a hostile path cannot slow it."""

    def __init__(self, source: str, target: str):
        self.pieces = tuple(_HOLE.split(source))
        self.numeric = tuple(hole == "{#}" for hole in _HOLE.findall(source))
        self.key = max(self.pieces, key=len)
        self.weight = sum(map(len, self.pieces))
        self.target = target

    def holes(self, text: str) -> list[str] | None:
        first, last = self.pieces[0], self.pieces[-1]
        if (self.key not in text or not text.startswith(first) or not text.endswith(last)
                or len(text) < len(first) + len(last)):
            return None
        position, end, found = len(first), len(text) - len(last), []
        for piece in self.pieces[1:-1]:
            index = text.find(piece, position, end)
            if index < 0:
                return None
            found.append(text[position:index])
            position = index + len(piece)
        found.append(text[position:end])
        fits = all(not number or _NUMBER.fullmatch(hole) for number, hole in zip(self.numeric, found))
        return found if fits else None


@lru_cache(maxsize=1)
def _catalogue() -> tuple[dict[str, str], tuple[_Template, ...]]:
    data = json.loads(Path(__file__).with_name("ui_pt.json").read_text(encoding="utf-8"))
    templates = [_Template(source, target) for source, target in data.items() if _HOLE.search(source)]
    # The template with more words of its own wins: "{} of {} UTF-8 bytes" before "{} UTF-8 bytes".
    templates.sort(key=lambda template: -template.weight)
    return {source: target for source, target in data.items() if not _HOLE.search(source)}, tuple(templates)


def _portuguese(text: str, depth: int) -> str:
    exact, templates = _catalogue()
    if text in exact:
        return exact[text]
    if depth and _GROUPED.fullmatch(text):
        return text.replace(",", ".")
    if depth >= _MAX_DEPTH:
        return text
    for template in templates:
        if (holes := template.holes(text)) is not None:
            return template.target.format(*(_portuguese(hole, depth + 1) for hole in holes))
    return text


def tr(text: object) -> str:
    """The message in the interface language. Text outside the catalogue comes back unchanged."""
    value = str(text)
    if not value or len(value) > _MAX_TEXT or language() != "pt":
        return value
    if value.startswith("/") and " " not in value:
        return value  # A path such as /test is data. Commands go through usage().
    shown = _portuguese(value, 0)
    if shown == value:
        shown = _syntax(value) or value
    if shown == value and value != (core := value.strip()) and core:  # indented lines share one entry
        start = value.index(core)
        shown = value[:start] + _portuguese(core, 0) + value[start + len(core):]
    return shown


_WORDS = {
    "unavailable": "indisponível", "default": "padrão", "error": "erro", "selects": "seleciona",
    "Patch": "Patch", "Preview": "Prévia", "Files": "Arquivos", "Read": "Ler", "Repos": "Repos", "RSI help": "Ajuda RSI",
}


def word(name: str) -> str:
    """A word of ours that would be too short for ``tr``, where only the caller knows that it is not data."""
    return _WORDS[name] if language() == "pt" else name


def tr_field(label: object, value: object) -> tuple[str, str]:
    """A label and its value. The pair comes first: a value such as ``off`` only has a meaning next to its label."""
    if language() != "pt":
        return str(label), str(value)
    pair = _catalogue()[0].get(f"{label}: {value}")
    if pair:
        name, _, shown = pair.partition(": ")
        return name, shown
    return tr(label), tr(value)


# ---------------------------------------------------------------- command syntax

_ARGUMENTS = {
    "--preview": "--previa", "--target": "--alvo", "--new-file": "--novo", "--tests": "--testes", "--repair": "--corrigir",
    "--language": "--linguagem", "--batch": "--lote",
    "TEXT": "TEXTO", "PATH": "CAMINHO", "REQUEST": "PEDIDO", "NAME": "NOME", "LINE": "LINHA", "LEVEL": "NÍVEL", "STATE": "ESTADO",
    "NOTE": "NOTA", "CLASS": "CLASSE", "FILE": "ARQUIVO", "JSON_FILE": "ARQUIVO_JSON", "COMMAND": "COMANDO", "ARGS": "ARGUMENTOS",
    "OPTIONS": "OPÇÕES", "AUDIT_ID": "ID_DA_ANÁLISE", "FINDING_ID": "ID_DO_ACHADO", "keys": "teclas",
}
_KEYWORDS = {"/budget": {"preview": "prever"}, "/clear": {"keep": "manter"}, "/lenses": {"coverage": "cobertura"},
             "/compact": {"preview": "previa", "keep": "manter"}, "/investigate": {"create": "criar", "details": "detalhes"},
             "/login": {"sign-in": "entrar", "device": "dispositivo"}}
_WORD = re.compile(r"(?:--)?[A-Za-z_][A-Za-z_-]*")
_USE = re.compile(r"Use ((?:/|anaconda )\S.*?)\.(?: See (\S.*?)\.)?")
_NO_ARGUMENTS = re.compile(r"((?:/|anaconda )\S+) takes no arguments\. See (\S.*?)\.")


def _syntax(text: str) -> str:
    """The errors that quote the syntax of any command, or empty."""
    if match := _USE.fullmatch(text):
        return f"Use {usage(match[1])}." + (f" Veja {usage(match[2])}." if match[2] else "")
    if match := _NO_ARGUMENTS.fullmatch(text):
        return f"{usage(match[1])} não recebe argumentos. Veja {usage(match[2])}."
    return ""


def usage(text: str) -> str:
    """A command and its arguments as people type them in the interface language."""
    if language() != "pt":
        return text
    from .commands import portuguese_name  # lazy: commands is heavier than this module
    head, separator, rest = text.partition(" ")
    shell = head == "anaconda" and bool(rest)
    if shell and (rest.startswith(("-", "[")) or rest.partition(" ")[0].isupper()):
        keywords = {}  # options or a placeholder, not a command
    elif shell or head.startswith("/"):
        if shell:
            head, separator, rest = rest.partition(" ")
        head = "/" + head.removeprefix("/")
        keywords = _KEYWORDS.get(head, {})
        if head == "/help" and rest and not rest.isupper():
            rest = "teclas" if rest == "keys" else portuguese_name("/" + rest)[1:]
        head = "anaconda " + portuguese_name(head)[1:] if shell else portuguese_name(head)
    else:
        return text
    words = {**_ARGUMENTS, **keywords}
    return head + separator + _WORD.sub(lambda match: words.get(match[0], match[0]), rest)
