"""Declarations of a name in the whole scope, for `/buscar defs:`.

One capture reads up to 32 files, and the optional grammars read only those. A declaration elsewhere looked absent. This
search scans the authorized files for the name and reads the functions and types of the ones that write it, without a
grammar. Nothing leaves the machine.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from pathlib import PurePosixPath
from typing import NamedTuple

from . import question_focus, scope_lookup, snapshot
from .languages import C_SUFFIXES
from .privacy import privacy_flags
from .question_mentions import _DEFINITION_SUFFIXES
from .source_layout import _masked

_SECONDS = 6.0
MAX_FILE_BYTES = scope_lookup._MAX_OVERSIZED_BYTES
_MAX_LINE = 2_000
_MOST_BYTES = 24 * 1024 * 1024
_TYPE_WORDS = {"class": "class", "struct": "struct", "union": "type", "interface": "interface", "enum": "enum", "trait": "trait",
               "object": "class", "record": "record", "module": "module", "namespace": "module", "extension": "type",
               "protocol": "interface", "actor": "class", "mixin": "class", "type": "type", "mod": "module"}


class Found(NamedTuple):
    texts: dict[str, str]  # path -> source, of the files with a declaration
    locations: dict[tuple[str, int], list[str]]  # (path, line of the name) -> kinds
    methods: set[str]  # `Type::method` of Python, which an unqualified name does not match
    others: set[str]  # files that write the name in a format without functions here
    withheld: set[str]  # they write the name and may hold a secret
    complete: bool  # every file was looked into


def readable(index, path=None):
    """The authorized files up to 1 MiB, or the one with this path. They stay on this machine."""
    large = {name: entry for name, entry in index.oversized.items()
             if name in index.size_limits and entry.size <= MAX_FILE_BYTES}
    return {name: entry for name, entry in {**index.entries, **large}.items() if path in (None, name)}


def understood(path):
    """Whether the functions of this language can be found without a grammar."""
    return PurePosixPath(path).suffix.casefold() in _DEFINITION_SUFFIXES


def find(index, query: str, *, prefix: bool = False, path: str | None = None) -> Found:
    owner, _, name = query.rpartition("::")
    deadline = time.monotonic() + _SECONDS
    matches = (lambda word: word.startswith(name)) if prefix else (lambda word: word == name)
    texts, others, complete = _written_in(index, readable(index, path), owner, name, prefix, deadline - _SECONDS / 2)
    result = Found({}, defaultdict(list), set(), others, set(), complete)
    for source_path, source in texts.items():
        if time.monotonic() >= deadline:
            return result._replace(complete=False)
        suffix = PurePosixPath(source_path).suffix.casefold()
        rows = _masked(suffix, source) or source.split("\n")
        found, methods = [], set()
        for item in question_focus.definitions(source_path, source):
            if not matches(item.leaf) or owner not in ("", item.owner):
                continue
            if suffix == ".py" and item.owner and not owner:
                methods.add(f"{item.owner}::{item.leaf}")
            else:
                found.append((_name_line(rows, item), "method" if item.owner else "function"))
        found += [] if owner else _types(rows, name, prefix)
        found += [] if owner or suffix not in C_SUFFIXES else _c_names(rows, source.split("\n"), name, prefix)
        if not found and not methods:
            continue
        if privacy_flags({source_path: source}):
            result.withheld.add(source_path)
            continue
        result.methods.update(methods)
        if not found:
            continue
        result.texts[source_path] = source
        for line, kind in found:
            result.locations[source_path, line].append(kind)
    return result


def _written_in(index, entries, owner, name, prefix, deadline):
    """({path: text} of the files that write the name and its type, the ones of other formats, whether all were read)."""
    words = [re.compile(rb"(?<![\w$])" + re.escape(word.encode("utf-8")) + (b"" if word is name and prefix else rb"(?![\w$])"))
             for word in filter(None, (name, owner))]
    texts, others, used = {}, set(), 0
    try:
        for path, contents in snapshot.scan(index, entries, deadline):
            if not all(word.search(contents) for word in words):
                continue
            if not understood(path):
                others.add(path)
                continue
            if used + len(contents) > _MOST_BYTES:
                return texts, others, False
            if (text := snapshot.text_of(contents)[0]) is not None:
                texts[path] = text
                used += len(contents)
    except ValueError:
        return texts, others, False  # Out of time: what was read still answers.
    return texts, others, True


def _name_line(rows, item):
    """The line with the name. A C function can start at its type, some lines above."""
    word = re.compile(rf"(?<![\w$]){re.escape(item.leaf)}(?![\w$])")
    return next((n for n in range(item.first, item.signature_end + 1) if n <= len(rows) and word.search(rows[n - 1])), item.first)


def _c_names(rows, lines, name, prefix):
    """[(line, kind)] of `typedef struct entry item;`, `typedef int (*name)(void);`, `typedef int name(void);` and `#define NAME`."""
    written = re.escape(name) + (r"[\w$]*" if prefix else "")
    alias = re.compile(rf"[ \t]*typedef\b(?:[^;]*[\s*]{written}[ \t]*(?:\[\w*\])?[ \t]*;|[^;(]*\([ \t]*\*[ \t]*{written}[ \t]*\)"
                       rf"|[^;(]*[\s*]{written}[ \t]*\()")
    macro = re.compile(rf"[ \t]*#[ \t]*define[ \t]+{written}(?![\w$])")
    return [(number, "type" if named else "macro") for number, (row, line) in enumerate(zip(rows, lines), 1) if len(line) <= _MAX_LINE
            for named in [alias.match(row)] if named or macro.match(line)]


def _types(rows, name, prefix):
    """[(line, kind)] of the types with the name. `class Shop;` and `struct shop *open()` declare none."""
    written = re.escape(name) + (r"[\w$]*" if prefix else "")
    # `class EXPORT Shop {` has a macro before the name, and `typedef struct { ... } shop;` ends with it.
    declared = re.compile(rf"(?<![\w$.])({'|'.join(_TYPE_WORDS)})[ \t]+(?:[A-Z][A-Z0-9_]+[ \t]+)?(?:[\w.:]*[.:])?({written})"
                          r"(?![\w$])(?=[ \t]*(?:$|[{:<(=]|extends\b|implements\b|where\b|final\b|sealed\b|permits\b|struct\b|interface\b|func\b|on\b|with\b|\w+[ \t]*$))")
    closed = re.compile(rf"\}}[ \t]*\*?({written})[ \t]*;")
    found, names = [], set()
    for number, row in enumerate(rows, 1):
        if len(row) > _MAX_LINE:
            continue
        if match := declared.search(row):
            found.append((number, _TYPE_WORDS[match[1]]))
            names.add(match[2])
        elif (match := closed.match(row)) and match[1] not in names:
            found.append((number, "type"))
    return found
