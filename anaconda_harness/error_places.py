"""Where a pasted error points: `src\\index.ts(12,5): error TS2322`, `at f (C:\\loja\\src\\a.js:10:15)`, `in C:\\loja\\X.cs:line 30`.

Each tool writes a place in its own way, and on Windows most of them write the whole path of the computer. The commit knows the file by
the end of that path. One place becomes `path:line`, which has a route of its own. Several places send the function around each one.
The question that goes to the model is never changed.
"""
from __future__ import annotations

from collections import defaultdict
from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, error_text, question_focus, snapshot
from .chat_context import SourceContext
from .line_context import _headers
from .privacy import privacy_flags
from .context_callers import _shown
from .question_target import _LIBRARY_PATH, _SOURCE_SUFFIXES
from .slicing import physical_lines

_MOST_PLACES = 8
_HEAD = "erro colado em "
_OTHER_CODE = -1
_WHOLE, _AROUND = 120, 12  # lines of a function that goes whole, and around a place outside any function
_WINDOW = 40  # lines on each side inside a longer function
SETUP_QUESTION = "como instalo e rodo este projeto?"


class Place(NamedTuple):
    path: str
    line: int
    typed: int = 0  # the line of the error, when the commit has that code in another one, or `_OTHER_CODE`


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


def _texts(index, paths) -> dict[str, str]:
    """The contents of files of the commit, the large ones included."""
    found = dict(snapshot.read_inventory(index, small).files) if (small := [path for path in paths if path in index.entries]) else {}
    for path in paths:
        if path in index.oversized and (text := snapshot.oversized_text(index, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0]) is not None:
            found[path] = text
    return found


def _same(code: str, line: str) -> bool:
    """Whether a line of the commit is the one that the error shows. Tools cut a long one."""
    line, code = " ".join(line.split()), " ".join(code.split())
    return line == code or len(code) > 40 and line.startswith(code.rstrip(".…"))


def _in_commit(path: str, place, lines, definitions) -> Place:
    """The place in the commit, since the program can have run with edits that have no commit.

    The code that the error shows decides, and then the function that it names. Without a sure answer, the line stays.
    """
    if place.line <= len(lines) and place.code and _same(place.code, lines[place.line - 1]):
        return Place(path, place.line)
    owner, _, leaf = place.name.rpartition(".")
    named = [found for found in definitions if leaf and found.leaf == leaf]
    named = [found for found in named if re.split(r"\W+", found.owner)[-1] == owner] or named
    if len(place.code) > 3 and (equal := [number for number, line in enumerate(lines, 1) if _same(place.code, line)]):
        inside = [number for number in equal if any(found.first <= number <= found.last for found in named)]
        if inside or not named:
            return Place(path, min(inside or equal, key=lambda number: abs(number - place.line)), place.line)
    if len(named) == 1 and not named[0].first <= place.line <= named[0].last:
        return Place(path, named[0].first, place.line)
    return Place(path, place.line, _OTHER_CODE if place.code else 0)


def _found(text: str, index) -> tuple[list[Place], bool]:
    """The places of the project that the text points to, and whether the usual routes cannot read all of them."""
    known, own = _by_name([*index.entries, *index.oversized]), False
    cited: dict[tuple[str, int], error_text.Written] = {}
    python_trace = error_text.PYTHON in text
    for place in error_text.written(text.replace("\r", "")):
        if not place.path.casefold().endswith(tuple(_SOURCE_SUFFIXES)):
            continue
        path = _committed(place.path, known) if not _LIBRARY_PATH.search(place.path.replace("\\", "/")) else None
        # A path that the usual route would refuse, a way to write that it does not read or a file that it cannot read whole.
        own = own or place.special or path is None or path in index.oversized
        if path is not None and place.line > 0:
            # A recursive Python call may repeat the failing location. Keep its last position.
            same = (cited.pop if python_trace else cited.get)((path, place.line), place)
            cited[path, place.line] = place._replace(code=same.code or place.code, name=same.name or place.name)
    # Python writes the call that failed last. The other languages write it first.
    chosen = (list(cited.items())[::-1] if python_trace else list(cited.items()))[:_MOST_PLACES]
    texts = _texts(index, dict.fromkeys(path for (path, _), place in chosen if place.code or place.name))
    lines = {path: physical_lines(source) for path, source in texts.items()}
    definitions = {path: question_focus.definitions(path, source) for path, source in texts.items()}
    places: dict[Place, None] = {}
    for (path, line), place in chosen:
        places[_in_commit(path, place, lines[path], definitions[path]) if path in lines else Place(path, line)] = None
    return list(places), own or any(place.typed for place in places)


def _places(question: str, read_index) -> tuple[list[Place], bool]:
    """What `_found` tells, without a look at the commit when the question has no place."""
    if len(question) > error_text.LONGEST or next(error_text.written(text := error_text.without_shell(question)), None) is None:
        return [], False
    return _found(text, read_index())


def cited(question: str, read_index) -> list[Place]:
    """The places of a pasted error that need this module."""
    places, own = _places(question, read_index)
    return places if own else []


def _message(question: str, read_index, revision) -> str:
    """A message without a place of the project, with the files of the project alone: a file of the computer is not a wrong citation."""
    text = error_text.without_shell(question)
    if len(question) > error_text.LONGEST or not error_text.MESSAGE.search(text) and text == question:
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
    start = text.rfind("\n", 0, found.start()) + 1 if (found := error_text.MESSAGE.search(text)) else 0
    text = error_text.ANY_FILE.sub(_own, text[:start] + re.sub(r"[\"']|(?<=\w)(?=\()", " ", text[start:]))
    if not any(files) and error_text.SETUP.search(question):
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
        return error_text.without_shell(question)
    if len(places) == 1 and not places[0].typed:
        path, line, _ = places[0]
        return f"`{path}`:{line}" if re.search(r"[^\w./-]", path) else f"{path}:{line}"
    return _HEAD + " ".join(f"`{path}`:{line}" + (f"({typed})" if typed else "") for path, line, typed in places)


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
    places = [Place(match[1], int(match[2]), int(match[3] or 0)) for match in re.finditer(r"`([^`\n]+)`:(\d+)(?:\((-?\d+)\))?", question)]
    texts, held, found_rows = {}, [], {}
    for path, text in _texts(index, dict.fromkeys(place.path for place in places)).items():
        if privacy_flags({path: text}):
            held.append((path, text))
        else:
            texts[path] = physical_lines(text)
            found_rows[path] = question_focus.definitions(path, text)
    if not texts:
        if held:
            chat_context._refuse_secrets(dict(held[:1]))
        return None
    said = [(f"{_shown(path)}:{line}", typed) for path, line, typed in places if path in texts and line <= len(texts[path])]
    notes = [f"linhas do erro colado: {', '.join(name for name, _ in said)}"] if said else []
    if moved := [f"{typed} → {name}" for name, typed in said if typed > 0]:
        notes.append(f"linhas do erro que ficam em outro lugar no commit: {', '.join(moved)}")
    if absent := [name for name, typed in said if typed == _OTHER_CODE]:
        notes.append(f"lugares em que o erro mostra um código que o commit não tem: {', '.join(absent)}")
    if held:
        notes.append(f"arquivos do erro fora das fontes por possível segredo: {', '.join(_shown(path) for path, _ in held)}")
    note = "\n".join(notes)
    chosen: dict[str, set[int]] = {}
    left = budget - len(note.encode("utf-8")) - 300
    for path, line, _ in places:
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
