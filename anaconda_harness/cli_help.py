"""Human-facing argparse surface: sectioned Portuguese help and short error messages.

The parse semantics live in ``cli._build_parser``; this module only changes how the
parser presents itself. ``--version`` keeps argparse's own formatter, so it stays
identical to ``launcher.py``. Plain mode (pipes, files, tests) gets the same text as
the colour mode, without styles.
"""
from __future__ import annotations

import argparse
import difflib
import re
import shutil
import sys
import textwrap

from . import theme
from .display import safe_text

HELP_POSITION_MAX = 32  # wide help: the description column of argparse
HELP_POSITION_MIN = 18  # narrow help: never squeeze the description column below this
TITLE_USAGE = "Uso"
TITLE_ARGUMENTS = "Argumentos"
TITLE_OPTIONS = "Opções"
TITLE_EXAMPLES = "Exemplos"
SUGGEST_CUTOFF = 0.75  # "--rep" -> "--repo", but not "--foo" -> "--to" nor "--bogus" -> "--blue"
HELP_COMMAND = "anaconda --help"
START = "Comece por: anaconda (abre o console) · anaconda analisar . · anaconda ajuda"

USAGE = (
    ("anaconda", "abrir o console"),
    ("anaconda COMANDO [ARGS]", "executar um comando da sessão, como anaconda ajuda"),
    ("anaconda [opções] [TEXTO]", "executar uma operação de script ou enviar uma pergunta"),
)
EXAMPLES = (
    ("anaconda update", "atualizar a instalação do ANACONDA"),
    ("anaconda analisar .", "analisar o código Python do diretório atual"),
    ("anaconda ajuda analisar", "ver a ajuda de um comando da sessão"),
    ("anaconda rsi status", "conferir o diário local de autoaprimoramento"),
    ('anaconda --console "Como funciona o cache?"', "abrir o console com uma pergunta inicial"),
)

# argparse messages (3.12-3.14) -> Portuguese. Applied in order, each at most once.
_MESSAGES = (
    (r"^argument (\S+): ", r"argumento \1: "),
    (r"unrecognized arguments: (.*)$", lambda match: (
        "argumento não reconhecido: " if len(match.group(1).split()) == 1 else "argumentos não reconhecidos: ")
        + match.group(1)),
    (r"expected one argument", "esperava um argumento"),
    (r"expected at most one argument", "esperava no máximo um argumento"),
    (r"expected at least one argument", "esperava ao menos um argumento"),
    (r"expected (\d+) arguments?", r"esperava \1 argumento(s)"),
    (r"invalid choice: (.*) \(choose from (.*)\)$", r"escolha inválida: \1 (opções: \2)"),
    (r"not allowed with argument ", "não permitido junto com o argumento "),
    (r"the following arguments are required: ", "os seguintes argumentos são obrigatórios: "),
    (r"one of the arguments (.*) is required", r"um dos argumentos \1 é obrigatório"),
    (r"ambiguous option: (\S+) could match ", r"opção ambígua: \1 pode corresponder a "),
    (r"invalid int value: ", "valor inteiro inválido: "),
    (r"invalid (\S+) value: ", r"valor inválido para \1: "),
    (r"ignored explicit argument ", "argumento explícito ignorado: "),
)


def translate(message: str) -> str:
    for pattern, replacement in _MESSAGES:
        message = re.sub(pattern, replacement, message, count=1)
    return message


def _suggestion(message: str, options: list[str]) -> str:
    """The option closest to the first unknown ``--word``, or ""."""
    match = re.match(r"unrecognized arguments: (.*)$", message)
    if not match:
        return ""
    for word in match.group(1).split():
        if not word.startswith("--"):
            continue
        name = word.split("=", 1)[0]
        prefixed = [option for option in options if option.startswith(name)]
        if len(prefixed) == 1:  # "--auth" -> "--authorized"
            return prefixed[0]
        close = difflib.get_close_matches(name, options, n=1, cutoff=SUGGEST_CUTOFF)
        if close:
            return close[0]
    return ""


def hint_parts(suggestion: str) -> tuple[tuple[str, str], ...]:
    """The line under an argparse error, as ``(token, text)`` spans (tokens are ours)."""
    if suggestion:
        return (("", "Você quis dizer "), ("accent", suggestion), ("", "?  Use "), ("accent", HELP_COMMAND),
                ("", "."))
    return ("", "Use "), ("accent", HELP_COMMAND), ("", " para ver as opções.")


class _Formatter(argparse.HelpFormatter):
    """Plain text always; ANACONDA adds its own styles (3.14 argparse would add ANSI)."""

    def __init__(self, prog, **kwargs):
        super().__init__(prog, **kwargs)
        if hasattr(self, "_set_color"):
            self._set_color(False)


class Parser(argparse.ArgumentParser):
    """ArgumentParser with the ANACONDA help layout and error format."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, add_help=False, **kwargs)
        self._sections: list[argparse._ArgumentGroup] = []  # display order
        self._positionals.title = TITLE_ARGUMENTS
        self._optionals.title = TITLE_OPTIONS
        self.add_argument("-h", "--help", action="help", help="mostrar esta ajuda e sair")

    def section(self, title: str) -> argparse._ArgumentGroup:
        group = self.add_argument_group(title)
        self._sections.append(group)
        return group

    # ------------------------------------------------------------ help
    def _help_width(self, m: theme.Mode) -> int:
        columns = m.width if m.rich else shutil.get_terminal_size().columns
        width = max(40, columns - 2)
        return min(width, columns) if m.rich else width  # rich: never wider than the terminal

    def format_usage(self) -> str:
        return _usage_text(self._help_width(theme.mode())) + "\n"

    def format_help(self, m: theme.Mode | None = None) -> str:
        m = theme.mode() if m is None else m
        width = self._help_width(m)
        position = min(HELP_POSITION_MAX, max(HELP_POSITION_MIN, width // 3))
        formatter = _Formatter(self.prog, max_help_position=position, width=width)
        for group in (self._positionals, self._optionals, *self._sections):
            formatter.start_section(group.title)
            formatter.add_arguments(group._group_actions)
            formatter.end_section()
        body = formatter.format_help()
        start = "\n".join(_wrap(START, width))
        text = _usage_text(width) + "\n\n" + start + "\n\n" + body + "\n" + _examples_text(width)
        if m.rich:
            text = "\n".join(part for line in text.split("\n") for part in _fit_rich_help_line(line, width))
        return text

    def print_help(self, file=None):
        file = sys.stdout if file is None else file
        m = theme.mode(file)
        text = self.format_help(m)
        if not m.color:
            file.write(text)
            return
        theme.emit_fragments(help_fragments(text), file)

    # ------------------------------------------------------------ errors
    def error(self, message):
        message = safe_text(message)
        options = [s for action in self._actions for s in action.option_strings]
        hint = hint_parts(_suggestion(message, options))
        if theme.mode(sys.stderr).rich:
            theme.emit(theme.Note(translate(message), kind="error"), theme.Spans((("", "  "), *hint), hang=2),
                       stream=sys.stderr)
        else:
            print(f"{self.prog}: erro: {translate(message)}", file=sys.stderr)
            print("".join(text for _, text in hint), file=sys.stderr)
        self.exit(2)


def _fit_rich_help_line(line: str, width: int) -> list[str]:
    if theme.cells(line) <= width:
        return [line]
    # Argparse keeps option aliases on one line. Break between aliases first.
    if line.startswith("  -"):
        line = line.replace(", -", ",\n  -")
    return theme.wrap(line, width, hard=True)


def _wrap(text: str, width: int) -> list[str]:
    """Help text is ours and single-width: textwrap is enough (no prompt_toolkit in plain mode)."""
    return textwrap.wrap(text, max(10, width), break_on_hyphens=False) or [""]


def _table(rows, lead: str, indent: str, width: int) -> list[str]:
    """Two columns when every row fits ``width``; otherwise each description goes below its
    command (command continuation +2, description +4), wrapped, so nothing is dropped."""
    column = max(len(left) for left, _ in rows) + 2
    if len(indent) + column + max(len(right) for _, right in rows) <= width:
        lines = [f"{indent}{left:<{column}}{right}" for left, right in rows]
    else:
        lines = []
        for left, right in rows:
            lefts = _wrap(left, width - len(indent))
            lines += [f"{indent}{lefts[0]}", *(f"{indent}  {line}" for line in lefts[1:])]
            lines += [f"{indent}    {line}" for line in _wrap(right, width - len(indent) - 4)]
    return [lead + lines[0][len(lead):], *lines[1:]]


def _usage_text(width: int) -> str:
    return "\n".join(_table(USAGE, f"{TITLE_USAGE}: ", " " * (len(TITLE_USAGE) + 2), width))


def _examples_text(width: int) -> str:
    return f"{TITLE_EXAMPLES}:\n" + "\n".join(_table(EXAMPLES, "", "  ", width)) + "\n"


# ---------------------------------------------------------------- rich colouring

_INVOCATION = re.compile(r"^(  )(\S(?:.*?\S)?)(\s{2,}.*)?$")
_TOKEN = re.compile(r"(\s+|,\s*)")


def _invocation(text: str) -> theme.Fragments:
    out = []
    for token in _TOKEN.split(text):
        if not token:
            continue
        style = "class:accent" if token.startswith("-") else ("" if not token.strip(" ,") else "class:muted")
        out.append((style, token))
    return out


def _command(text: str) -> theme.Fragments:
    name, sep, rest = text.partition(" ")
    return [("class:accent", name)] + ([("class:muted", sep + rest)] if sep else [])


def _usage_line(line: str) -> theme.Fragments:
    head, body = line[:len(TITLE_USAGE) + 2], line[len(TITLE_USAGE) + 2:]
    out: theme.Fragments = [("class:title" if head.strip() else "", head)] if head else []
    if body.startswith("    "):  # stacked description
        return out + [("", body)]
    if body.startswith("  "):  # wrapped command
        return out + [("class:muted", body)]
    left, _, right = body.partition("  ")
    return out + _command(left) + ([("", "  " + right)] if right else [])


def _example_line(line: str) -> theme.Fragments:
    if line.startswith("      "):  # stacked description: default colour
        return [("", line)]
    if line.startswith("    "):  # wrapped command
        return [("", "    "), ("class:accent", line[4:])]
    left, _, right = line[2:].partition("  ")
    return [("", "  "), ("class:accent", left)] + ([("", "  " + right)] if right else [])


def help_fragments(text: str) -> theme.Fragments:
    """Style the help text line by line; the text itself is never changed."""
    lines = text.split("\n")
    out: theme.Fragments = []
    section = TITLE_USAGE
    for index, line in enumerate(lines):
        newline = [("", "\n")] if index < len(lines) - 1 else []
        if section == TITLE_USAGE and not line:
            section = ""
        if section == TITLE_USAGE:
            out += [*_usage_line(line), *newline]
            continue
        if line and not line.startswith(" ") and line.endswith(":"):
            section = line[:-1]
            out += [("class:title", line), *newline]
            continue
        if section == TITLE_EXAMPLES and line.startswith("  "):
            out += [*_example_line(line), *newline]
            continue
        match = _INVOCATION.match(line)
        if match and section and (match.group(2)[0] == "-" or match.group(2).isupper()):
            out += [("", match.group(1)), *_invocation(match.group(2))]
            if match.group(3):
                out.append(("", match.group(3)))
            out += newline
            continue
        out += [("", line), *newline]
    return out
