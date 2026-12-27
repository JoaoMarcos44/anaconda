"""Human-facing argparse surface: sectioned English help and short error messages.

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

from . import prompt_privacy, theme
from .display import safe_text
from .i18n import language, tr, usage as tr_usage, word

HELP_POSITION_MAX = 32  # wide help: the description column of argparse
HELP_POSITION_MIN = 18  # narrow help: never squeeze the description column below this
TITLE_USAGE = "Usage"
TITLE_ARGUMENTS = "Arguments"
TITLE_OPTIONS = "Options"
TITLE_EXAMPLES = "Examples"
SUGGEST_CUTOFF = 0.75  # "--rep" -> "--repo", but not "--foo" -> "--to" nor "--bogus" -> "--blue"
HELP_COMMAND = "anaconda --help"
START = "Try anaconda to open the console · anaconda forensics . · anaconda skill · anaconda help"

USAGE = (
    ("anaconda", "open the console"),
    ("anaconda COMMAND [ARGS]", "run a session command, such as anaconda skill"),
    ("anaconda [OPTIONS] [TEXT]", "run a script operation or send a question"),
)
EXAMPLES = (
    ("anaconda skill", "open the skill tutorial"),
    ("anaconda update", "update the installation of ANACONDA"),
    ("anaconda forensics .", "inspect source code in the current directory"),
    ("anaconda help forensics", "show help for a session command"),
    ("anaconda rsi status", "check the local self-improvement log"),
    ('anaconda --console "How does the cache work?"', "open the console with an initial question"),
)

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
        return (("", "Did you mean "), ("accent", suggestion), ("", "?  Use "), ("accent", HELP_COMMAND),
                ("", "."))
    return ("", "Use "), ("accent", HELP_COMMAND), ("", " to see the options.")


_QUOTED_VALUE = re.compile(r"""argument [^"']*+("(?:\\.|[^"\\])*+"|'(?:\\.|[^'\\])*+')""")


def _argument_error(source: str) -> str:
    """Translate the argparse message without treating a quoted value as part of its template."""
    if language() != "pt":
        return source
    prefix = "unrecognized arguments: "
    if source.startswith(prefix):
        return tr(prefix) + source[len(prefix):]
    if match := _QUOTED_VALUE.match(source):
        # safe_text has escaped any actual NUL before this point.
        return tr(source.replace(match[1], "\0", 1)).replace("\0", match[1])
    return tr(source)


class _Formatter(argparse.HelpFormatter):
    """Plain text always; ANACONDA adds its own styles (3.14 argparse would add ANSI)."""

    def __init__(self, prog, **kwargs):
        super().__init__(prog, **kwargs)
        if hasattr(self, "_set_color"):
            self._set_color(False)

    def _expand_help(self, action):
        return tr(super()._expand_help(action))


class PlainParser(argparse.ArgumentParser):
    """Keep argparse's formatting, but propagate failed writes of help to the launcher."""

    def print_help(self, file=None):
        # ArgumentParser._print_message silently ignores OSError, including ENOSPC.
        (sys.stdout if file is None else file).write(self.format_help())


class Parser(argparse.ArgumentParser):
    """ArgumentParser with the ANACONDA help layout and error format."""

    def _print_message(self, message, file=None):
        # The version action uses this path and argparse swallows failed writes.
        if file is sys.stdout and message:
            file.write(message)
        else:
            super()._print_message(message, file)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, add_help=False, **kwargs)
        self.hide_arguments = False
        self._check_option = None
        self._blocked_option = False
        self._sections: list[argparse._ArgumentGroup] = []  # display order
        self._positionals.title = TITLE_ARGUMENTS
        self._optionals.title = TITLE_OPTIONS
        self.add_argument("-h", "--help", action="help", help="show this help and exit")

    def parse_checked(self, argv, *, hide_arguments, check_option):
        """Make one decision for this invocation, including overwritten options."""
        self.hide_arguments = hide_arguments
        self._check_option = check_option
        try:
            args = self.parse_intermixed_args(argv)
            return args, self._blocked_option
        except SystemExit as exc:
            # argparse may chain an ArgumentError and conversion error containing the raw value.
            code = exc.code
        finally:
            # SystemExit during help or an invalid choice must not affect later calls.
            self.hide_arguments = self._blocked_option = False
            self._check_option = None
        raise SystemExit(code)

    def _get_value(self, action, arg_string):
        # The namespace would keep only the final occurrence of a store action.
        # Inspect the original spelling before Path or another converter changes it.
        # A decimal byte count or line number is a limit, even at the length of a personal ID.
        # Keep checking malformed limits and every text option, including repeated prompts.
        if (self._check_option is not None and action.option_strings and not self._blocked_option
                and not (action.type is int and re.fullmatch(r"[+-]?\d+(?:_\d+)*", arg_string.strip()))
                and self._check_option(action.dest, arg_string)):
            self.hide_arguments = self._blocked_option = True
        return super()._get_value(action, arg_string)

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
            formatter.start_section(tr(group.title))
            formatter.add_arguments(group._group_actions)
            formatter.end_section()
        body = formatter.format_help()
        start = "\n".join(_wrap(tr(START), width))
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
        # argparse may quote the original value even when it never reaches the command.
        source = safe_text(message)
        # Hints come only from the parser's own option names, never from the supplied value.
        blocked = self.hide_arguments or message == prompt_privacy.BLOCKED or prompt_privacy.sensitive(message)
        message = tr(prompt_privacy.BLOCKED) if blocked else _argument_error(source)
        options = [s for action in self._actions for s in action.option_strings]
        if source.startswith("argument --skill:"):
            hint = (("", "Use "), ("accent", "anaconda skill"), ("", " to see the available review focuses."))
        else:
            hint = hint_parts(_suggestion(source, options))
        hint = tuple((style, tr(text)) for style, text in hint)
        if theme.mode(sys.stderr).rich:
            theme.emit(theme.Note(message, kind="error", data=True), theme.Spans((("", "  "), *hint), hang=2),
                       stream=sys.stderr)
        else:
            print(f"{self.prog}: {word('error')}: {message}", file=sys.stderr)
            print("".join(text for _, text in hint), file=sys.stderr)
        if blocked:
            theme.emit(theme.Line("For hidden input, run anaconda private without arguments. /clear is a console command."), stream=sys.stderr)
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


def _localized(rows):
    return tuple((tr_usage(tr(command)), tr(text)) for command, text in rows)


def _usage_text(width: int) -> str:
    title = tr(TITLE_USAGE)
    return "\n".join(_table(_localized(USAGE), f"{title}: ", " " * (len(title) + 2), width))


def _examples_text(width: int) -> str:
    return f"{tr(TITLE_EXAMPLES)}:\n" + "\n".join(_table(_localized(EXAMPLES), "", "  ", width)) + "\n"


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
    lead = len(tr(TITLE_USAGE)) + 2
    head, body = line[:lead], line[lead:]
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
    title_usage, title_examples = tr(TITLE_USAGE), tr(TITLE_EXAMPLES)
    section = title_usage
    for index, line in enumerate(lines):
        newline = [("", "\n")] if index < len(lines) - 1 else []
        if section == title_usage and not line:
            section = ""
        if section == title_usage:
            out += [*_usage_line(line), *newline]
            continue
        if line and not line.startswith(" ") and line.endswith(":"):
            section = line[:-1]
            out += [("class:title", line), *newline]
            continue
        if section == title_examples and line.startswith("  "):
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
