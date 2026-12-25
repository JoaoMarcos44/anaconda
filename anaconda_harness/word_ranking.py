"""Rank the files of a scope by the words of a question that names no code: "como as chaves expiram?".

A word counts at the start of a part of a name, so `port` finds `portNumber` and not `support`. Its ending does not
matter: `expired` finds `expireIfNeeded`. The usual terms of programming in Portuguese and Spanish also look for their
name in English, because most code is written in it. Everything is read locally, and only paths and scores are kept.
"""
from __future__ import annotations

import json
import math
import time
from collections import Counter
from functools import cache
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import question_focus, review_order, snapshot

_SECONDS = 4.0
_MOST_BYTES = 64 * 1024 * 1024
_MOST_TERMS = 12
LONG = 20_000  # bytes: a word says less in a file longer than this
_TIMES_LONGER = 5
_MOST_SEEN = 40
_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_LATIN = """amentos amento imentos imento acoes acao icoes icao coes cao oes ao mente idades idade ados adas ado ada idos idas ido ida ando endo indo aram eram
    iram ar er ir am em as os es ciones cion iones ion izar izado izada izados izadas iza a o e s""".split()
_ENGLISH_ENDINGS = "ations ation itions ition ions ion ings ing ed ments ment ity ly izes ized izing es e s".split()
_LATIN_ENDINGS, _ENDINGS = (tuple(sorted(found, key=len, reverse=True)) for found in (_LATIN, _ENGLISH_ENDINGS))
_LATIN_WORDS = re.compile(r"(?i)\b(?:como|onde|quando|qual|quais|quem|que|por|para|de|do|da|dos|das|os|as|um|uma|el|los|las|una|del|donde|cuando|cual|quien|se|na|no|em|en)\b|[ãõçáéíóúâêô]")
_CONTENT = frozenset({"loop", "import", "package", "async", "match", "type", "union", "module", "yield"})  # keywords that a question can be about


# The beginnings in the table that lost their last letter, for a query that a person reads.
_CUT = frozenset("authoriz combin compar compil decid decod duplicat encod expir generat pars restor rotat sampl schedul translat".split())


class _Words(NamedTuple):
    english: dict[str, list[str]]  # the root of a word in Portuguese or Spanish: the beginnings of names in English that say the same
    short: dict[str, list[str]]  # a word in English: the short forms that names use, such as `cfg`
    noise: frozenset[str]  # words that say nothing about the subject


@cache
def _words():
    data = json.loads(Path(__file__).with_name("question_words.json").read_text(encoding="utf-8"))
    return _Words(data["english"], data["short"], frozenset(data["noise"]))


def _root(word, latin=False):
    """The part of a word that its forms share: `expired`, `expires` and `expiration` give `expir`."""
    for ending in _LATIN_ENDINGS if latin else _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            if ending in {"a", "e", "o"}:
                return word[:-1] + "+"
            word = word[:-len(ending)]
            break
    else:
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
    return word[:-1] if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "aeiouls" else word


def groups(question):
    """The words of a question that say what it is about, each with the beginnings of names that match it."""
    found, words, latin = {}, _words(), len(_LATIN_WORDS.findall(question)) > 1
    keywords = _CONTENT.intersection(re.findall(r"\w+", question.casefold()))
    written = {word for word in re.findall(r"[A-Za-z]\w{2,}", question) if re.search(r"[a-z][A-Z]", word)}  # `PubSub`
    for term in sorted(question_focus.focus_terms(question) - words.noise | keywords):
        if not term.isascii() or len(term) < 3:
            continue
        root = _root(term, latin)
        names = {root, *words.short.get(root.removesuffix("+"), ()), *words.short.get(term, ())}
        if term.endswith(("ies", "ied")) and len(term) > 5:
            names.add(term[:-3] + "y")  # `retries` finds `retryCount`
        for size in range(len(term), 2, -1):
            if english := words.english.get(term[:size]):
                # A short entry only matches a word of nearly its size: `cor` is not `corrigir`.
                if len(term) - size <= 2 * size - 4:
                    names.update(english)
                break
        names.update(word for word in written if word.casefold() == term)
        found.setdefault(root, tuple(sorted(names)))
    return dict(list(found.items())[:_MOST_TERMS])


def in_english(query):
    """The query with the usual names in English in place of the words in Portuguese or Spanish, or None without any."""
    words, table, found, changed = query.split(), _words(), [], False
    for word in words:
        folded = question_focus._ascii(word).casefold()
        size = next((size for size in range(len(folded), 2, -1) if folded[:size] in table.english), 0)
        if size and len(folded) - size <= 2 * size - 4:
            name = table.english[folded[:size]][0]
            name = "notify" if name == "notif" else name + "e" if name in _CUT else name
            found.append(name)
            changed = changed or name != folded
        elif folded not in question_focus._FOCUS_STOPWORDS and len(folded) > 2 or len(words) == 1:
            found.append(word)
    return " ".join(found) if changed and all(word.isidentifier() for word in words) else None


class Matcher:
    """Counts the words of a question in a text."""

    def __init__(self, question):
        self.names = groups(question)
        self.patterns = {root: re.compile(_pattern(names)) for root, names in self.names.items()}
        self.plain = {root: tuple(name.removesuffix("+").lower().encode() for name in names) for root, names in self.names.items()}

    def __bool__(self):
        return bool(self.names)

    def count(self, contents):
        """{root: times} for the bytes of a text."""
        lowered = contents.lower()
        return {root: seen for root, pattern in self.patterns.items() if any(name in lowered for name in self.plain[root])
                if (seen := _seen(pattern, contents))}


def _pattern(names):
    """`expir` in `expireKey`, `isExpired` and `KEY_EXPIRED`. A final `+` asks for one more letter: `them+` finds `theme`."""
    forms = []
    for name in (*names, *(name[:-1] + "ie" for name in names if len(name) > 4 and name.endswith("y") and name[-2] not in "aeou")):  # and `retry` finds `MAX_RETRIES`
        if not name.islower():
            forms.append(name)
            continue
        name, more = name.removesuffix("+"), "(?=[A-Za-z])" if name.endswith("+") else ""
        forms += [rf"(?<![A-Za-z]){name}{more}", name.capitalize() + more, rf"(?<![A-Z]){name.upper()}{more}"]
    return "|".join(forms).encode()


def _seen(pattern, contents):
    seen = 0
    for _ in pattern.finditer(contents):
        seen += 1
        if seen == _MOST_SEEN:
            break
    return seen


def _weights(frequency, number):
    """How rare each word is."""
    return {root: math.log((1 + number) / (0.5 + seen)) for root, seen in frequency.items() if seen}


def relevance(counts, weight, size, long):
    """How much a text is about the words: rare ones weigh more, repeated ones add less each time, long texts need more."""
    room = 0.7 + 0.3 * min(size / long, _TIMES_LONGER)
    return sum(weight[root] * seen * 2.2 / (seen + 1.2 * room) for root, seen in counts.items() if root in weight)


def named(matcher, weight, name):
    """How much a name says the words. A longer name says less about each one."""
    parts = len(_PARTS.findall(name)) or 1
    return sum(weight.get(root, 0) for root in matcher.count(name.encode("utf-8"))) * (1 + 1 / parts)


class Ranked(NamedTuple):
    files: list[tuple[str, float]]  # best first
    words: dict[str, frozenset[str]]  # {path: the roots that the file has}
    matcher: Matcher
    weight: dict[str, float]  # {root: how rare it is among the files}


def _title(file):
    """The name of a file, or of its folder when every folder has a file with this name."""
    return file.parent.name if file.stem in {"__init__", "index", "mod", "lib", "main"} and file.parent.name else file.stem


def ranked(index, known, question):
    """The files that a question is about. None when there is nothing to look for, or no time to read them."""
    matcher, tests = Matcher(question), re.search(r"(?i)(?<![/\w])(?:tests?|testes?|testad\w+|testar|specs?|pruebas?)\b", question) is not None
    if not matcher:
        return None
    own, deadline, used, entries = review_order._own_names(list(known)), time.monotonic() + _SECONDS, 0, {}
    group = {path: review_order._group(path, own) for path in known}
    for path in sorted(known, key=lambda path: (group[path], path)):
        if (used := used + known[path].size) > _MOST_BYTES:
            break
        entries[path] = known[path]
    counts, frequency = {}, Counter()
    try:
        for path, contents in snapshot.scan(index, entries, deadline):
            file = PurePosixPath(path)
            titled, around = matcher.count(_title(file).encode("utf-8")), matcher.count("/".join(file.parts[:-1]).encode("utf-8"))
            if (seen := matcher.count(contents)) or titled or around:
                counts[path] = seen, titled, around, len(contents)
                frequency.update(seen.keys() | titled.keys())
    except (ValueError, OSError):
        return None
    weight, scores = _weights(frequency, len(entries)), {}
    total = sum(weight.values()) or 1
    for path, (seen, titled, around, size) in counts.items():
        score = relevance(seen, weight, size, LONG) + 1.5 * named(matcher, weight, _title(PurePosixPath(path)))
        score += 0.4 * sum(weight.get(root, 0) for root in around)
        covered = sum(weight.get(root, 0) for root in seen.keys() | titled.keys()) / total
        scores[path] = score * covered ** 0.25 * (1 if tests else (1, 0.6, 0.35, 0.35)[group[path]])
    return Ranked(sorted(((path, score) for path, score in scores.items() if score > 0), key=lambda item: (-item[1], item[0])),
                  {path: frozenset(seen.keys() | titled.keys()) for path, (seen, titled, _, _) in counts.items()}, matcher, weight)
