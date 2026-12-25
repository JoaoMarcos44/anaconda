"""Where a pasted error points: `src\\index.ts(12,5): error TS2322`, `at f (C:\\loja\\src\\a.js:10:15)`, `in C:\\loja\\X.cs:line 30`.

Each tool writes a place in its own way, and on Windows most of them write the whole path of the computer. The commit knows the file by
the end of that path. One place becomes `path:line`, which has a route of its own. Several places send the function around each one.
The question that goes to the model is never changed.
"""
from __future__ import annotations

from collections import defaultdict
from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, question_focus, snapshot
from .chat_context import SourceContext
from .line_context import _headers
from .privacy import privacy_flags
from .context_callers import _shown
from .question_target import _LIBRARY_PATH, _SOURCE_SUFFIXES
from .slicing import physical_lines

_LONGEST = 64 * 1024
_MOST_LINES, _LONGEST_LINE = 400, 1_000
_MOST_PLACES = 8
_HEAD = "erro colado em "
_WHOLE, _AROUND = 120, 12  # lines of a function that goes whole, and around a place outside any function
_WINDOW = 40  # lines on each side inside a longer function
_FILE = r"(?<![^\s:*?\"'<>|()\[\]`,;])(?P<path>(?:file:/{0,3})?(?:/?[A-Za-z]:(?=[\\/]))?[^\s:*?\"'<>|()\[\]`,;]{0,260}[\w@+\-\])]\.[A-Za-z]\w{0,9})"
# After the path: `:12`, `:12:5`, `(12,5)`, `:[12,5]`, `:line 12`, ` on line 12`, `", line 12`.
_LINE = (r"(?:\((?P<paren>\d{1,7})(?:[,:]\d+){0,3}\)|:\[(?P<bracket>\d{1,7})(?:,\d+)?\]|:(?:line|linha|linea|ligne|zeile)\s(?P<word>\d{1,7})|"
         r"\s(?:on|na|en)\s(?:line|linha|linea)\s(?P<on>\d{1,7})|\"?,\sline\s(?P<python>\d{1,7})|:(?P<plain>\d{1,7}))(?!\d)")
_PLACE = re.compile(_FILE + _LINE, re.IGNORECASE)
_ALONE = re.compile(r"\s*(?P<path>(?:/?[A-Za-z]:[\\/])?[^:*?\"<>|()`,;]{1,300}\.[A-Za-z]\w{0,9})\s*")  # ESLint writes the file, and then a line for each problem
_BELOW = re.compile(r"\s+(\d{1,7}):\d+\s+(?:error|warning|erro|aviso)\b", re.IGNORECASE)
_JAVA = re.compile(r"\bat\s+(?:[\w.$-]+/)?((?:[\w$]+\.)*)[\w$]+\.[\w$<>]+\(([\w$]+\.(?:java|kt|scala|groovy)):(\d{1,7})\)")
# What PowerShell adds to the text of a program that wrote to its error output.
_SHELL = re.compile(r"^(?:(?:At|No|Em|En|In)\s+(?:line|linha|l[ií]nea|Zeile)\s*:\s*\d+\s.*|\+\s.*|\s+\+\s(?:CategoryInfo|FullyQualifiedErrorId)\b.*)$")
_PYTHON = "Traceback (most recent call last)"
# What a checker or a test runner writes right after the place: `: error:`, `:9: F841 `, `: AssertionError`.
_REPORT = re.compile(r"(?::\d+){0,2}\s*[:\-]?\s+(?:fatal\s+)?(?:error|warning|erro|aviso|[A-Z]{1,4}\d{3,5}|(?:\w+\.){0,4}\w*(?:Error|Exception|Warning))\b")
_ABSOLUTE = re.compile(r"(?:file:|(?<![A-Za-z])/?[A-Za-z]:[\\/]|(?<![\w.\\/-])[\\/])[^:\"'()<>|]*$", re.IGNORECASE)  # a folder can have a space
# The text of a tool, not a question that has the word `erro`: `src/naoexiste.py tem erro?` still says that the file is not there.
_MESSAGE = re.compile(r"\b[A-Z]\w*(?:Error|Exception|Warning)\b(?::|\s*$)|Traceback \(most recent|FullyQualifiedErrorId|\bcan't open file\b|\bERR(?:OR)?!|"
                      r"^\s*(?:[\w.-]+\s*:?\s+)?(?:error|fatal|erro|aviso|warning|panic|ERROR|FATAL|WARNING|Error)\b(?: [A-Z]\w+)?\s*:|^npm (?:error|warn) |:\s*(?:fatal )?error\b|"
                      r"\bis not recognized as\b|n[ãa]o [ée] reconhecido como|^\s+at [\w.$<>]+ ?\(", re.MULTILINE)
# A package, a program or a permission is missing: the answer is in how to install and run the project.
_SETUP = re.compile(r"\bNo module named\b|Cannot find (?:module|package) '(?![./])|\bis not recognized as\b|n[ãa]o [ée] reconhecido como|^npm (?:error|ERR!)|^npm : |\bNU1\d{3}\b|"
                    r"\bCould not (?:install packages|find a version|find or load main class)|PSSecurityException|execu[çc][ãa]o de scripts foi desabilitada", re.MULTILINE)
SETUP_QUESTION = "como instalo e rodo este projeto?"
_ANY_FILE = re.compile(r"(?<![^\s:*?\"'<>|()\[\]`,;])(?:file:/{0,3})?(?:/?[A-Za-z]:(?=[\\/]))?[^\s:*?\"'<>|()\[\]`,;]{0,260}\.[A-Za-z]\w{0,9}(?!\w)", re.IGNORECASE)


class Place(NamedTuple):
    path: str
    line: int


def without_shell(text: str) -> str:
    """The text without the lines that PowerShell adds, which cite the command and not the error."""
    if "\n+ " not in text and "FullyQualifiedErrorId" not in text:
        return text
    return "\n".join(line for line in text.split("\n") if not _SHELL.match(line))


def _by_name(paths) -> dict[str, list[str]]:
    known = defaultdict(list)
    for path in paths:
        known[path.rpartition("/")[2].casefold()].append(path)
    return known


def _committed(written: str, known: dict[str, list[str]]) -> str | None:
    """The file of the commit that ends the written path, or None when no file or more than one does."""
    parts = [part for part in written.replace("\\", "/").removeprefix("file:").split("/") if part and part != "."]
    if parts and re.fullmatch("[A-Za-z]:", parts[0]):
        parts = parts[1:]
    if not parts:
        return None
    best: list[str] = []
    most = 0
    for path in known.get(parts[-1].casefold(), ()):
        own = path.split("/")
        common = next((count for count, (a, b) in enumerate(zip(reversed(parts), reversed(own))) if a.casefold() != b.casefold()), min(len(parts), len(own)))
        if common < min(len(parts), len(own), 2):
            continue  # `C:/loja/index.js` is not `src/index.js`
        if common > most:
            best, most = [path], common
        elif common == most:
            best.append(path)
    return best[0] if len(best) == 1 else None


def _written(text: str):
    """(path, line, whether only this module reads the way it is written) of each place, in the order of the text."""
    above = ""
    for line in text.split("\n")[:_MOST_LINES]:
        line = line[:_LONGEST_LINE]
        if alone := _ALONE.fullmatch(line):
            above = alone["path"]
            continue
        if above and (below := _BELOW.match(line)):
            yield above, int(below[1]), True
            continue
        above = above if not line.strip() else ""
        for match in _JAVA.finditer(line):
            package = [part for part in match[1].split(".") if part]
            yield "/".join([*(package if package and package[0][:1].islower() else []), match[2]]), int(match[3]), False
        for match in _PLACE.finditer(_JAVA.sub(" ", line)):
            number = next(value for value in match.group("paren", "bracket", "word", "on", "python", "plain") if value)
            absolute = _ABSOLUTE.search(line, 0, match.end("path")) is not None
            yield match["path"], int(number), absolute or match["plain"] is None and match["python"] is None or bool(_REPORT.match(line, match.end()))


def _found(text: str, index) -> tuple[list[Place], bool]:
    """The places of the project that the text points to, and whether the usual routes cannot read all of them."""
    known, own = _by_name([*index.entries, *index.oversized]), False
    places: dict[Place, None] = {}
    for written, line, special in _written(text.replace("\r", "")):
        if not written.casefold().endswith(tuple(_SOURCE_SUFFIXES)):
            continue
        path = _committed(written, known) if not _LIBRARY_PATH.search(written.replace("\\", "/")) else None
        # A path that the usual route would refuse, a way to write that it does not read or a file that it cannot read whole.
        own = own or special or path is None or path in index.oversized
        if path is not None and line > 0:
            places[Place(path, line)] = None
    # Python writes the call that failed last. The other languages write it first.
    return (list(places)[::-1] if _PYTHON in text else list(places))[:_MOST_PLACES], own


def _places(question: str, read_index) -> tuple[list[Place], bool]:
    """What `_found` tells, without a look at the commit when the question has no place."""
    if len(question) > _LONGEST or next(_written(text := without_shell(question)), None) is None:
        return [], False
    return _found(text, read_index())


def cited(question: str, read_index) -> list[Place]:
    """The places of a pasted error that need this module."""
    places, own = _places(question, read_index)
    return places if own else []


def before(text: str) -> str:
    """What the person wrote before the error, or the whole text when it has no error."""
    starts = [match.start() for pattern in (_MESSAGE, _PLACE, _JAVA) if (match := pattern.search(text[:_LONGEST]))]
    return text[:min(starts)] if starts and text[:min(starts)].strip() else text


def _message(question: str, read_index, revision) -> str:
    """A message without a place of the project, with the files of the project alone: a file of the computer is not a wrong citation."""
    text = without_shell(question)
    if len(question) > _LONGEST or not _MESSAGE.search(text) and text == question:
        return question
    known, files, absent = _by_name([*(index := read_index()).entries, *index.oversized]), [], []

    def _own(match):
        written = match[0].replace("\\\\", "\\")
        if not ("/" in written or "\\" in written) and not written.casefold().endswith(tuple(_SOURCE_SUFFIXES)):
            return match[0]
        path = _committed(written, known)
        files.append(path)
        if path is None and written.casefold().endswith(tuple(_SOURCE_SUFFIXES)):
            absent.append(written)
        return f"`{path}`" if path else " "

    # `x()` in the code that a trace quotes is not a function that the person cites.
    start = text.rfind("\n", 0, found.start()) + 1 if (found := _MESSAGE.search(text)) else 0
    text = _ANY_FILE.sub(_own, text[:start] + re.sub(r"[\"']|(?<=\w)(?=\()", " ", text[start:]))
    if not any(files) and _SETUP.search(question):
        return SETUP_QUESTION
    if absent and not any(files) and revision is not None:
        from .cited_files import only_in_folder, without_commit  # only a file that the commit does not have needs it
        for written in dict.fromkeys(absent):
            if path := only_in_folder(revision(), written):
                raise without_commit(path)
    return re.sub(r"(?i)(?<![a-z])[a-z]:[\\/][^\s\"'<>|]*", " ", text) if files else text


def marked(question: str, read_index, revision=None) -> str:
    """The question for the search of the sources: `path:line` for one place, or a list for several."""
    places, own = _places(question, read_index)
    if not places:
        return _message(question, read_index, revision)
    if not own:
        return without_shell(question)
    if len(places) == 1:
        path, line = places[0]
        return f"`{path}`:{line}" if re.search(r"[^\w./-]", path) else f"{path}:{line}"
    return _HEAD + " ".join(f"`{path}`:{line}" for path, line in places)


def asked(question: str) -> str | None:
    """The places of `marked`, which make two pasted errors need different sources."""
    return question if question.startswith(_HEAD) else None


def _rows(lines, definitions, line):
    """The lines around one place: its function, or its neighbors under the headers that contain them."""
    inside = question_focus.enclosing(definitions, line)
    if inside is None:
        return {*range(max(1, line - _AROUND), min(len(lines), line + _AROUND) + 1), *_headers(lines, line)}
    if inside.last - inside.first < _WHOLE:
        return set(range(inside.first, inside.last + 1)) | set(_headers(lines, inside.first))
    return {*range(inside.first, inside.signature_end + 1), *range(max(inside.first, line - _WINDOW), min(inside.last, line + _WINDOW) + 1), *_headers(lines, inside.first)}


def select(index, revision, budget, question):
    """The code around each place of a pasted error, the first ones first, or None when the question has no such list."""
    if asked(question) is None:
        return None
    places = [Place(match[1], int(match[2])) for match in re.finditer(r"`([^`\n]+)`:(\d+)", question)]
    texts, held, found_rows = {}, [], {}
    for path in dict.fromkeys(place.path for place in places):
        text = snapshot.read_inventory(index, [path]).files.get(path) if path in index.entries else (
            snapshot.oversized_text(index, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0] if path in index.oversized else None)
        if text is None:
            continue
        if privacy_flags({path: text}):
            held.append((path, text))
        else:
            texts[path] = physical_lines(text)
            found_rows[path] = question_focus.definitions(path, text)
    if not texts:
        if held:
            chat_context._refuse_secrets(dict(held[:1]))
        return None
    said = [f"{_shown(path)}:{line}" for path, line in places if path in texts and line <= len(texts[path])]
    notes = [f"linhas do erro colado: {', '.join(said)}"] if said else []
    if held:
        notes.append(f"arquivos do erro fora das fontes por possível segredo: {', '.join(_shown(path) for path, _ in held)}")
    note = "\n".join(notes)
    chosen: dict[str, set[int]] = {}
    left = budget - len(note.encode("utf-8")) - 300
    for path, line in places:
        if path not in texts or line > len(texts[path]):
            continue
        lines, wanted = texts[path], _rows(texts[path], found_rows[path], line) - chosen.get(path, set())
        price = sum(len(lines[number - 1].encode("utf-8")) + 8 for number in wanted) + 60 * (path not in chosen)
        if price > left:
            wanted = {number for number in range(max(1, line - 3), min(len(lines), line + 3) + 1)} - chosen.get(path, set())
            price = sum(len(lines[number - 1].encode("utf-8")) + 8 for number in wanted) + 60 * (path not in chosen)
            if price > left:
                continue
        left -= price
        chosen.setdefault(path, set()).update(wanted)
    if not chosen:
        return None
    rows = [(path, tuple(sorted(numbers))) for path, numbers in chosen.items()]
    blocks = [chat_context._numbered_source("lugar do erro", {"path": path, "lines": [(n, texts[path][n - 1]) for n in numbers]}) for path, numbers in rows]
    context = SourceContext(revision, tuple(path for path, _ in rows), "\n".join([note, *blocks]), notes=tuple(notes), lines_by_path=tuple(rows),
                            fit_factory=lambda limit: select(index, revision, limit, question) if limit > 600 else None)
    return context if context.size_bytes <= budget else None
