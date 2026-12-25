"""The lines that a question cites: "o que fazem as linhas 20 a 60 de src/a.py?" sends those lines, and not the outline of the file.

A line inside a function keeps the usual answer, which is the whole function with what it uses. Lines that cross functions, or that
no function has, such as the imports and the constants, go as they are, under the headers that contain them.
"""
from __future__ import annotations

from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, question_focus, snapshot
from .chat_context import SourceContext
from .context_callers import _shown
from .question_target import _JAVA_FRAME, _SOURCE_SUFFIXES
from .question_usage import _folded
from .slicing import physical_lines

_LONGEST = 400
_MOST_TEXT = 2_000
_MOST_LINES = 400
_MOST_CITED = 4
_OF_THE_ANSWER = 30
_AROUND = 2
_AROUND_ONE = 8
_MOST_HEADERS = 6
_LINES = r"(?:linhas?|lines?|lineas?|zeilen?|lignes?)"
_RANGE = r"(\d{1,7})(?:\s*(?:-|–|\b(?:a|ate|e|to|through|until|and|y|al?|bis)\b)\s*(?:a\s+)?(?:linha\s+|line\s+)?(\d{1,7}))?(?![\w.])"
_FILE = r"(`[^`\n]+`|\"[^\"\n]+\"|[\w@+\-./\\]*\w\.[a-z]\w{0,11})(?![\w/\\])"
_IN = r"(?:d[eoa]|em|n[oa]|in|of|from|on|del?|du|von|aus)\s+(?:(?:o|the|el|arquivo|file|archivo|modulo|module)\s+){0,2}"
_THE = r"(?:(?:a|as|the|la|las)\s+)?"
_LINES_OF = re.compile(rf"\b{_THE}{_LINES}\s+{_RANGE}\s+{_IN}{_FILE}")
_FILE_LINES = re.compile(rf"{_FILE}\s*[,(]?\s*(?:(?:n[ao]s?|at|on|in|as?|the|e|and)\s+){{0,2}}{_LINES}\s+{_RANGE}\)?")
_LINES_ALONE = re.compile(rf"\b{_THE}{_LINES}\s+{_RANGE}")
_TRACE = re.compile(r"\bfile\s+\"[^\"\n]+\",\s*line\b")
# The numbers never give digits back: `a.py:307:12` of a compiler is not line 30.
_CITED = re.compile(r"(`[^`\n]+`|[\w@+\-./]*\w\.[A-Za-z]\w{0,11}|(?<=[`\"])):(\d{1,7}+)(?:-(\d{1,7}+))?+(?!\d|[\w:.]\w)")


_WINDOWS_LINES = re.compile(r"(?<![\w\\/:])\.?[\w@+\-./\\]{0,200}\\[\w@+\-.]{1,120}:\d{1,7}-\d{1,7}(?![\w-])")


class _Cited(NamedTuple):
    path: str
    first: int
    last: int | None


def _numbers(first, last):
    first, last = int(first), int(last) if last else None
    return (last, first) if last is not None and last < first else (first, last)


def _reference(path, first, last):
    """`a.py:20-60`, and `a.py:20-20` for a line written in words, which is surely one of the file."""
    first, last = _numbers(first, last)
    return f"{path}:{first}-{first if last is None else last}"


def marked(question: str, sent: SourceContext | None = None) -> str:
    """The question with its lines written as `src/a.py:20-60`. Only the search for the sources reads this copy.

    Without a file, the lines belong to the one that the conversation is about, when they are not among the sent ones.
    """
    if len(question) > _LONGEST or "\n" in question.strip() or _TRACE.search(folded := _folded(question)):
        return question
    for pattern, path, first, last in ((_LINES_OF, 3, 1, 2), (_FILE_LINES, 1, 2, 3)):
        if match := pattern.search(folded):
            name = question[match.start(path):match.end(path)]
            if not name.strip("`\"").casefold().endswith(tuple(_SOURCE_SUFFIXES)):
                continue
            return f"{question[:match.start()]}{_reference(name, match[first], match[last])}{question[match.end():]}"
    if "\\" in question:
        question = _WINDOWS_LINES.sub(lambda match: match[0].replace("\\", "/"), question)
    if sent is None or not sent.paths or len(sent.paths) > 1 and f"@@ {sent.paths[0]} (alvo)" not in sent.text or (match := _LINES_ALONE.search(folded)) is None or re.search(rf"\b{_FILE}", folded):
        return question
    rows = sent.lines_by_path[0][1]
    first, last = _numbers(match[1], match[2])
    # `explique a linha 3` can count the lines of the answer, and `reescreva em 5 linhas` has the number before the word.
    if rows is None or (last or first) <= _OF_THE_ANSWER or set(range(first, (last or first) + 1)) <= set(rows):
        return question
    return f"{question[:match.start()]}{_reference(f'`{sent.paths[0]}`', match[1], match[2])}{question[match.end():]}"


def _cited(question, paths):
    """The references of the question whose file the scope has exactly once. A longer text is a trace or code, with routes of their own."""
    found = []
    if len(question) > _MOST_TEXT:
        return found
    for match in _CITED.finditer(question):
        name = match[1].strip("`").replace("\\", "/").removeprefix("./")
        known = [path for path in paths if path == name or path.endswith("/" + name)]
        if name and len(known) == 1:
            found.append(_Cited(known[0], *_numbers(match[2], match[3])))
    return found[:_MOST_CITED]


def _headers(lines, first):
    """The lines above with less indentation, up to the one of the class or of the block that contains the cited ones."""
    found, width = [], next((len(line) - len(line.lstrip()) for line in lines[first - 1:first + 20] if line.strip()), 0)
    for number in range(first - 1, 0, -1):
        if width == 0 or len(found) == _MOST_HEADERS:
            break
        line = lines[number - 1]
        if line.strip() and (indent := len(line) - len(line.lstrip())) < width:
            found.append(number)
            width = indent
    return found


def _rows(item, lines, definitions):
    """The numbers to send, whether the usual route for a function answers better, and where the cited lines end."""
    one = item.last in (None, item.first)
    last = min(item.last or item.first, len(lines), item.first + _MOST_LINES - 1)
    crossed = [d for d in definitions if d.start <= last and d.last >= item.first]
    if len(crossed) == 1 and crossed[0].start <= item.first and last <= crossed[0].last:
        return None
    around = _AROUND_ONE if one else _AROUND
    rows = set(range(max(1, item.first - around), min(len(lines), last + around) + 1))
    for definition in crossed:
        rows.update(range(definition.first, definition.signature_end + 1))
    return rows | set(_headers(lines, item.first)), last


def select(index, revision, budget, question):
    """The cited lines, or None when the question cites none or all of them are inside one function."""
    cited = _cited(question, index.resolution_paths)
    if not cited or not any(item.last or len(cited) == 1 for item in cited) or _JAVA_FRAME.search(question) or (
            "\n" in question.strip() and not any(item.last for item in cited)):
        return None  # a trace has its own route
    blocks, notes, by_path, usual = [], [], {}, 0
    for item in cited:
        text = snapshot.read_inventory(index, [item.path]).files.get(item.path) if item.path in index.entries else (
            snapshot.oversized_text(index, item.path, snapshot.MAX_EXCERPT_FILE_BYTES)[0])
        if text is None:
            return None  # the usual route says why the file cannot be read
        chat_context._refuse_secrets({item.path: text})
        lines = physical_lines(text)
        if item.first > len(lines):
            if item.last is None:
                return None
            raise ValueError(f"{_shown(item.path)} vai até a linha {len(lines)}, e a pergunta cita a linha {item.first}.")
        found = _rows(item, lines, question_focus.definitions(item.path, text))
        if found is None:
            usual += 1
            continue
        rows, last = found
        by_path.setdefault(item.path, (lines, set()))[1].update(rows)
        notes.append(f"{_shown(item.path)}:{item.first}" + (f"-{last}" if last > item.first else ""))
    if not by_path or usual:
        return None
    note = f"linhas citadas na pergunta: {', '.join(notes)}"
    room, left = budget - len(note.encode("utf-8")) - 200, []
    for path, (lines, rows) in by_path.items():
        numbers = sorted(rows)
        while numbers:
            block = chat_context._numbered_source("linhas citadas", {"path": path, "lines": [(n, lines[n - 1]) for n in numbers]})
            if len(block.encode("utf-8")) + 1 <= room:
                break
            numbers = numbers[:len(numbers) * 3 // 4]
        if not numbers:
            return None
        if len(numbers) < len(rows):
            left.append(f"{_shown(path)}:{numbers[-1] + 1}")
        room -= len(block.encode("utf-8")) + 1
        blocks.append((path, tuple(numbers), block))
    if left:
        note += f"\nas linhas não cabem todas nas fontes. Ficaram de fora a partir de: {', '.join(left)}"
    return SourceContext(revision, tuple(path for path, *_ in blocks), "\n".join([note, *(block for *_, block in blocks)]), notes=tuple(note.splitlines()),
                         lines_by_path=tuple((path, numbers) for path, numbers, _ in blocks))
