"""Interface language: which one to use, and the catalogues for messages written in the other one.

The code keeps one source text per message, in English or in Portuguese. ``tr`` picks what people read, at the last step
before the terminal, so JSON output, exported reports, stored records, prompts and exception texts never change with the
language.

The language comes from ``/language`` (this session), then ``ANACONDA_LANG`` (``pt``, ``en`` or ``auto``), and defaults to
English. Explicit ``auto`` follows the system: Portuguese systems get Portuguese and every other one gets English.
``ANACONDA_LANG=source`` shows the texts as written in the code: the tests use it. The model answers in the language of
the question (see ``chat_context``).

Catalogues (``ui_pt.json``, ``ui_en.json``): source text to translation. In the source, ``{}`` is any text and ``{#}`` a number; ``{0}``,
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

from . import shell_hints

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
_DECIMAL = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)\.\d+")  # in a numeric hole only: elsewhere it can be a version
_SWAPPED = str.maketrans(",.", ".,")
_NUMBER = re.compile(r"\d[\d.,]*")
_HOLE = re.compile(r"\{#?\}")
_SENTENCE = re.compile(r"(?<=[.?!]) (?=\S)")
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
        return _choice
    code = _code(os.environ.get(ENVIRONMENT, ""))
    return code if code in (*CHOICES, "source") else "en"


def language() -> str:
    """The interface language: ``pt`` or ``en`` (or ``source`` in the tests)."""
    chosen = _chosen()
    return ("pt" if system_language() == "pt" else "en") if chosen == "auto" else chosen


def reply_language() -> str:
    """English name of the language for texts that the model writes without a question to follow."""
    chosen = _chosen()
    return _NAMES.get(system_language() if chosen == "auto" else chosen, "English")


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


@lru_cache(maxsize=len(LANGUAGES))
def _catalogue(target: str) -> tuple[dict[str, str], tuple[_Template, ...]]:
    try:
        data = json.loads(Path(__file__).with_name(f"ui_{target}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):  # an incomplete install, or `anaconda update` replacing the files: use the source texts
        data = {}
    templates = [_Template(source, target) for source, target in data.items() if _HOLE.search(source)]
    # The template with more words of its own wins: "{} of {} UTF-8 bytes" before "{} UTF-8 bytes".
    templates.sort(key=lambda template: -template.weight)
    return {source: target for source, target in data.items() if not _HOLE.search(source)}, tuple(templates)


def _translated(text: str, target: str, depth: int = 0) -> str:
    exact, templates = _catalogue(target)
    if text in exact:
        return exact[text]
    if depth and target == "pt" and _GROUPED.fullmatch(text):
        return text.translate(_SWAPPED)
    if depth >= _MAX_DEPTH:
        return text
    for template in templates:
        if (holes := template.holes(text)) is not None:
            return template.target.format(*(hole.translate(_SWAPPED) if number and target == "pt" and _DECIMAL.fullmatch(hole) else _translated(hole, target, depth + 1)
                                            for number, hole in zip(template.numeric, holes)))
    return text


def _sentence(text: str, target: str) -> str:
    shown = _translated(text, target)
    if shown == text and "; " in text:  # a list of reasons
        shown = "; ".join(_translated(part, target) for part in text.split("; "))
    return shown


def tr(text: object) -> str:
    """The message in the interface language, with the commands as they are typed here. Other text comes back unchanged."""
    return shell_hints.shown(_in_language(text))


def _in_language(text: object) -> str:
    value, target = str(text), language()
    if not value or len(value) > _MAX_TEXT or target == "source":
        return value
    if value.startswith("/") and " " not in value:
        return value  # A path such as /test is data. Commands go through usage().
    core = value.strip()
    if not core:
        return value
    if target == "pt" and (match := _NO_ARGUMENTS.fullmatch(core)):  # a catalogue entry would keep the command in English
        return f"{usage(match[1])} não recebe argumentos. Veja {usage(match[2])}."
    if " See " in core and _USE.fullmatch(core):  # the general "Use {} {}." would keep the rest in English
        return _syntax(core, target)
    shown = _translated(value, target)
    if shown != value:
        return shown
    shown = _translated(core, target)  # indented lines share one entry
    if shown == core:
        shown = _syntax(core, target)
    if not shown:  # a message with a next step added to it
        shown = " ".join(_sentence(part, target) for part in _SENTENCE.split(core))
    start = value.index(core)
    return value[:start] + shown + value[start + len(core):]


def say(text: str, **options) -> None:
    """``print`` for a message of a command that has no console screen."""
    print(tr(text), **options)


# Words of ours that are too short for a catalogue entry, because they can also be somebody's file or folder.
_WORDS = {
    "available": {"pt": "disponível"}, "unavailable": {"pt": "indisponível"},
    "default": {"pt": "padrão"}, "pending": {"pt": "pendente"}, "error": {"pt": "erro"},
    "chamada perigosa": {"en": "dangerous call"}, "função envolvente": {"en": "wrapper function"},
    "proteção": {"en": "guard"}, "origem de dados": {"en": "data source"}, "suportada": {"en": "supported"}, "não suportada": {"en": "not supported"}, "conversa": {"en": "chat"},
    "auditoria": {"en": "review"}, "humano": {"en": "set by a person"}, "lente": {"en": "from a lens"},
    "complete": {"pt": "completar"}, "completar": {"en": "complete"}, "pasta": {"en": "folder"},
    "Pergunta para": {"en": "Question for"}, "Escolha": {"en": "Choose"},
    "Git on": {"pt": "com Git"}, "Git off": {"pt": "sem Git"},
    "selects": {"pt": "seleciona"}, "Preview": {"pt": "Prévia"}, "Files": {"pt": "Arquivos"},
    "Read": {"pt": "Ler"}, "RSI help": {"pt": "Ajuda RSI"}, "Patch": {}, "Repos": {},
    "indisponível": {"en": "not available"}, "sim": {"en": "yes"}, "não": {"en": "no"}, "nenhum": {"en": "none"},
    "nenhuma": {"en": "none"}, "geral": {"en": "general"}, "atual": {"en": "current"}, "desatualizado": {"en": "out of date"}, "raiz": {"en": "root"}, "achado": {"en": "finding"}, "achados": {"en": "findings"},
}


def word(name: str) -> str:
    """One of ``_WORDS`` in the interface language. Only the caller knows that it is not data."""
    return _WORDS[name].get(language(), name)


def shown_path(path: str) -> str:
    """Localize a withheld path only for display. Keep file and folder names literal."""
    from .privacy import display_path

    shown = display_path(path)
    return "[path hidden]" if shown != path and language() == "en" else shown


def tr_field(label: object, value: object) -> tuple[str, str]:
    """A label and its value. The pair comes first: a value such as ``off`` only has a meaning next to its label."""
    target = language()
    if target == "source":
        return str(label), str(value)
    pair = _catalogue(target)[0].get(f"{label}: {value}")
    if pair:
        name, _, shown = pair.partition(": ")
        return name, shown
    return tr(label), tr(value)


# ---------------------------------------------------------------- command syntax

_ARGUMENTS = {
    "--preview": "--previa", "--target": "--alvo", "--new-file": "--novo", "--tests": "--testes", "--repair": "--corrigir",
    "--language": "--linguagem", "--batch": "--lote", "--from-line": "--da-linha",
    "TEXT": "TEXTO", "PATH": "CAMINHO", "REQUEST": "PEDIDO", "NAME": "NOME", "LINE": "LINHA", "LEVEL": "NÍVEL", "STATE": "ESTADO",
    "NOTE": "NOTA", "CLASS": "CLASSE", "FILE": "ARQUIVO", "JSON_FILE": "ARQUIVO_JSON", "COMMAND": "COMANDO", "ARGS": "ARGUMENTOS", "QUERY": "CONSULTA",
    "OPTIONS": "OPÇÕES", "AUDIT_ID": "ID_DA_ANÁLISE", "FINDING_ID": "ID_DO_ACHADO", "keys": "teclas",
}
_KEYWORDS = {"/budget": {"preview": "prever"}, "/clear": {"keep": "manter"}, "/lenses": {"coverage": "cobertura"},
             "/compact": {"preview": "previa", "keep": "manter"}, "/investigate": {"create": "criar", "details": "detalhes"},
             "/login": {"sign-in": "entrar", "device": "dispositivo"}}
_WORD = re.compile(r"(?:--)?[^\W\d][\w-]*")
_USE = re.compile(r"Use ((?:/|anaconda )\S.*?)\.(?: See (\S.*?)\.)?")
_CHOOSE = re.compile(r"(No analysis found for scope (.+)\. Run /analyze or use|Use) ((?:/|anaconda )\S.*?)\. "
                     r"See ((?:/|anaconda )\S+) for saved analysis IDs\.")
_NO_ARGUMENTS = re.compile(r"((?:/|anaconda )\S+) takes no arguments\. See (\S.*?)\.")


def _syntax(text: str, target: str) -> str:
    """The errors that quote the syntax of any command, or empty."""
    if target == "pt" and (match := _CHOOSE.fullmatch(text)):
        start = f"Nenhuma análise encontrada para o escopo {match[2]}. Rode /analisar ou use" if match[2] else "Use"
        return f"{start} {usage(match[3])}. Veja os IDs em {usage(match[4])}."
    if match := _USE.fullmatch(text):
        see = "Veja" if target == "pt" else "See"
        return f"Use {usage(match[1])}." + (f" {see} {usage(match[2])}." if match[2] else "")
    return ""


def _inverted(words: dict[str, str]) -> dict[str, str]:
    return {shown: source for source, shown in words.items()}


def usage(text: str) -> str:
    """A command and its arguments as people type them in the interface language."""
    target = language()
    if target == "source":
        return text
    from .commands import english_name, portuguese_name  # lazy: commands is heavier than this module
    named = portuguese_name if target == "pt" else english_name
    head, separator, rest = text.partition(" ")
    shell = head == "anaconda" and bool(rest)
    if shell and (rest.startswith(("-", "[")) or rest.partition(" ")[0].isupper()):
        keywords = {}  # options or a placeholder, not a command
    elif shell or head.startswith("/"):
        if shell:
            head, separator, rest = rest.partition(" ")
        head = "/" + head.removeprefix("/")
        keywords = _KEYWORDS.get(english_name(head), {})
        if head in {"/help", "/ajuda"} and rest and not rest.isupper() and not rest.startswith("["):
            topic, space, detail = rest.partition(" ")
            localized = {"keys": "teclas"}.get(topic, named("/" + topic)[1:]) if target == "pt" else named("/" + topic)[1:]
            rest = localized + space + detail
        head = "anaconda " + named(head)[1:] if shell else named(head)
    else:
        return text
    words = {**_ARGUMENTS, **keywords} if target == "pt" else _inverted({**_ARGUMENTS, **keywords})
    return head + separator + _WORD.sub(lambda match: words.get(match[0], match[0]), rest)
