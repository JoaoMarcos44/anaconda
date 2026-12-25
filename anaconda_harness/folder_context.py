"""Sources for a question about one folder: "o que faz a pasta src/web?", "como o pacote binding valida os campos?".

A folder is no file, so its name used to be one more word of the question, and files from anywhere took its place. Here
the question only sees the files of the folder: the list of them with the outline of the central ones or, when it asks
about something in there, the functions about that.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import PurePosixPath

from . import lazy_re as re
from . import envelope, file_overview, project_context, snapshot, word_context
from .languages import language_for
from .name_definitions import readable
from .partial_sources import _attach_citations
from .privacy import display_path, privacy_flags
from .question_focus import named_words
from .question_target import _SOURCE_SUFFIXES
from .review_order import _ASIDE, _TESTS, is_test

NOTE = "arquivos de código da pasta "  # `word_context.changes_subject` looks for it
_NOT_THE_PROJECT = _ASIDE | _TESTS
_MOST_FOLDERS = 3
_MOST_TRIED = 16
_MOST_NAMES = 60
_MOST_FILES = 24  # tried for the outline
_NOUN = r"(?:pastas?|diret[oó]rios?|pacotes?|m[oó]dulos?|folders?|director(?:y|ies)|packages?|modules?|carpetas?|paquetes?)"
_PATH = r"[`\"']?((?:\.{0,2}/)?[\w@.+-]+(?:/[\w@.+-]+)*)/?[`\"']?"
_AFTER = re.compile(rf"(?i)\b{_NOUN}[ \t]+(?!(?:do|da|de|dos|das|que|of|in|the|for|is|and|e|del)\b){_PATH}")
_AND = re.compile(rf"(?i)(?:[ \t]*,[ \t]*|[ \t]+(?:e|and|y|ou|or)[ \t]+)(?:{_NOUN}[ \t]+)?{_PATH}")
_BEFORE = re.compile(rf"(?i)(?<![\w/@.+-])(?!(?:os?|as?|the|n[ao]s?|d[ao]s?|uma?|this|that|each|every|est[ae]|ess[ae]|n?est[ae]|el|la|una?|cada|qual|which|que)\b){_PATH}[ \t]+{_NOUN}\b")
_SLASHED = re.compile(r"(?<![\w/.:@+-])[`\"']?((?:\./)?[\w@.+-]+(?:/[\w@.+-]+)+)/?[`\"']?(?![\w/])")
_TRAILING = re.compile(r"(?<![\w/.:@+-])[`\"']?([\w@.+-]+)/[`\"']?(?![\w/])")


def _by_the_way(question):
    """The bare words before `folder` or `module`, which can also be what kind of folder it is: `the static folder`, `the main module`."""
    said = {match[1] for pattern in (_AFTER, _SLASHED, _TRAILING) for match in pattern.finditer(question)}
    return {match[1] for match in _BEFORE.finditer(question) if match[0][0] not in "`\"'"} - said


def asked(question):
    """The texts of a question that can name a folder, the ones that say so first, or None."""
    found = []
    for match in _AFTER.finditer(question):
        while match and len(found) < _MOST_TRIED:  # `os pacotes web, api e core`
            found.append(match[1])
            match = _AND.match(question, match.end())
    found += [match[1] for pattern in (_SLASHED, _TRAILING, _BEFORE) for match in pattern.finditer(question)][:_MOST_TRIED]
    names = dict.fromkeys(name.removeprefix("./").strip("/").rstrip(".") for name in found if name.strip("./"))
    return tuple(name for name in names if PurePosixPath(name).suffix.casefold() not in _SOURCE_SUFFIXES) or None


def _folders(paths):
    return {"/".join(parts[:end]) for path in paths if (parts := path.split("/")[:-1]) for end in range(1, len(parts) + 1)}


def matching(paths, known, name):
    """The folders with this name or this end, among the `known` ones that hold these paths."""
    found = [name] if name in known else ([path for path in known if f"/{path}".endswith(f"/{name}")]
                                          or [path for path in known if f"/{path}".casefold().endswith(f"/{name.casefold()}")])
    if len(found) > 1:  # Java keeps the same package in `src/main` and `src/test`
        found = [path for path in found if any(file.startswith(path + "/") and not is_test(file) for file in paths)] or found
    # `converters` is also in `converters/markdown/converters`: the outer one holds the others.
    return [path for path in found if not any(path.startswith(other + "/") for other in found)]


def named(paths, name):
    """The one folder that a command names, or "" for a file, for none and for many."""
    name = name.replace("\\", "/").removeprefix("./").strip("/")
    found = matching(paths, _folders(paths), name) if name and not any(f"/{path}".casefold().endswith(f"/{name.casefold()}") for path in paths) else []
    return found[0] if len(found) == 1 else ""


def folders(paths, question):
    """([the folders that a question names], the question without them). A name that none or many folders have does not count."""
    names = asked(question) or ()
    known = _folders(paths) if names else ()
    result, rest, loose = [], question, _by_the_way(question)
    for name in names:
        found = matching(paths, known, name)
        if len(found) != 1 or any(f"/{path}".casefold().endswith(f"/{name.casefold()}") for path in paths):
            continue
        if name in loose and set(found[0].casefold().split("/")[:-1]) & _NOT_THE_PROJECT:
            continue  # `examples/tutorial/static` is not the static folder of the project
        if found[0] not in result:
            result.append(found[0])
        rest = re.sub(rf"(?i)(?:\b{_NOUN}[ \t]+)?[`\"']?(?<![\w/])(?:\./)?{re.escape(name)}/?(?!\w)[`\"']?(?:[ \t]+{_NOUN}\b)?", " ", rest)
    return result[:_MOST_FOLDERS], rest


def select(index, revision, budget, question):
    """The files of the folders that a question names, or None when it names none."""
    known = readable(index)
    found, rest = folders(known, question)
    if not found or named_words(rest):
        return None  # the code that the question names answers it
    inside = {name for name in known if name.startswith(tuple(f"{path}/" for path in found))}
    part = replace(index, entries={name: entry for name, entry in index.entries.items() if name in inside},
                   oversized={name: entry for name, entry in index.oversized.items() if name in inside},
                   size_limits={name: limit for name, limit in index.size_limits.items() if name in inside})
    note = "\n".join(_note(path, [name for name in inside if name.startswith(path + "/")]) for path in found)
    room = budget - len(note.encode("utf-8")) - 1
    if project_context.kind(rest) is None and (context := word_context.select(part, revision, room, rest)) and not word_context.nothing_found(context):
        return _attach_citations(context, note, "", ())
    return _outline(part, revision, budget, question, note)


def _outline(part, revision, budget, question, note):
    try:
        chosen = project_context.key_files(part, readable(part), revision.policy.includes)[:_MOST_FILES]
        texts = snapshot.read_inventory(part, [path for path in chosen if path in part.entries]).files
        files, left = {}, []
        for path in chosen:
            text = texts.get(path) if path in part.entries else snapshot.oversized_text(part, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0]
            if text is not None and not privacy_flags({path: text}):
                files[path] = text
        while files:
            shown = f"\nsem o conteúdo nas fontes: {', '.join(map(_shown, left[::-1]))}" if left else ""
            context = file_overview.select(revision, files, budget - len((note + shown).encode("utf-8")) - 2, question)
            result = context and _attach_citations(context, note + shown, "", ())
            # A file with only a few lines of its outline says little: fewer files with more of each say more.
            if result and result.size_bytes <= budget and (len(files) <= 3 or _enough(context)):
                return result
            left.append(files.popitem()[0])
    except (ValueError, OSError):
        return None
    return None


def _enough(context):
    """Whether every file goes with its whole outline, which is when no note says that lines are missing."""
    return not any(note.startswith(file_overview.PARTIAL) for note in context.notes)


def _note(path, inside):
    names = sorted(name.removeprefix(path + "/") for name in inside)
    if len(names) <= _MOST_NAMES:
        return f"{NOTE}{_shown(path)}: {', '.join(map(_shown, names))}"
    held = {}
    for name in names:
        held.setdefault(name.partition("/")[0] if "/" in name else ".", []).append(name)
    rows = [f"{_shown(name)} ({len(items)} {(language_for(items[0]) or '?').partition(' / ')[0]})" for name, items in sorted(held.items(), key=lambda item: (-len(item[1]), item[0]))]
    more = f" e mais {len(rows) - _MOST_NAMES} pastas" if len(rows) > _MOST_NAMES else ""
    return f"{NOTE}{_shown(path)}: {len(names)}, em {', '.join(rows[:_MOST_NAMES])}{more}"


def _shown(path):
    return envelope.escape(display_path(path))
