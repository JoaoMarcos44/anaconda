"""Find the files a question is about when the scope is larger than one capture.

A capture reads at most `MAX_FILES` files. In a larger scope that is a small, fixed part of the repository, so a
name defined elsewhere looked absent and the prompt carried unrelated files. The lookup here reads the authorized
blobs in chunks, keeps only paths and counts, and leaves the limits of the context itself unchanged.
"""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, question_focus, snapshot as snapshots
from .languages import SCRIPT_SUFFIXES
from .python_parsing import identifier_form
from .snapshot import MAX_EXCERPT_FILE_BYTES as MAX_EXCERPT_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES

_MAX_BYTES = 64 * 1024 * 1024
_MAX_PATHS = 20_000
_MAX_OVERSIZED_BYTES = 1024 * 1024
_MAX_TERMS = 24
_MAX_NAMES = 12
_MAX_COUNT = 4
_RELEVANT = 0.25
# A word of a name: "json" in `json_dumps`, "Json" in `parseJson`.
_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+|[^\W_a-zA-Z0-9]+")
_KEYWORDS = (rb"(?:def|class|func|function|fn|interface|struct|enum|trait|type|record|union|mod|macro_rules!)\s+"
             rb"(?:\([^()\n]*\)\s*)?")
# Every declaration of these languages has a keyword before the name.
_KEYWORD_ONLY = frozenset({".py", ".go", ".rs", ".rb"})
# A method of these is written inside its class. Go and Rust can keep the type in another file.
_CLASS_BODIES = frozenset({".py", ".java", ".php", *SCRIPT_SUFFIXES})


def exceeds_capture(index, paths):
    """Whether a single capture leaves some of these files out."""
    return len(paths) > MAX_FILES or sum(index.entries[p].size for p in paths) > MAX_TOTAL_BYTES


def _deadline():
    return time.monotonic() + chat_context._INFERENCE_SECONDS / 2


def _scannable(entries):
    return len(entries) <= _MAX_PATHS and sum(entry.size for entry in entries.values()) <= _MAX_BYTES


def split(name):
    """(owner, leaf) of `Class.method`, `Class::method` or a plain name."""
    owner, _, leaf = name.replace("::", ".").rpartition(".")
    return owner.rpartition(".")[2], leaf


def _spellings(name):
    """The lower-case forms that count as the name: as written, and with or without underscores between its words."""
    parts = [part.encode("utf-8").lower() for part in _PARTS.findall(name)]
    return {name.encode("utf-8").lower().strip(b"_"), b"_".join(parts), b"".join(parts)} if parts else set()


def _any(spellings):
    return rb"_*(?:" + b"|".join(map(re.escape, sorted(spellings, key=lambda text: (-len(text), text)))) + rb")_*(?![\w$])"


class _Names:
    """The names a question asks about, matched on lower-cased text. A qualified one needs its class in the same file."""

    def __init__(self, names):
        self.rules, self.classes, every, literals = [], [], set(), []
        for owner, name in map(split, names[:_MAX_NAMES]):
            if not (spellings := _spellings(name)):
                continue
            every |= spellings
            literals.append(re.escape(name.encode("utf-8")))
            patterns = [re.compile(rb"(?<![\w$])" + _any(spellings))]
            if owned := _spellings(owner):
                patterns.append(re.compile(rb"(?<![\w$])" + _any(owned)))
                self.classes.append(re.compile(rb"\b(?:class|interface|enum|record)\s+" + _any(owned)))
            # Plain substrings rule most files out without running a pattern.
            self.rules.append((tuple(spellings), patterns))
        self.keyword = re.compile(rb"(?<![\w$])" + _KEYWORDS + _any(every))
        # A method without a keyword. An unqualified call looks the same, so this only says it may declare the name.
        self.bare = re.compile(rb"(?<![\w$.])" + _any(every) + rb"\s*(?:[(<=:]|$)", re.MULTILINE)
        self.exact = re.compile(rb"(?<![\w$])(?:" + b"|".join(literals) + rb")(?![\w$])")
        self.literal = re.compile(_KEYWORDS + b"(?:" + b"|".join(literals) + rb")(?![\w$])")

    def __bool__(self):
        return bool(self.rules)

    def written_in(self, lowered):
        return any(any(text in lowered for text in spellings) and all(pattern.search(lowered) for pattern in patterns)
                   for spellings, patterns in self.rules)

    def may_be_declared_in(self, path, lowered):
        suffix = PurePosixPath(path).suffix.casefold()
        if (suffix in _CLASS_BODIES and len(self.classes) == len(self.rules)
                and not any(owner.search(lowered) for owner in self.classes)):
            return False
        return (self.keyword.search(lowered) is not None
                or suffix not in _KEYWORD_ONLY and self.bare.search(lowered) is not None)


# One question asks for the same names on several routes. The commit fixes the contents, so a finished scan can be
# reused; one that ran out of time is not repeated at once. Only paths are kept.
_SCANS: OrderedDict = OrderedDict()
_MAX_SCANS = 8
_RETRY_SECONDS = 30.0


def files_naming(index, paths, names, deadline=None, *, exact=False):
    """[(path, may declare)] for the files that write one of the names, in the given order; None when unknown.

    `exact` leaves out the other spellings of a name, such as `current` for `_current`.
    """
    wanted, entries = _Names(names), {path: index.entries[path] for path in paths}
    if not wanted or not _scannable(entries):
        return None
    key = index.repo, index.commit, tuple(names), exact, len(entries), hash(tuple(entries))
    known = _SCANS.get(key)
    if known is not None and (known[0] is not None or time.monotonic() - known[1] < _RETRY_SECONDS):
        _SCANS.move_to_end(key)
        return None if known[0] is None else list(known[0])
    # A Python declaration can have a different spelling in the source and in the parsed tree.
    canonical = tuple(map(identifier_form, names))
    python = wanted if canonical == tuple(names) else _Names(canonical)
    found = []
    try:
        for path, contents in snapshots.scan(index, entries, deadline or _deadline()):
            match = wanted
            if not exact and path.casefold().endswith(".py"):
                match = python
                if not contents.isascii():
                    contents = identifier_form(contents.decode("utf-8", "replace")).encode("utf-8")
            if match.written_in(lowered := contents.lower()) and (not exact or match.exact.search(contents)):
                found.append((path, match.may_be_declared_in(path, lowered)))
    except ValueError:
        found = None  # The previous route answers without the lookup.
    _SCANS[key] = found, time.monotonic()
    while len(_SCANS) > _MAX_SCANS:
        _SCANS.popitem(last=False)
    return None if found is None else list(found)


def narrowed(index, paths, names, *, fits, keep=None, deadline=None):
    """The files that write one of the names or, when those do not fit, the ones that may declare it.

    `keep` is a file already chosen for the answer. None means nothing to look for, a scope beyond the limits of the
    lookup or too many candidates.
    """
    found = files_naming(index, paths, names, deadline)
    if found is None:
        return None
    for chosen in ([p for p, _ in found], [p for p, declares in found if declares]):
        if keep in index.entries and keep not in chosen:
            chosen.append(keep)
        if fits(chosen):
            return chosen
    return None


def oversized_texts(index, names=(), path=None):
    """{path: text} of the files above the capture limit that write one of the names, or of the given path alone."""
    entries = {name: entry for name, entry in index.oversized.items()
               if name in index.size_limits and entry.size <= MAX_EXCERPT_FILE_BYTES and path in (None, name)}
    wanted = _Names(names)
    if not entries or not _scannable(entries) or not (wanted or path):
        return {}
    found = {}
    try:
        for name, contents in snapshots.scan(index, entries, _deadline()):
            if (path or wanted.written_in(contents.lower())) and (text := snapshots.text_of(contents)[0]) is not None:
                found[name] = text
    except ValueError:
        return {}
    return found


def oversized_home(index, names, sent=()):
    """(name, path, whether a readable file declares it, whether one writes it) for a file too large to capture.

    None when no such file declares any of the names, or when the lookup is out of reach. `sent` are files whose
    definition already goes.
    """
    large = {path: entry for path, entry in index.oversized.items()
             if path in index.size_limits and path not in sent and entry.size <= _MAX_OVERSIZED_BYTES}
    if not names or not large or not _scannable(large):
        return None
    for name in names[:_MAX_NAMES]:
        homes = {}
        try:
            for path, contents in snapshots.scan(index, large, _deadline()) if (wanted := _Names([name])) else ():
                if wanted.written_in(contents.lower()) and (declared := _declared(wanted, path, contents, split(name)[1])):
                    homes.setdefault(wanted.literal.search(contents) is None, (declared, path))
        except ValueError:
            return None
        if homes:
            found = files_naming(index, list(index.entries), [name])
            loose = min(homes)  # the exact spelling before a loose one
            if found is None:
                return None
            elsewhere = bool(sent) or any(declares for _, declares in found)
            if loose and elsewhere:
                return None
            declared, path = homes[loose]
            return declared if loose else name, path, elsewhere, bool(sent) or bool(found)
    return None


def declares(path, source, names):
    """Whether the file may declare one of the names."""
    wanted = _Names(names)
    return bool(wanted) and wanted.may_be_declared_in(path, source.lower().encode("utf-8"))


def _declared(wanted, path, contents, name):
    """The name as the file declares it, or an empty text."""
    if match := wanted.keyword.search(contents.lower()):
        return re.findall(rb"[\w$]+|[^\x00-\x7f]+", contents[match.start():match.end()])[-1].decode("utf-8", "replace")
    found = question_focus.definitions(path, contents.decode("utf-8", "replace"))
    return next((definition.leaf for definition in found if question_focus.same_name(definition.leaf, name)), "")


class Ranking(NamedTuple):
    files: list[str]  # the ones that share words with the question, best first
    homes: int = 0  # how many declare a name exactly as the question writes it
    absent: bool = False  # no file writes any of the names
    alike: frozenset = frozenset()  # declare only another spelling of a name, such as `default` for `Default`


def ranked(index, paths, question, names=(), *, relevant=_RELEVANT):
    """Order the files a question is about.

    Rare words weigh more, a word in the path weighs more than one in the text, and a file that declares a name the
    question writes comes before all of that. `relevant` is the share of the best score below which a file is left out.
    """
    entries = {path: index.entries[path] for path in paths}
    stems = {question_focus._stem(term).encode("ascii") for term in question_focus.focus_terms(question)}
    stems = sorted(stem for stem in stems if len(stem) >= 3)[:_MAX_TERMS]
    wanted = _Names(names or question_focus.named_words(question))
    if not (stems or wanted) or not _scannable(entries):
        return Ranking([])
    declared, counts, frequency, absent = {}, {}, dict.fromkeys(stems, 0), bool(wanted)
    try:
        for path, contents in snapshots.scan(index, entries, _deadline()):
            lowered, folded, row = contents.lower(), path.casefold().encode("utf-8"), {}
            if wanted and wanted.written_in(lowered):
                absent = False
                if wanted.may_be_declared_in(path, lowered):
                    declared[path] = 0 if wanted.literal.search(contents) else 1  # `quote` before `_Quote`
            for stem in stems:
                if seen := min(lowered.count(stem), _MAX_COUNT) + (2 * _MAX_COUNT if stem in folded else 0):
                    row[stem] = math.log2(1 + seen)
                    frequency[stem] += 1
            counts[path] = row
    except ValueError:
        return Ranking([])
    weight = {stem: math.log((1 + len(entries)) / n) for stem, n in frequency.items() if n}
    scores = {path: sum(weight[stem] * seen for stem, seen in row.items()) for path, row in counts.items()}
    enough = relevant * max(scores.values(), default=0)
    best = [path for path, score in scores.items() if path in declared or score > 0 and score >= enough]
    best.sort(key=lambda path: (declared.get(path, 2), -scores[path]))  # ties keep the given order
    alike = frozenset(path for path, loose in declared.items() if loose)
    return Ranking(best, sum(not loose for loose in declared.values()), absent, alike)
