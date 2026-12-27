"""Which files of a large scope a review reads first.

A review sends one batch. When the scope holds more than that, a batch of the smallest files would spend the request on
empty modules, fixtures and headers. This order reads the authorized files locally and puts the code with sensitive
operations first, then the other code, examples, tests and the files with next to no code. The marks are words, such as
`exec`, `SELECT` or `password`. They say where to look first, not that something is wrong.
"""
from __future__ import annotations

import math
import time
from collections import Counter
from dataclasses import replace
from itertools import islice
from pathlib import PurePosixPath

from . import lazy_re as re
from . import snapshot
from .planning import CRITICAL_WORDS, history_rank
from .privacy import privacy_flags

_SECONDS = 15.0  # a safety limit: `_MOST_BYTES` ends the reading long before
_MOST_BYTES = 24 * 1024 * 1024
_TRIVIAL_LINES = 6
_MANY_LINES = 200
_SMALL = 1_500  # bytes
_TRIVIAL = 4  # the last group
_ROUNDS = 8
_MARKS = tuple(re.compile(text) for text in (
    rb"\b(?:exec\w*|eval|system|popen|spawn\w*|shell_exec|passthru|subprocess|processbuilder|getruntime)\s*\(|command::new|exec\.command|\bchild_process\b",
    rb"\b(?:select|insert|update|delete)\b[^\n]{0,80}\b(?:from|into|set|where)\b|\.(?:query|execute|raw|prepare)\(",
    rb"\bpickle\b|unserialize|objectinputstream|yaml\.load|binaryformatter|marshal\.load|deserializ|json\.parse|fromjson|unmarshal",
    rb"\breq(?:uest)?\.\w|\bparams\[|\$_(?:get|post|request|cookie|files)\b|getparameter|@request|formdata|\bupload",
    rb"passw(?:or)?d|secret|\btoken|\bsession|cookie|\bjwt\b|credential|authoriz|permission|csrf|\blogin",
    rb"\b(?:md5|sha1|des|rc4|ecb|aes|hmac|cipher\w*|decrypt\w*|encrypt\w*|random|rand|verify)\s*\(",
    rb"\b(?:open|fopen|unlink|readfile|sendfile|send_file|realpath|chmod|symlink|rename|mkdir\w*|remove\w*)\s*\(|path\.join|new file\(|os\.open",
    rb"\b(?:socket|connect|listen|accept|bind|urlopen|fetch|curl_\w+)\s*\(|https?\.(?:get|request|newrequest)|requests\.\w+\(",
    rb"\b(?:memcpy|memmove|strcpy|strcat|sprintf|vsprintf|malloc|realloc|alloca|free|gets|sscanf)\s*\(|\bunsafe\b",
    rb"innerhtml|dangerouslysetinnerhtml|document\.write|\|\s*safe\b|html_safe|mark_safe|raw\(|redirect\w*\(",
))
# A command, a query or a path put together with a value. It counts twice.
_BUILT = re.compile(rb"\b(?:exec\w*|eval|system|popen|run|check_\w+|spawn\w*|command|query\w*|raw\w*|where|open|fopen|readfile\w*|sendfile|include|require|sprintf)\b"
                    rb"\s*\(?[^\n;]{0,80}?(?:[\"'\x60]\s*(?:\+|%|\.)\s*[\w$(]|\$\{?\w|#\{|\\\(|\{\w+\}|\bformat\w*!?\()|\bshell\s*=\s*true")
_CODE_LINE = re.compile(rb"(?m)^[ \t]*+(?!\r?$|//|#(?![ \t]*(?:define|if))|/?\*|--|<!--|(?:import|from|package|using|use|include|require)\b|[{}()\[\];,]++[ \t\r]*$)[^\r\n]")
_COMMENT_LINE = re.compile(rb"(?m)^[ \t]*+(?://|--|#(?![ \t]*(?:define|if|include)))[^\n]*+$")
_ASIDE = frozenset({"example", "examples", "sample", "samples", "demo", "demos", "benchmark", "benchmarks", "bench", "benches", "docs", "doc", "vendor",
                    "vendored", "third_party", "thirdparty", "external", "deps", "node_modules", "dist", "build", "generated", "gen", "locales", "locale", "i18n", "scripts", "tools"})
_TOOLING = frozenset({".sql", ".sh", ".bash", ".bat", ".cmd", ".ps1", ".gradle", ".cmake", ".mk", ".rake"})
_TOOL_NAME = re.compile(r"(?i)(?:makefile|dockerfile|rakefile|gemfile|cmakelists\.txt|setup\.py|conftest\.py|.*\.gradle\.kts)$")
_TESTS = frozenset({"testfixtures", "test", "tests", "spec", "specs", "__tests__", "__mocks__", "testing", "testdata", "fixtures", "fixture", "mocks", "androidtest"})
_TEST_NAME = re.compile(r"(?:^|[._-])(?:test|tests|spec|mock)(?:[._-])|(?:Test|Tests|Spec|TestCase|IT)$")
_ASIDE_NAME = re.compile(r"(?:Benchmark|Example|Demo|Sample)s?$")
_MARKUP = frozenset({".html", ".htm", ".css", ".scss", ".sass", ".less", ".svg", ".md", ".json", ".yml", ".yaml", ".toml", ".xml", ".txt", ".d.ts"})


def _folders(path):
    return set(path.casefold().split("/")[:-1])


def _own_names(paths):
    """The folder names that hold nearly all the code. `samples` is the project itself in a repository of samples."""
    everything = _ASIDE | _TESTS
    code = [path for path in paths if _group(path, everything) == 0]
    tested = [path for path in code if not _folders(path) & _TESTS] or code
    held = Counter(name for path in tested for name in _folders(path) & everything)
    return frozenset(name for name, number in held.items() if number * 10 >= 9 * len(tested))


def _group(path, own=frozenset()):
    """0 for the code of the project, 1 for examples and third parties, 2 for build files, markup and settings, 3 for tests."""
    file, folders = PurePosixPath(path), _folders(path) - own
    if folders & _TESTS or any(part.endswith(("Tests", "Test")) for part in file.parts[:-1]) or _TEST_NAME.search(file.stem) or _TEST_NAME.search(file.name):
        return 3
    if file.suffix.casefold() in _MARKUP | _TOOLING or _TOOL_NAME.match(file.name):
        return 2
    return 1 if folders & _ASIDE or _ASIDE_NAME.search(file.stem) else 0


def is_test(path):
    """Whether a path looks like a test in any language: `a_test.go`, `ATest.java`, `a.spec.ts`, `tests/a.py`."""
    return _group(path) == 3


def _without_comments(contents):
    """The text without `/* ... */` and lines that are only a comment: a license says nothing about the code."""
    kept, position = [], 0
    while (start := contents.find(b"/*", position)) >= 0 and (end := contents.find(b"*/", start + 2)) >= 0:
        kept.append(contents[position:start])
        position = end + 2
    return _COMMENT_LINE.sub(b"", b"".join((*kept, contents[position:])))


def trivial(contents: bytes) -> bool:
    """Overview ranking needs only the trivial flag, never a full review score."""
    if next(islice(_CODE_LINE.finditer(contents), _TRIVIAL_LINES - 1, None), None) is not None:
        return False
    return _score("", contents)[0]


def _score(path, contents):
    """(whether the file has next to no code, how much sensitive code it seems to have)."""
    lowered = _without_comments(contents).lower()
    lines, score = sum(1 for _ in islice(_CODE_LINE.finditer(contents), _MANY_LINES)), 0.0
    for mark in _MARKS:
        if seen := len(mark.findall(lowered)):
            score += 1 + min(math.log2(seen), 3) / 4
    if seen := len(_BUILT.findall(lowered)):
        score += 2 + min(math.log2(seen), 3) / 4
    trivial = lines < _TRIVIAL_LINES and not score
    score += any(word in path.casefold() for word in CRITICAL_WORDS)
    return trivial, score + lines / 100


def ordered(index, paths, history, scores) -> list[str] | None:
    """The files of a scope larger than one capture, best first. `scores` keeps what was read for the next selection.

    The same commit always gives the same order: the limit is a number of bytes, and the code of the project is read first.
    Past the time limit, the caller keeps the order that reads no file.
    """
    entries = {path: index.entries[path] for path in paths}
    own = _own_names(paths)
    group = {path: _group(path, own) for path in paths}
    first = sorted(entries, key=lambda path: (group[path], path))
    if not scores:
        deadline, chosen, used = time.monotonic() + _SECONDS, {}, 0
        for path in first:
            if (used := used + entries[path].size) > _MOST_BYTES:
                break
            chosen[path] = entries[path]
        try:
            for path, contents in snapshot.scan(index, chosen, deadline):
                if time.monotonic() >= deadline:
                    return None
                scores[path] = _score(path, contents)
        except (ValueError, OSError):
            return None

    def key(path):
        entry = entries[path]
        trivial, score = scores.get(path, (False, 0.0))
        # A long file takes the place of others in the batch, so the marks weigh less in it.
        weight = score / math.sqrt(max(entry.size, _SMALL) / _SMALL)
        return history_rank(path, entry, history), _TRIVIAL if trivial else group[path], -weight, entry.size, path

    return sorted(entries, key=key)


def without_secrets(index, paths, read):
    """(capture, the paths left, how many files stayed out): a possible secret does not block an automatic batch."""
    withheld, paths = 0, list(paths)
    for _ in range(_ROUNDS):
        captured = read(index, paths)
        flagged = {path for path, source in captured.files.items() if privacy_flags({path: source})}
        if not flagged:
            return captured, withheld
        withheld += len(flagged)
        paths = [path for path in paths if path not in flagged]
    return replace(captured, files={path: source for path, source in captured.files.items() if path not in flagged}), withheld
