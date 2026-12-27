"""Imports of a module in the whole scope, for `/buscar imports:`.

The optional grammars read one capture of the scope. This reader finds the literal operand of each import statement in the
authorized files that write the module, without a grammar. Nothing is resolved, downloaded or executed.
"""
from __future__ import annotations

import time
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import forensics, name_definitions, snapshot
from ._syntax.module_refs import module_name
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES
from .privacy import privacy_flags
from .slicing import parse_source, physical_lines
from .source_layout import _masked

_SECONDS = 6.0
_MAX_LINE = 2_000
_MOST_BYTES = 24 * 1024 * 1024
_NAME = r"[A-Za-z_]\w*"
# The keyword is searched in the text without comments and strings, and the operand after it in the original line.
_WORD = re.compile(r"(?:(?<![\w$.#])|(?<=\.\.\.))(?:(?:require|import)[ \t]*\(|(?:from|import)(?![\w$]))")
_QUOTED = re.compile(r"[ \t]*([\"'`])([^\"'`\\]+)\1")
_ABOVE = re.compile(r"\.\.?(?:/\.\.?)*/?")  # `require("../..")`, the folder itself: `module_name` wants a name
_INCLUDE = re.compile(r"[ \t]*#[ \t]*(?:include|import)[ \t]*(?:<([^<>\"]+)>|\"([^<>\"]+)\")")
_DOTTED = {
    ".java": re.compile(rf"[ \t]*import[ \t]+(?:static[ \t]+)?({_NAME}(?:\.{_NAME})*)(?:\.\*)?[ \t]*;"),
    ".kt": re.compile(rf"[ \t]*import[ \t]+({_NAME}(?:\.{_NAME})*)(?:\.\*)?(?=[ \t]*(?:$|;|as\b))"),
    ".swift": re.compile(rf"[ \t]*(?:@{_NAME}(?:\([^()]*\))?[ \t]+)*(?:(?:public|package|internal|private|fileprivate)[ \t]+)?import[ \t]+"
                         rf"(?:(?:typealias|struct|class|enum|protocol|let|var|func)[ \t]+)?({_NAME}(?:\.{_NAME})*)"),
    ".cs": re.compile(rf"[ \t]*(?:global[ \t]+)?using[ \t]+(?:static[ \t]+)?(?:{_NAME}[ \t]*=[ \t]*)?({_NAME}(?:\.{_NAME})*)[ \t]*;"),
    ".rs": re.compile(rf"[ \t]*(?:pub(?:[ \t]*\([^()]*\))?[ \t]+)?(?:extern[ \t]+crate|use)[ \t]+((?:::)?{_NAME}(?:::{_NAME})*)(?=[ \t]*(?:;|::|as\b|$))"),
}
_DOTTED[".kts"] = _DOTTED[".kt"]
_PHP = re.compile(r"[ \t]*use[ \t]+(?:function[ \t]+|const[ \t]+)?([\w\\][\w\\ \t,]*)([;{]|$)")
_PHP_BODY = re.compile(r"[ \t]*(?:(?:abstract|final|readonly)[ \t]+)*(?:class|trait|interface|enum|function)\b")
_GO_OPERAND = re.compile(r"[ \t]*(?:[\w.]+[ \t]+)?([\"`])([^\"`]+)\1")
_DART = re.compile(r"[ \t]*(?:import|export|part(?:[ \t]+of)?)(?=[ \t]*(?:$|;|(?:as|show|hide|if|deferred)\b))")
_SUFFIXES = frozenset({".py", ".go", ".php", ".dart", *_DOTTED, *C_SUFFIXES, *SCRIPT_SUFFIXES})


class Found(NamedTuple):
    texts: dict[str, str]  # path -> source, of the files with a matching import
    references: list[tuple[str, int, str]]  # (path, line, module)
    others: set[str]  # files that write the module in a language without imports here
    withheld: set[str]  # they import the module and may hold a secret
    complete: bool  # every file was looked into


def understood(path):
    return PurePosixPath(path).suffix.casefold() in _SUFFIXES


def references(path, source):
    """[(line, module)] of the literal imports of a file, or None when it cannot be read."""
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py":
        try:
            return [(item["line"], item["module"]) for item in forensics.python_outline(parse_source(source))["imports"]]
        except (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError):
            return None
    lines = physical_lines(source.removeprefix("\ufeff"))
    source = "\n".join(lines)
    if suffix in C_SUFFIXES:
        # Directives count as comments in the mask, so a real comment shows by what comes before the `#`.
        rows = _masked(suffix, re.sub(r"(?m)^([ \t]*)#(?=[ \t]*(?:include|import)\b)", r"\1 ", source)) or ()
        found = [(n, match[1] or match[2]) for n, (line, row) in enumerate(zip(lines, rows), 1) if len(line) <= _MAX_LINE
                 for match in [_INCLUDE.match(line)] if match and re.match(r"[ \t]*(?:include|import)\b", row)]
    else:
        rows = _masked(suffix, source) or ()
        pairs = [(n, line, row) for n, (line, row) in enumerate(zip(lines, rows), 1) if len(line) <= _MAX_LINE]
        reader = _script if suffix in SCRIPT_SUFFIXES else _go if suffix == ".go" else _php if suffix == ".php" else _dart if suffix == ".dart" else None
        found = list(reader(pairs)) if reader else [
            (n, match[1]) for n, _, row in pairs for match in [_DOTTED[suffix].match(row)] if match]
    return [(line, module) for line, module in found if module_name(module) or suffix in SCRIPT_SUFFIXES and (
        _ABOVE.fullmatch(module) or module.startswith("~/") and module_name("." + module[1:]))]


def _script(pairs):
    """`import x from "m"`, `export ... from "m"`, `import "m"`, `import("m")` and `require("m")`."""
    pending = False  # `from` at the end of a line: the operand is on the next one
    for number, line, row in pairs:
        if pending and (match := _QUOTED.match(line)):
            yield number, match[2]
        pending = False
        for word in _WORD.finditer(row):
            if match := _QUOTED.match(line, word.end()):
                yield number, match[2]
            elif not row[word.end():].strip() and not line[word.end():].strip():
                pending = True


def _go(pairs):
    block = False
    for number, line, row in pairs:
        if block:
            if row.strip().startswith(")"):
                block = False
            elif match := _GO_OPERAND.match(line):
                yield number, match[2]
        elif match := re.match(r"[ \t]*import\b(?:[ \t]*(\())?", row):  # the mask leaves blanks in place of the operand
            block = match[1] is not None and ")" not in row
            if operand := _GO_OPERAND.match(line, match.end()):
                yield number, operand[2]


def _dart(pairs):
    """`import "m";`, `export "m" show A;` and `part of "m";`. The mask leaves blanks in place of the operand."""
    for number, line, row in pairs:
        if (match := _DART.match(row)) and (operand := _QUOTED.match(line, match.end())):
            yield number, operand[2]


def _php(pairs):
    """`use A\\B;` before the first declaration. Inside a class, `use` names a trait."""
    for number, _, row in pairs:
        if _PHP_BODY.match(row):
            return
        if match := _PHP.match(row):
            names = [name.split(" as ")[0].strip().lstrip("\\") for name in re.sub(r"[ \t]+", " ", match[1]).split(",")]
            for name in names:
                if name:
                    yield number, name.rstrip("\\")


def find(index, module: str, *, prefix: bool = False, path: str | None = None, skip=frozenset()) -> Found:
    """The imports of a module in the readable files outside `skip`."""
    deadline = time.monotonic() + _SECONDS
    entries = {name: entry for name, entry in name_definitions.readable(index, path).items() if name not in skip}
    result, texts, used = Found({}, [], set(), set(), True), {}, 0
    literal = module.encode("utf-8")
    try:
        for name, contents in snapshot.scan(index, entries, deadline - _SECONDS / 2) if entries else ():
            if literal not in contents:
                continue
            if not understood(name):
                result.others.add(name)
            elif used + len(contents) > _MOST_BYTES:
                result = result._replace(complete=False)
                break
            elif (text := snapshot.text_of(contents)[0]) is not None:
                texts[name] = text
                used += len(contents)
    except (ValueError, OSError):
        result = result._replace(complete=False)  # Out of time: what was read still answers.
    for name, source in texts.items():
        if time.monotonic() >= deadline:
            return result._replace(complete=False)
        found = [(line, item) for line, item in references(name, source) or () if (item.startswith(module) if prefix else item == module)]
        if not found:
            continue
        if privacy_flags({name: source}):
            result.withheld.add(name)
            continue
        result.texts[name] = source
        result.references.extend((name, line, item) for line, item in found)
    return result
