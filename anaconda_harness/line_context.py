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
from .question_target import _Frame, _InvalidTraceLine, _JAVA_FRAME, _QUOTED_REFERENCE, _SOURCE_SUFFIXES, _TraceFrame, _question_frames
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
_FILE = r"""(`[^`\n]+`|"[^"\n]+"|(?<!\w)'[^'\n]+'|[\w@+\-./\\]*\w\.[a-z]\w{0,11})(?![\w/\\])"""
_IN = r"(?:d[eoa]|em|n[oa]|in|of|from|on|del?|du|von|aus)\s+(?:(?:o|the|el|arquivo|file|archivo|modulo|module)\s+){0,2}"
_THE = r"(?:(?:a|as|the|la|las)\s+)?"
_LINES_OF = re.compile(rf"\b{_THE}{_LINES}\s+{_RANGE}\s+{_IN}{_FILE}")
_FILE_LINES = re.compile(rf"{_FILE}\s*[,(]?\s*(?:(?:n[ao]s?|at|on|in|as?|the|e|and)\s+){{0,2}}{_LINES}\s+{_RANGE}\)?")
_LINES_ALONE = re.compile(rf"\b{_THE}{_LINES}\s+{_RANGE}")
_TRACE = re.compile(r"\bfile\s+\"[^\"\n]+\",\s*line\b")
# The numbers never give digits back: `a.py:307:12` of a compiler is not line 30.
_CITED = re.compile(_FILE + r":(\d{1,7}+)(?:-(\d{1,7}+))?+(?!\d|[\w:.]\w)", re.IGNORECASE)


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


def _quoted_range(match):
    """Move the line numbers in "file name.py:20-60" outside the quotes, preserving the literal file name."""
    path, _, span = match[0][1:-1].rpartition(":")
    if path.casefold().endswith(tuple(_SOURCE_SUFFIXES)) and re.fullmatch(r"\d{1,7}-\d{1,7}", span):
        quote = match[0][0]
        return f"{quote}{path}{quote}:{span}"
    return match[0]


def marked(question: str, sent: SourceContext | None = None) -> str:
    """The question with its lines written as `src/a.py:20-60`. Only the search for the sources reads this copy.

    Without a file, the lines belong to the one that the conversation is about, when they are not among the sent ones.
    """
    if len(question) > _LONGEST or "\n" in question.strip() or _TRACE.search(folded := _folded(question)):
        return question
    for pattern, path, first, last in ((_LINES_OF, 3, 1, 2), (_FILE_LINES, 1, 2, 3)):
        if match := pattern.search(folded):
            name = question[match.start(path):match.end(path)]
            if not name.strip("`\"'").casefold().endswith(tuple(_SOURCE_SUFFIXES)):
                continue
            return f"{question[:match.start()]}{_reference(name, match[first], match[last])}{question[match.end():]}"
    if ":" in question and "-" in question:
        question = _QUOTED_REFERENCE.sub(_quoted_range, question)
    if "\\" in question:
        question = _WINDOWS_LINES.sub(lambda match: match[0].replace("\\", "/"), question)
    if sent is None or not sent.paths or len(sent.paths) > 1 and f"@@ {sent.paths[0]} (alvo)" not in sent.text or (match := _LINES_ALONE.search(folded)) is None or re.search(rf"\b{_FILE}", folded):
        return question
    rows = sent.lines_by_path[0][1]
    first, last = _numbers(match[1], match[2])
    # `explique a linha 3` can count the lines of the answer, and `reescreva em 5 linhas` has the number before the word.
    if rows is None or (last or first) <= _OF_THE_ANSWER or set(rows).issuperset(range(first, (last or first) + 1)):
        return question
    return f"{question[:match.start()]}{_reference(f'`{sent.paths[0]}`', match[1], match[2])}{question[match.end():]}"


def _references(question: str) -> tuple[_Cited, ...]:
    """Keep both ends when comparing turns. Trace frames remember only the first line."""
    if len(question) > _MOST_TEXT:
        return ()
    items = []
    for match in _CITED.finditer(question):
        name = match[1][1:-1] if match[1][0] in "`\"'" else match[1]
        items.append(_Cited(name.replace("\\", "/").removeprefix("./"), *_numbers(match[2], match[3])))
    return tuple(items)


Locations = tuple[_TraceFrame | _Cited, ...]


def locations(question, paths) -> Locations | None:
    """A trace remembers its frame order. Explicit and quoted ranges also need both endpoints."""
    if not paths:
        return None
    references = _references(question)
    if any(isinstance(path, _Frame) for path in paths):
        return (*_question_frames(question), *references)
    return references or None


def _cited(question, paths):
    """The references whose file the scope has exactly once."""
    found = []
    for item in _references(question):
        known = [path for path in paths if path == item.path or path.endswith("/" + item.path)]
        if len(known) == 1:
            found.append(item._replace(path=known[0]))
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


def _rows(item, lines, definitions, budget, *, prefer_function):
    """Optional headers and neighbors around the cited range. A single function can take its usual route."""
    one = item.last == item.first
    last = min(item.last, item.first + _MOST_LINES - 1)
    crossed = [d for d in definitions if d.start <= last and d.last >= item.first]
    if prefer_function and len(crossed) == 1 and crossed[0].start <= item.first and item.last <= crossed[0].last:
        # A large function can be reduced to just its signature by the regular route, losing the cited statement.
        start, end = crossed[0].start, crossed[0].last
        if end - start < _MOST_LINES and len("\n".join(lines[start - 1:end]).encode("utf-8")) <= budget:
            return None
    around = _AROUND_ONE if one else _AROUND
    stop = min(len(lines), last + around if last == item.last else last)
    rows = set(range(max(1, item.first - around), stop + 1))
    for definition in crossed:
        rows.update(range(definition.first, definition.signature_end + 1))
    return rows | set(_headers(lines, item.first))


def _fit(revision, budget, ranges, files, rows):
    """Keep the start of every range. Charge the rendered UTF-8 bytes, including escapes, legend and omissions."""
    names = [f"{_shown(path)}:{first}" + (f"-{last}" if last > first else "") for path, first, last in ranges]
    note = f"linhas citadas na pergunta: {', '.join(names)}"

    def render(selected):
        left = []
        for path, first, last in ranges:
            missing = next((n for n in range(first, last + 1) if n not in selected[path]), None)
            if missing is not None:
                left.append(f"{_shown(path)}:{missing}")
        notes = [note]
        if left:
            notes.append(f"as linhas não cabem todas nas fontes. Ficaram de fora a partir de: {', '.join(left)}")
        numbers = tuple((path, tuple(sorted(chosen))) for path, chosen in selected.items())
        blocks = [chat_context._numbered_source("linhas citadas", {"path": path, "lines": [(n, files[path][n - 1]) for n in chosen]})
                  for path, chosen in numbers]
        return SourceContext(revision, tuple(selected), "\n".join([*notes, *blocks]), notes=tuple(notes), lines_by_path=numbers)

    context = render(rows)
    if context.size_bytes <= budget:
        return context
    # Drop optional neighbors before shortening any range. Share space among the ranges in the question.
    width = min(_MOST_LINES, max(item.last - item.first + 1 for item in ranges))
    while width:
        selected = {path: set() for path in files}
        for path, first, last in ranges:
            selected[path].update(range(first, min(last + 1, first + width)))
        context = render(selected)
        if context.size_bytes <= budget:
            return context
        width = width * 3 // 4
    return None


def select(index, revision, budget, question):
    """The cited lines, or None when the question cites none or asks about a single function."""
    cited = _cited(question, index.resolution_paths)
    if not cited or not any(item.last is not None or len(cited) == 1 for item in cited) or _JAVA_FRAME.search(question) or (
            "\n" in question.strip() and not any(item.last for item in cited)):
        return None  # a trace has its own route
    # A quote before the colon ends a path for the trace reader. Keep such an explicit range here.
    prefer_function = len(cited) == 1 and (cited[0].last is None or bool(_question_frames(question)))
    files, definitions, rows, ranges = {}, {}, {}, []
    for item in cited:
        if item.first < 1:
            raise _InvalidTraceLine("Referência de linha inválida. Confira o número da linha.")
        if item.path not in files:
            text = snapshot.read_inventory(index, [item.path]).files.get(item.path) if item.path in index.entries else (
                snapshot.oversized_text(index, item.path, snapshot.MAX_EXCERPT_FILE_BYTES)[0])
            if text is None:
                return None  # the usual route says why the file cannot be read
            chat_context._refuse_secrets({item.path: text})
            files[item.path] = physical_lines(text)
            definitions[item.path] = question_focus.definitions(item.path, text)
        lines = files[item.path]
        if item.first > len(lines):
            if item.last is None:
                return None
            raise ValueError(f"{_shown(item.path)} vai até a linha {len(lines)}, e a pergunta cita a linha {item.first}.")
        item = item._replace(last=min(item.last or item.first, len(lines)))
        found = _rows(item, lines, definitions[item.path], budget, prefer_function=prefer_function)
        if found is None:
            return None
        rows.setdefault(item.path, set()).update(found)
        ranges.append(item)
    context = _fit(revision, budget, ranges, files, rows)
    # A bare path:N may be a trace. Keep its ordinary file fallback when even that line cannot fit.
    if context is None and any(item.last is not None for item in cited):
        raise ValueError("O alvo completo excede o orçamento. Ajuste /orcamento antes de enviar.")
    return context
