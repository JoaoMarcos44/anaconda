"""When a function or a file last changed: "quando New mudou?", "quem alterou src/a.py?", "histórico de total()".

The code as it is cannot answer that. Git gives the last commits that touched the lines of the definition, with the date and the
first line of the message, and the names of the authors only when the question asks who. The change of the last commit goes too.
"""
from __future__ import annotations

import time
from dataclasses import replace
from typing import NamedTuple

from . import lazy_re as re
from . import changes_context, chat_context, document_context, envelope, name_definitions, plain_names, privacy, question_focus, snapshot, type_context
from .chat_context import SourceContext
from .context_callers import _shown
from .partial_sources import _attach_citations
from .question_changes import Changes
from .question_target import _Frame
from .question_usage import _folded
from .slicing import physical_lines

_MOST = 6  # commits of each place
_PLACES = 3
_SECONDS = 10.0
_SUBJECT, _AUTHOR = 120, 60
_LONGEST = 400
# The past, not a habit: `quando o cache é atualizado?` is about what the code does.
_DID = r"(?:mudou|mudaram|alterou|alteraram|modificou|atualizou|editou|criou|adicionou|escreveu|introduziu|mexeu|changed|modified|updated|edited|created|added|wrote|written|introduced|touched|cambio|modifico|creo)"
_DONE = (r"(?:mudad[ao]|alterad[ao]|modificad[ao]|atualizad[ao]|editad[ao]|criad[ao]|adicionad[ao]|escrit[ao]|introduzid[ao]|mexid[ao]|changed|modified|updated|edited|created|"
         r"added|written|introduced|touched|cambiad[ao]|cread[ao])")
_WHEN, _WHO = r"(?:quando|cuando|when|desde\s+quando|since\s+when)", r"(?:quem|quien|who)"
_LAST = r"(?:(?:last|pela\s+ultima\s+vez|por\s+ultimo)\s+)?"
_NAME = plain_names._NAME
_NAMED = tuple(re.compile(pattern) for pattern in (
    rf"\b{_WHEN}\s+(?:foi\s+que\s+)?{_NAME}\s+{_LAST}{_DID}\b",
    rf"\b{_WHEN}\s+{_DID}\s+{_NAME}\W*$",
    rf"\b{_WHEN}\s+{_NAME}\s+(?:foi|was|fue)\s+{_LAST}{_DONE}\b",
    rf"\b{_WHEN}\s+(?:foi|was|were|fue)\s+{_LAST}{_DONE}\s+{_NAME}",
    rf"\b{_WHEN}\s+(?:did|was|were|has)\s+{_NAME}\s+{_LAST}(?:been\s+)?(?:{_DONE}|change|update)\b",
    rf"\b{_WHO}\s+(?:foi\s+que\s+)?{_LAST}(?:{_DID}|fez|made)\s+(?:(?:em|n[ao]|in)\s+)?{_NAME}",
    rf"\bpor\s+quem\s+{_NAME}\s+foi\s+{_DONE}\b",
    rf"\b(?:o\s+que|que|what)\s+(?:mudou|foi\s+alterado|foi\s+mudado|changed|cambio)\s+(?:em|n[ao]|in|en)\s+{_NAME}\W*$",
    rf"\b(?:historico|historia|historial|history)\s+(?:d[eao]|of|for)\s+{_NAME}\W*$",
    rf"\b(?:mudancas|alteracoes|modificacoes|changes|cambios|commits)\s+(?:em|n[ao]|d[eao]|in|to|of|en|que\s+mudaram|that\s+changed)\s+{_NAME}\W*$",
))
# The same about a file that the question cites.
_ABOUT = re.compile(rf"\b{_WHEN}\b[^?\n]{{0,160}}?\b(?:{_DID}|(?:foi|was|fue)\s+{_LAST}{_DONE}|change)\b|\b{_WHEN}\s+(?:foi|was|fue)\s+{_LAST}{_DONE}\b|"
                    rf"\b{_WHO}\s+(?:foi\s+que\s+)?{_LAST}(?:{_DID}|fez|made)\b|\b(?:o\s+que|que|what)\s+(?:mudou|changed|cambio)\b|"
                    r"\b(?:historico|historial|history)\s+(?:d[eao]|of|for)\b|\b(?:mudancas|alteracoes|changes|commits)\s+(?:em|n[ao]|in|to|que\s+mudaram|that\s+changed)\b")


class Asked(NamedTuple):
    name: str  # an ordinary word or code. "" when the question only cites a file
    who: bool


def asked(question: str) -> Asked | None:
    """What the question asks the history of, or None. It says nothing about whether the project has that name."""
    if len(question) > _LONGEST:
        return None
    folded = _folded(question)
    who = re.search(rf"\b(?:{_WHO}|autor\w*|author\w*)\b", folded) is not None
    for pattern in _NAMED:
        if (match := pattern.search(folded)) and match[1] not in type_context._NO_SLOT:
            return Asked(question[match.start(1):match.end(1)], who)
    return Asked("", who) if re.search(r"\w[./\\]\w", question) and _ABOUT.search(folded) else None


class _Place(NamedTuple):
    path: str
    first: int  # 0 for the whole file
    last: int


def _places(index, name, path):
    """Where the scope declares the name, the places outside the tests first."""
    found = name_definitions.find(index, name.replace(".", "::"), path=path)
    lines = dict(found.locations)
    for method in sorted(found.methods)[:_PLACES]:
        lines.update(name_definitions.find(index, method, path=path).locations)
    leaf, places = re.split(r"\.|::", name)[-1], []
    for source_path, line in sorted(lines, key=lambda place: (type_context.is_test_path(place[0]), place[0].count("/"), place)):
        source = found.texts.get(source_path) or _text(index, source_path) or ""
        inside = [(d.start, d.last) for d in question_focus.definitions(source_path, source) if d.leaf == leaf and d.start <= line <= d.last] or [
            (item.first, item.last) for item in type_context.types(source_path, source, leaf) if item.first <= line <= item.last]
        first, last = inside[0] if inside else (line, line)
        if _Place(source_path, first, last) not in places:
            places.append(_Place(source_path, first, last))
    return places


def _commits(git, commit, place):
    """[(commit, date, author, subject)] of the last commits that changed the place, one more than is shown when there are more."""
    form = "--format=%x02%H%x00%ad%x00%an%x00%s"
    options = ["log", "--no-ext-diff", "--no-textconv", "--no-show-signature", "--no-color", "-s", f"--max-count={_MOST + 1}", "--date=short", form]
    if place.first:
        raw = git.run(*options, f"-L{place.first},{place.last}:{place.path}", commit)
    else:
        raw = git.run("--literal-pathspecs", *options, "--follow", commit, "--", place.path)
    found = []
    for record in raw.decode("utf-8", "replace").split("\x02")[1:]:
        fields = record.strip("\n").split("\0")
        if len(fields) != 4 or not snapshot._OBJECT_ID.fullmatch(fields[0].encode("ascii", "replace")):
            raise ValueError("Não foi possível ler o histórico de commits.")
        found.append(fields)
    return found


def _line(label, commits, who):
    """`commits que mudaram New (gin.go): 2026-12-01 ba77fb21 "mensagem"; …`"""
    shown = []
    for commit, day, author, subject in commits[:_MOST]:
        by = f" ({envelope.escape(author[:_AUTHOR])})" if who and author and not privacy.privacy_flags({"autor": author}) else ""
        text = f": {envelope.escape(subject[:_SUBJECT])}" if subject and not privacy.privacy_flags({"mensagem": subject}) else ""
        shown.append(f"{day} {commit[:8]}{by}{text}")
    more = "; e outros mais antigos" if len(commits) > _MOST else ""
    return f"commits que mudaram {label}, do mais novo ao mais antigo: {'; '.join(shown)}{more}"


def select(index, revision, budget, question, filenames=()):
    """The sources with the last change and a note with the commits, or None when the question or the scope has no such place."""
    if (request := asked(question)) is None or len(filenames) > 1 or any(isinstance(name, _Frame) for name in filenames):
        return None
    path, documents = None, ()
    if filenames:
        cited = str(filenames[0]).replace("\\", "/").removeprefix("./")
        matches = [known for known in index.resolution_paths if known == cited or known.endswith("/" + cited)]
        if len(matches) != 1:
            return None
        path, = matches
    elif len(documents := document_context.paths(revision, question)) == 1:
        path, = documents
    name = "" if path in documents else next(iter(question_focus.named_words(question)), "") or request.name
    places = _places(index, name, path) if name and name != path else []
    if not places:
        if path is None:
            return None
        places, name = [_Place(path, 0, 0)], ""
    git = changes_context._Git(revision.root)
    git.deadline = time.monotonic() + _SECONDS
    notes, last = [], ""
    for place in places[:_PLACES]:
        commits = _commits(git, revision.commit, place)
        if not commits:
            continue
        notes.append(_line(f"{name} ({_shown(place.path)})" if name else _shown(place.path), commits, request.who))
        last = last or commits[0][0]
    if not notes:
        return None
    if len(places) > _PLACES:
        notes.append(f"outros lugares declaram o mesmo nome, fora das fontes: {len(places) - _PLACES}")
    if (revision.root / ".git" / "shallow").exists():
        notes.append("este clone tem só uma parte do histórico: pode haver commits mais antigos")
    note, place = "\n".join(notes), places[0]
    room = budget - len(note.encode("utf-8")) - 200
    context = _last_change(git, revision, room, last, place, name) or _as_it_is(index, revision, room, place)
    return _attach_citations(context, note, "", ())


def _last_change(git, revision, budget, commit, place, name):
    """What the last commit changed there, or None when that commit is the first one, which shows every line as new."""
    try:
        if not git.read([commit])[0].parents:
            return None
        context = changes_context.select(revision, budget, Changes("commit", commit), (place.path,), (name,) if name else ())
        # The first line of the message is in the note with the other commits.
        said = next((note for note in context.notes if note.startswith("mensagem do commit: ")), None) if context else None
        return context if said is None else replace(context, text=context.text.replace(said + "\n", "", 1), notes=tuple(note for note in context.notes if note != said))
    except ValueError:
        return None  # the file had another name, or the change does not fit: the code as it is still helps


def _text(index, path):
    """The text of an authorized file, or None when it is not there, too large or may hold a secret."""
    text = snapshot.read_inventory(index, [path]).files.get(path) if path in index.entries else (
        snapshot.oversized_text(index, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0] if path in index.oversized else None)
    return None if text is None or privacy.privacy_flags({path: text}) else text


def _as_it_is(index, revision, budget, place):
    """The lines of the place as they are, or no source for a whole file: the commits already answer."""
    text = _text(index, place.path) if place.first else None
    if text is None:
        return SourceContext(revision, (), "")
    lines, last = physical_lines(text), place.last
    while last >= place.first:
        rows = [(n, lines[n - 1]) for n in range(place.first, min(last, len(lines)) + 1)]
        block = chat_context._numbered_source("código atual", {"path": place.path, "lines": rows})
        if len(block.encode("utf-8")) <= budget:
            return SourceContext(revision, (place.path,), block, tuple(n for n, _ in rows))
        last = place.first + (last - place.first) // 2 if last > place.first else place.first - 1
    return SourceContext(revision, (), "")
