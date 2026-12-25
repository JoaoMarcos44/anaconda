"""Words in the whole scope, for a plain `/buscar palavra`.

One capture holds a small part of a large scope, so the other files are read one at a time and only the matching lines
stay in memory. Nothing leaves this machine. A file that may hold a secret is counted and never shown.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from itertools import groupby
from operator import itemgetter
from typing import NamedTuple

from . import name_definitions, snapshot
from .engineering_context import is_test_path
from .privacy import privacy_flags
from .slicing import physical_lines

_SECONDS = 6.0
_MAX_HITS = 100_000
_PER_FILE = 4  # lines of one file among the first results while other files have a match
_LISTED_FILES = 5


class Found(NamedTuple):
    lines: dict[str, dict[int, str]]  # path -> {line index: text} of the matching lines
    scores: dict[tuple[str, int], int]  # (path, line number) -> lexical score
    withheld: set[str]  # they have a match and may hold a secret
    read: set[str]
    skipped: Counter  # reason -> files that are not text
    complete: bool  # every file was looked into
    others: frozenset = frozenset()


def find(index, terms, tokens, *, skip=frozenset(), usable=lambda path: True) -> Found:
    """The lines with one of the terms in the readable files outside `skip`. `tokens` gives the words of a text."""
    deadline = time.monotonic() + _SECONDS
    entries = {name: entry for name, entry in name_definitions.readable(index).items() if name not in skip and usable(name)}
    found, hits = Found({}, {}, set(), set(), Counter(), True), 0
    pattern = re.compile("|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True)))
    raw = re.compile(pattern.pattern.encode("utf-8"))
    try:
        for path, contents in snapshot.scan(index, entries, deadline) if entries else ():
            if time.monotonic() >= deadline or hits >= _MAX_HITS:
                return found._replace(complete=False)
            found.read.add(path)
            in_path = len(terms & tokens(path))
            if not in_path and contents.isascii() and not raw.search(contents.lower()):
                continue
            text, reason = snapshot.text_of(contents)
            if text is None:
                found.skipped[reason] += 1
                continue
            lines = physical_lines(text)
            scores = _scores(lines, terms, tokens, pattern)
            if not scores and not (in_path and lines):
                continue
            if privacy_flags({path: text}):
                found.withheld.add(path)
                continue
            found.lines[path] = {number: lines[number] for number in scores or (0,)}
            for number, score in scores.items():
                found.scores[path, number + 1] = 4 * score + in_path
            if not scores:
                found.scores[path, 1] = in_path
            hits += len(scores)
    except (ValueError, OSError):
        return found._replace(complete=False)  # Out of time: what was read still answers.
    return found


def _scores(lines, terms, tokens, pattern):
    """{line index: how many of the terms it has}, looking only at the lines that write one."""
    folded = "\n".join(lines).casefold()
    scores, line, counted, position = {}, 0, 0, 0
    while match := pattern.search(folded, position):
        line += folded.count("\n", counted, match.start())
        counted = match.start()
        if score := len(terms & tokens(lines[line])):
            scores[line] = score
        position = folded.find("\n", match.end())
        if position < 0:
            break
    return scores


def spread(ranked, limit, path_of):
    """The first results of a large scope. One file with many of them leaves room for the others with as good a match."""
    chosen = []
    for _, group in groupby(ranked, key=itemgetter(0)):  # the kind of match goes first, as in the ranking
        group = list(group)
        room = limit - len(chosen)
        if len(group) > room:
            seen, first, rest = Counter(), [], []
            for position, item in enumerate(group):
                seen[path_of(item)] += 1
                (first if seen[path_of(item)] <= _PER_FILE else rest).append(position)
            group = [group[position] for position in sorted((first + rest)[:room])]
        chosen += group
        if len(chosen) >= limit:
            break
    return chosen


def elsewhere(ranked, shown, path_of):
    """The files with the most results that the first page leaves out: ({path: count}, how many other files)."""
    left = Counter(map(path_of, ranked))
    left.subtract(Counter(map(path_of, shown)))
    files = sorted((path for path, count in left.items() if count > 0), key=lambda path: (is_test_path(path), -left[path], path))
    return {path: left[path] for path in files[:_LISTED_FILES]}, max(0, len(files) - _LISTED_FILES)
