"""Sources for a question in plain words about a scope that does not fit: "como as chaves expiram?".

Whole files used to go while they fitted, so the file that answers stayed out when it was long, and short tests took its
place. Now the best files are read whole on this machine, and the functions that share the rarest words with the
question go first, each with its lines. The imports, the class headers and the other signatures follow while they fit.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import replace
from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, dependency_context, envelope, file_overview, project_context, question_focus, scope_lookup, snapshot, value_lines, word_ranking
from .chat_context import SourceContext
from .context_callers import _name_note, _without_secrets
from .line_context import _headers
from .name_definitions import readable
from .partial_sources import _attach_citations
from .privacy import display_path, privacy_flags
from .slicing import physical_lines

_FILES = 6
_SHORT_FILES = 3
_RELEVANT = 0.25  # of the score of the best file
_RELEVANT_PART = 0.2  # of the score of the best function
_LONG_PART = 1_500
_SAME_SUBJECT = 0.5  # of the score of the best file for the new question
_FEW = 6_000  # characters: short files leave room for less likely ones
_OUTLINE = 0.3  # of the budget
_MOST_DOC = 15  # lines of the comment above a function, from its beginning
_AROUND = 6  # lines shown around a word, in a function that does not fit whole
_ROLE = "trechos sobre a pergunta"
VALUES = "linhas que dão um valor"
NOWHERE = "nenhuma palavra da pergunta aparece nos arquivos do escopo"
_ABSENT = "palavras da pergunta que não aparecem nos arquivos do escopo: "
# Almost every file has these words, so the search leaves them out. The note must not say that they are absent.
_LEFT_OUT = re.compile(r"(?i)\b(?:classe?s?|interfaces?|enums?|structs?|return|retornos?|erros?|errors?|m[eé]todos?|methods?|fun[cç](?:[aã]o|[oõ]es)|functions?|arquivos?|files?)\b")
_VALUE_FILE_BYTES = 1024 * 1024  # a value takes one line of its file, as a constant of a large header
_SHORT = 2_500  # bytes: a short file goes whole
# What the sources found without a name in the question have: the ones of a word, a link or a folder.
_BY_WORDS = (*(f"({role})" for role in (_ROLE, *dependency_context.ROLES)), "\narquivos de código da pasta ")
_QUESTION = re.compile(r"(?i)\W*(?:como|onde|quando|quem|qual|quais|por ?que|o que|how|where|when|who|which|what|why|c[oó]mo|d[oó]nde|cu[aá]ndo|qui[eé]n|cu[aá]l)\b")
_FOLLOWS = re.compile(r"(?i)\b(?:casos? de borda|(?:edge|corner) cases?|exemplos?|examples?|complexidade|complexity|desempenho|performance|vantage(?:m|ns)|isso|isto|esse|essa|esses|essas|este|esta|nesse|nessa|nisso|disso|dele|dela|deles|delas|ele|ela|eles|elas|aqui|aí|mesmo|mesma|tamb[eé]m|ent[aã]o"
                      r"|it|its|this|that|these|those|they|them|here|there|same|also|then|instead|eso|esto|ese|ella|ellos|all[ií]|aqu[ií]|tambi[eé]n|entonces)\b")


class _Part(NamedTuple):
    path: str
    lines: tuple[int, ...]
    score: float
    marks: tuple[int, ...]  # the lines with words of the question
    doc: tuple[int, ...]  # the comment right above a function, which says what it does as a docstring does


def select(index, revision, budget, question, names=()):
    """The parts of the best files, or None when the words of the question lead nowhere.

    `names` are written as code in the question, such as `PubSub`. Without a definition, a name is a word like the others.
    """
    said = ""
    if names:
        looked = scope_lookup.ranked(index, list(index.entries), question, names)
        if looked.homes or not scope_lookup._scannable(index.entries):
            return None
        said = _name_note(looked, names)
    known = readable(index)
    ranked = word_ranking.ranked(index, known, question)
    values = [] if names else value_lines.find(index, known, question)
    if ranked is None and not values:
        return None
    if ranked is None or values and not ranked.files:
        ranked = word_ranking.Ranked([(value.path, 1.0) for value in values], {}, word_ranking.Matcher(question), {})
    if not ranked.files:
        # Any code would only cost tokens and suggest that it answers. What the project has says why it does not.
        note = _nowhere(question)
        overview = None if names else project_context.overview(index, revision, budget - len(note.encode("utf-8")) - 1, question)
        return overview and _attach_citations(overview, note, "", ())
    files, note = _read(index, known, ranked)
    files, rows, where = _with_values(index, files, values)
    if not files:
        return None
    if names and looked.absent and said:
        # A class of a file above the capture limit is found here by its text.
        absent = [name for name in names if not any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) for text, _ in files.values())]
        said = _name_note(looked, absent) if absent else ""
    return _compose(revision, budget, question, files, ranked, "\n".join(dict.fromkeys(filter(None, (*said.split("\n"), *where.split("\n"), *note.split("\n"))))), rows)


def _with_values(index, files, values):
    """(the files with the ones of the values first, {path: the lines of its values}, the line that names them)."""
    found, rows, where, flagged = {}, {}, [], {}
    for value in values:
        if value.path not in found:
            text = files[value.path][0] if value.path in files else _text(index, value.path, _VALUE_FILE_BYTES)
            if text is None or value.path not in files and privacy_flags({value.path: text}):
                flagged |= {value.path: text} if text is not None else {}
                continue
            found[value.path], rows[value.path] = (text, files.get(value.path, ("", 0))[1]), set()
        lines = physical_lines(found[value.path][0])
        rows[value.path].update((*_headers(lines, value.lines[0]), *value.lines))
        where.append(f"{envelope.escape(display_path(value.path))}:{value.lines[-1]}")
    return found | {path: held for path, held in files.items() if path not in found}, rows, "\n".join(filter(None, (f"{VALUES}: {', '.join(where)}" if where else "", _without_secrets(flagged)[1])))


def _nowhere(question):
    """What the search looked for and did not find."""
    if not _LEFT_OUT.search(question):
        return NOWHERE
    return _ABSENT + ", ".join(dict.fromkeys(word for word in re.findall(r"\w+", question)[:200] if word_ranking.groups(word)))


def nothing_found(context):
    """Whether no word of the question led to a file, so these sources only say what the scope has."""
    return any(note == NOWHERE or note.startswith(_ABSENT) for note in context.notes[:1])


def changes_subject(question, _last_question, text):
    """Whether a follow-up asks about something else than `text`, the sources of the conversation.

    `e se a entrada for vazia?` goes on with the subject. `onde a senha é validada?` after the cache may be another one:
    `another_subject` compares the files. After a question about the whole project, any subject is another one. The code
    that a question named stays: only sources found by words give way.
    """
    if _FOLLOWS.search(question) or not word_ranking.Matcher(question):
        return False
    if project_context.subject(text):
        return project_context.kind(question) is None
    return any(mark in text for mark in _BY_WORDS) and _QUESTION.match(question) is not None


def another_subject(index, revision, budget, question, previous):
    """The sources of a follow-up that changes the subject, when another file of the project is clearly more about it."""
    ranked = word_ranking.ranked(index, readable(index), question)
    if ranked is None or not ranked.files or 2 * len(ranked.words[ranked.files[0][0]]) < len(ranked.matcher.names):
        return None
    best, score = ranked.files[0]
    if f"({_ROLE})" in previous.text:
        sent = previous.text.encode("utf-8")
        held = word_ranking.relevance(ranked.matcher.count(sent), ranked.weight, len(sent), word_ranking.LONG)
        if best in previous.paths or held > _SAME_SUBJECT * score:
            return None
    return select(index, revision, budget, question)


def _text(index, path, limit=snapshot.MAX_EXCERPT_FILE_BYTES):
    if path in index.entries:
        return snapshot.read_inventory(index, [path]).files.get(path)
    return snapshot.oversized_text(index, path, limit)[0]


def _read(index, known, ranked):
    """({path: (text, share of the best score)}, a line naming the files that stayed out for a possible secret)."""
    enough, found, flagged = _RELEVANT * ranked.files[0][1], {}, {}
    within = [(path, score) for path, score in ranked.files if known[path].size <= snapshot.MAX_EXCERPT_FILE_BYTES]
    # The best file for a word that no better one has, as in "o cache e o login".
    alone = {next((path for path, _ in within if root in ranked.words[path]), None) for root in ranked.weight}
    for path, score in within:
        if len(found) == _FILES or len(flagged) == _FILES:
            break
        if score < enough and path not in alone and sum(len(text) for text, _ in found.values()) >= _FEW:
            continue
        text = _text(index, path)
        if text is not None:
            (flagged if privacy_flags({path: text}) else found)[path] = text, score / ranked.files[0][1]
    return found, _without_secrets({path: text for path, (text, _) in flagged.items()})[1]


def _parts(outline, ranked, share):
    """The functions and the other blocks of a file, each with how much it is about the question."""
    found = []
    for body in outline.bodies:
        doc = file_overview.comment_above(outline.lines, body.lines[0])[:_MOST_DOC] if body.function else ()
        text = "\n".join(outline.lines[n - 1] for n in (*doc, *body.lines))
        score = word_ranking.relevance(ranked.matcher.count(text.encode("utf-8")), ranked.weight, len(text), _LONG_PART)
        if body.function:
            score += word_ranking.named(ranked.matcher, ranked.weight, body.name)
        if score:
            marks = tuple(n for n in (*doc, *body.lines) if ranked.matcher.count(outline.lines[n - 1].encode("utf-8")))
            found.append(_Part(outline.path, body.lines, score * share ** 0.5, marks, tuple(doc)))
    return found


def _compose(revision, budget, question, files, ranked, note, values=None):
    terms = question_focus.focus_terms(question)
    outlines = file_overview.outlined({path: text for path, (text, _) in files.items()}, revision.root, terms)
    parts = sorted((part for outline in outlines for part in _parts(outline, ranked, files[outline.path][1])),
                   key=lambda part: (-part.score, part.path, part.lines))
    parts = [part for part in parts if part.score and part.score >= _RELEVANT_PART * parts[0].score]
    said = {outline.path: {n for n in outline.base if ranked.matcher.count(outline.lines[n - 1].encode("utf-8"))} for outline in outlines}
    size = {outline.path: [len(line.encode("utf-8")) + 7 for line in outline.lines] for outline in outlines}
    rows = {outline.path: set((values or {}).get(outline.path, ())) for outline in outlines}

    def cost(path, numbers):
        return sum(size[path][n - 1] for n in numbers if n not in rows[path])

    room = budget - 400 - sum(len(outline.path.encode("utf-8")) * 2 + 120 + sum(size[outline.path][n - 1] for n in rows[outline.path]) for outline in outlines)
    # The signatures say what else a file has. The ones that share words with the question come first.
    spare = int(room * _OUTLINE)
    for position, outline in enumerate(outlines):
        if not files[outline.path][1]:
            continue  # only its value answers
        share = spare // (len(outlines) - position)
        for n in sorted(outline.base, key=lambda n: (n not in said[outline.path], n)):
            if (price := cost(outline.path, [n])) > share:
                break
            rows[outline.path].add(n)
            share, spare, room = share - price, spare - price, room - price
    for part in parts:
        whole = next((numbers for numbers in ((*part.doc, *part.lines), part.lines) if cost(part.path, numbers) <= room), None)
        if whole:
            price = cost(part.path, whole)
            rows[part.path].update(whole)
        else:
            near = _around(part, room // 2, lambda numbers: cost(part.path, numbers))
            price = cost(part.path, near)
            rows[part.path].update(near)
        room -= price
        if room < 200:
            break
    for outline in outlines[:_SHORT_FILES]:
        if (price := cost(outline.path, outline.code)) <= min(room, _SHORT - sum(size[outline.path][n - 1] for n in rows[outline.path])):
            rows[outline.path].update(outline.code)
            room -= price
    # Past the first two files, a few signatures alone say little.
    chosen = {part.path for part in parts if rows[part.path].intersection(part.marks)} | {outline.path for outline in outlines[:2]} | {*(values or ())}
    if sum(size[path][n - 1] for path in chosen for n in rows[path]) >= _FEW:
        outlines = [outline for outline in outlines if outline.path in chosen]
    context = _context(revision, outlines, rows, note)
    if context is None or context.size_bytes > budget:
        return None
    return replace(context, fit_factory=lambda limit: _compose(revision, limit, question, files, ranked, note, values))


def _around(part, room, cost):
    """The beginning of a function and the lines near the words, as many as fit."""
    inside = set(part.lines)
    order = list(dict.fromkeys([*part.lines[:3], *(n for mark in part.marks for n in range(mark - _AROUND, mark + _AROUND + 1) if n in inside)]))
    return order[:max(0, bisect_right(range(len(order) + 1), room, key=lambda count: cost(order[:count])) - 1)]


def _context(revision, outlines, rows, note):
    blocks, by_path, partial, notes = [], [], [], note.splitlines()
    for outline in outlines:
        numbers = sorted(n for n in rows[outline.path] if outline.lines[n - 1].strip())
        if not numbers:
            continue
        blocks.append(chat_context._numbered_source(_ROLE, {"path": outline.path, "lines": [(n, outline.lines[n - 1]) for n in numbers]}))
        by_path.append((outline.path, tuple(numbers)))
        code = len(rows[outline.path] & outline.code)
        if code < len(outline.code):
            partial.append(f"{envelope.escape(display_path(outline.path))} ({code}/{len(outline.code)})")
    if not blocks:
        return None
    if partial:
        notes.append(f"{file_overview.PARTIAL}: {', '.join(partial)}")
    return SourceContext(revision, tuple(path for path, _ in by_path), "\n".join((*notes, *blocks)),
                         by_path[0][1] if len(by_path) == 1 else (), lines_by_path=tuple(by_path), notes=tuple(notes))
