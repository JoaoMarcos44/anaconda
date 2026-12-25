"""A function declared inside another one: the question about it needs the function that holds it.

`question_mentions.definitions` lists the functions of modules and types. A nested one, such as `def inner` in a decorator or
`const send = () => ...` in a component, has no entry there, so its question used to carry the whole file.
"""
from __future__ import annotations

from pathlib import PurePosixPath

from . import lazy_re as re
from . import question_focus, scope_lookup
from .context_callers import _INFERENCE_SUFFIXES, _MAX_HOMONYMS, _as_companions, _files_naming, _read_all
from .planning import inventory_order
from .privacy import privacy_flags
from .source_layout import _masked

_MAX_LINE = 2_000


def _declaration(name):
    name = re.escape(name)
    value = r"(?:async\b|func\b|function\b|lambda\b|\([^()]*\)[ \t]*(?::[^=()]*)?=>|\{|\||\[[^\[\]]*\][ \t]*\(|[\w$]+[ \t]*=>)"
    return re.compile(rf"(?<![\w$.])(?:(?:def|function\*?|func|fun|fn)[ \t]+{name}(?![\w$])"
                      rf"|(?:(?:const|let|var|val|auto)[ \t]+(?:mut[ \t]+)?)?{name}[ \t]*(?::[^=:]*)?(?::=|=)[ \t]*{value})")


def _holders(path, source, name):
    """The functions of the file that declare `name` inside, or none when it is also a function on its own."""
    found = question_focus.definitions(path, source)
    if any(d.leaf == name for d in found):
        return []
    declared = _declaration(name)
    rows = _masked(PurePosixPath(path).suffix.casefold(), source) or ()
    lines = [n for n, row in enumerate(rows, 1) if name in row and len(row) <= _MAX_LINE and declared.search(row)]
    holders = (question_focus.enclosing(found, line) for line in lines)
    return list(dict.fromkeys(d for d in holders if d is not None))


def inside(files, names):
    """Whether the one cited file declares the one asked name only inside a function. Java has none and keeps its route."""
    if len(files) != 1 or len(names) != 1:
        return False
    (path, source), = files.items()
    return names[0] in source and not path.casefold().endswith(".java") and bool(_holders(path, source, names[0]))


def holder(index, name: str, path: str | None = None):
    """(definition, its source, the others, 0) of the few functions that declare the name inside, or None."""
    if not name.replace("$", "_").isidentifier():
        return None
    paths = [p for p in inventory_order(index.entries, {}) if p.casefold().endswith(_INFERENCE_SUFFIXES)
             and not p.casefold().endswith(".java") and path in (None, p)]
    files = _files_naming(index, paths, (name,)) if scope_lookup.exceeds_capture(index, paths) else _read_all(index, paths)
    if not files:
        return None
    chosen = [d for p, source in files.items() if name in source for d in _holders(p, source, name)]
    if not 0 < len(chosen) <= _MAX_HOMONYMS:
        return None
    blocked = {d.path for d in chosen if privacy_flags({d.path: files[d.path]})}
    target, *others = sorted(chosen, key=lambda d: d.path in blocked)
    return target, files[target.path], _as_companions(others, files), 0
