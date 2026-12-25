"""The lines that give a value to a name, for `qual é a porta padrão?` and `how many files can be open?`.

A constant has one short line, often in a file with little else, so the search for words prefers the functions that use it.
Here the names that receive a literal value are compared with the subject of the question and with the kind of value that it asks for.
"""
from __future__ import annotations

import math
import time
from collections import Counter
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import review_order, snapshot, word_ranking

_SECONDS = 2.0
_MOST, _MOST_IN_FILE = 6, 3
_ENOUGH, _CLOSE = 1.3, 0.75
_LONG_LINE = 400
_COMMENT = re.compile(rb"^\s*(?:#(?!define)|//|/?\*|--|\"\"\")")
# `NAME = 12`, `const NAME: usize = 2_097_152`, `"port" => "4000"`, `max: Int = 5,` and `#define NAME 24`.
_VALUE = re.compile(
    rb"^[ \t]*(?:#[ \t]*define[ \t]+(?P<macro>\w{1,80})[ \t]+|(?:(?:[\w<>\[\]?,.*&@]|::){1,40}[ \t]+){0,6}[\"':]?(?P<name>[A-Za-z_$][\w$-]{0,80})[\"']?[ \t]*(?::[ \t]*[\w<>\[\].?&*]{1,60})?[ \t]*(?:=>|:=|=(?!=)|:|,(?=[ \t]*(?:\d|Integer|ENV\b)))[ \t]*)"
    rb"(?P<value>[-+(]*\d[^\n]{0,80}|[\"'`][^\"'`\n]{0,120}[\"'`]|(?:true|false|True|False)\b|[^\n]{0,60}\b(?:ENV\b|environ\b|getenv|process\.env|import\.meta\.env|Getenv|env::var)[^\n]{0,100}|(?:TimeSpan|Duration|time\.|std::chrono|chrono::|datetime\.|timedelta|\w+\.(?:seconds|minutes|ofSeconds))[^\n]{0,80})")
# What the question asks for, and how a name says it. These words say little about the subject.
_KINDS = tuple((re.compile(rf"(?i)\b(?:{asked})\b"), tuple(names.split())) for asked, names in (
    (r"padr(?:ão|ao|ões|oes)|defaults?|por omissão|predeterminad[oa]", "default"),
    (r"m[aá]xim[oa]s?|limites?|limits?|maximum|max|at most|up to", "max limit most"),
    (r"m[ií]nim[oa]s?|minimum|at least|pelo menos", "min least"),
    (r"quant[oa]s|how many|(?:n[uú]meros?|numbers?)(?=\s+(?:\w+\s+)?(?:de|of)\b)|quantidade|count|cu[aá]nt[oa]s", "count num max limit"),
    (r"quanto tempo|how long|tempo|prazo|timeout|segundos|seconds|dura(?:ção|cao|tion)|delay|intervalo|interval|cu[aá]nto tiempo", "timeout time duration delay second interval deadline ttl wait millis"),
    (r"tamanhos?|sizes?|how (?:big|large)|bytes|[kmg]i?b|comprimento|length|tama[nñ]o", "size len bytes"),
))
_ASKS = re.compile(r"(?i)\b(?:qua(?:l|is)|what|which|cu[aá]l(?:es)?|quant[oa]s?|how (?:many|much|long|big|large|deep)|cu[aá]nt[oa]s?|onde (?:fica|est[aá]|defin\w+|configur\w+|mud\w+)|where (?:is|are|do|can)|"
                   r"(?:mais|maior(?:es)?) (?:de|que)|pass(?:ar?|a|e) (?:de|dos)|over|above|more than)\b")
_QUOTED = re.compile(rb"[\"'`]\D")
_SETTINGS = re.compile(r"(?i)(?:config|default|option|setting|constant|params?)")
_SHORT = {"number": ("num",), "string": ("str",), "length": ("len",), "index": ("idx",), "value": ("val",), "request": ("req",), "response": ("resp",), "object": ("obj",), "second": ("sec",), "milli": ("ms",)}
_OTHERS = re.compile(r"(?i)\b(?:qua(?:l|is)|quant[oa]s?|what|which|how|many|much|long|big|large|deep|acontece\w*|happens?|passar?|exced\w+|podem?|fica[mr]?|est[aá]o?|sao|são|valor(?:es)?|values?|usad[oa]s?|used?|mant[eé]m|keeps?|guardam?|returns?|devolv\w+|onde|where|can)\b")
_FILES = re.compile(r"(?i)\b(?:arquivos?|files?|archivos?)\b")  # the search for words leaves it out
_NUMBER = re.compile(r"(?<![\w.])(\d{2,9})(?![\w.]|\s*(?:linhas?|lines?)\b)|(?<![\w.])(\d{1,9})(?=\s?(?:[kmg]i?b|bytes|ms|s|segundos|seconds|minutos|minutes)\b)", re.IGNORECASE)


class Value(NamedTuple):
    path: str
    lines: tuple[int, ...]  # the comment above it goes too
    score: float
    whole: bool = False  # whether the line, the ones beside it or its file have every word of the subject


class _Asked(NamedTuple):
    subject: dict[str, tuple[str, ...]]  # as `word_ranking.groups` gives them
    kinds: list[tuple[str, ...]]
    numbers: tuple[str, ...]


def asked(question: str) -> _Asked | None:
    """What the question wants the value of, or None when it asks for no value."""
    if len(question) > 300 or not _ASKS.search(question):
        return None
    kinds, numbers = [names for pattern, names in _KINDS if pattern.search(question)], tuple(dict.fromkeys(one or other for one, other in _NUMBER.findall(question)))
    if not kinds and not numbers:
        return None
    rest = question
    for pattern, _ in _KINDS:
        rest = pattern.sub(" ", rest)
    subject = word_ranking.groups(_OTHERS.sub(" ", rest))
    if _FILES.search(question):
        subject["file"] = ("file",)
    for word in re.findall(r"\b[a-z]{2}\b", rest.casefold()):  # `hz`, `db`
        if word not in _SHORT_WORDS:
            subject[word] = (word,)
    subject = {root: (*names, *(short for name in names for short in _SHORT.get(name, ()))) for root, names in subject.items()}
    return _Asked(subject, kinds, numbers) if subject else None


_SHORT_WORDS = frozenset("as os um el la lo is do be to in on of or an at by if it no so we me us my am go up da de do em na no ao as os se eu tu te ou ja so la ai vc un en es al del le les du kb mb gb ms".split())


class _Search(NamedTuple):
    names: dict[str, re.Pattern]  # {root: its pattern}
    kinds: list
    numbers: list
    wanted: list
    any: re.Pattern  # a line without any of the names is not compared

    def roots(self, text: bytes) -> set[str]:
        return {root for root, pattern in self.names.items() if pattern.search(text)}


def find(index, known, question: str) -> list[Value]:
    """The best lines, the best first. Tests and examples count less."""
    if (wanted := asked(question)) is None:
        return []
    search = _Search({root: re.compile(word_ranking._pattern(names)) for root, names in wanted.subject.items()}, [re.compile(word_ranking._pattern(names)) for names in wanted.kinds],
                     [re.compile(rb"(?<![\d.])" + number.encode() + rb"(?![\d.])") for number in wanted.numbers], wanted.kinds,
                     re.compile(word_ranking._pattern(dict.fromkeys(name for names in (*wanted.subject.values(), *wanted.kinds) for name in names))))
    own, deadline, rows, files = review_order._own_names(list(known)), time.monotonic() + _SECONDS, [], 0
    frequency: Counter[str] = Counter()
    entries = {path: known[path] for path in sorted(known, key=lambda path: (review_order._group(path, own), path))}
    try:
        for path, contents in snapshot.scan(index, entries, deadline):
            file = PurePosixPath(path)
            around, files = search.roots(f"{'/'.join(file.parts[-3:-1])}/{word_ranking._title(file)}".encode("utf-8")), files + 1
            if present := around | search.roots(contents):
                frequency.update(present)
                rows += _in_file(path, contents, search, around, (1, 0.7, 0.5, 0.5)[review_order._group(path, own)])
    except (ValueError, OSError):
        return []  # out of time: the usual search still answers
    weight = {root: math.log((1 + files) / (0.5 + seen)) + 0.2 for root, seen in frequency.items()}
    total = sum(weight.values()) or 1
    best: dict[str, list[Value]] = {}
    for path, lines, named, near, around, more, factor in rows:
        said = sum(weight[root] * (1 if root in named else 0.7 if root in around else 0.5) for root in named | near | around)
        value = Value(path, lines, factor * (2 * said / total + more), len(named | near | around) == len(search.names))
        best.setdefault(path, []).append(value)
    found = [value for values in best.values() for value in sorted(values, key=lambda value: -value.score)[:_MOST_IN_FILE]]
    found.sort(key=lambda value: (-value.score, value.path, value.lines))
    return [value for value in found[:_MOST] if value.score >= max(_ENOUGH, _CLOSE * found[0].score)]


def _in_file(path, contents, search, around, factor):
    lines, found = contents.split(b"\n"), []
    default = next((pattern for pattern, names in zip(search.kinds, search.wanted) if names == ("default",)), None)
    of_number, settings = any(names != ("default",) for names in search.wanted), _SETTINGS.search(word_ranking._title(PurePosixPath(path))) is not None
    for number, line in enumerate(lines, 1):
        if len(line) > _LONG_LINE or not search.any.search(line) or (match := _VALUE.match(line)) is None:
            continue
        name = match["macro"] or match["name"]
        if of_number and _QUOTED.match(match["value"]) or match["value"].rstrip(b"([{") == b"":
            continue
        named, of_kind = search.roots(name), sum(pattern.search(name) is not None or settings and pattern is default for pattern in search.kinds)
        if not named and not of_kind:
            continue
        first = number
        while first > max(1, number - 4) and _COMMENT.match(lines[first - 2]):
            first -= 1
        near = search.roots(b"\n".join([*lines[max(0, number - 4):number - 1], line[match.start("value"):], *lines[number:number + 3]]))
        if not named and not (around or near and of_kind == len(search.kinds)):
            continue
        more = 1.5 * of_kind / len(search.kinds) if search.kinds else 0
        more += len(named) == len(search.names)
        more += 1.5 * any(pattern.search(match["value"]) for pattern in search.numbers)
        more += 0.2 * (name.isupper() or match["macro"] is not None or b"const" in line or name.lower().startswith(b"default"))
        found.append((path, tuple(range(first, number + 1)), named, near, around, more, factor))
    return found
