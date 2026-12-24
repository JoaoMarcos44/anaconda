"""Uses of a name for `/buscar callers:` when the scope has no Python function with it.

The proof of a call through the imports covers Python functions. For the other languages, and for methods, the search
lists the places that write the name in code. Nothing leaves the machine.
"""
from __future__ import annotations

import re
import time

from . import question_focus, scope_lookup, snapshot, usage_context
from .context_callers import _without_secrets
from .languages import SCRIPT_SUFFIXES, language_for
from .slicing import physical_lines

MAX_ROWS = 40
_SECONDS = 6.0
_MOST_BYTES = 24 * 1024 * 1024  # They stay on this machine, unlike the sources of a question.
_SNIPPET = 160
_MAX_PROVEN = 6  # definitions with the same name


def _row(path, line, lines, name=""):
    text = lines[line - 1].strip()
    return {"path": path, "line": line, "function": name, "snippet": text[:_SNIPPET], "snippet_truncated": len(text) > _SNIPPET}


def _files_writing(index, name, deadline):
    """({path: text} of the files that write the name, tests last, and whether the time or the space ran out)."""
    word = re.compile(rb"(?<![\w$])" + re.escape(name.encode("utf-8")) + rb"(?![\w$])")
    large = {path: entry for path, entry in index.oversized.items() if entry.size <= scope_lookup.MAX_EXCERPT_FILE_BYTES}
    entries = {path: entry for path, entry in {**index.entries, **large}.items() if language_for(path)}
    texts, used, partial = {}, 0, False
    try:
        for path, contents in snapshot.scan(index, entries, deadline):
            if not word.search(contents):
                continue
            if used + len(contents) > _MOST_BYTES:
                partial = True
                break
            if (text := snapshot.text_of(contents)[0]) is not None:
                texts[path] = text
                used += len(contents)
    except ValueError:
        partial = True  # Out of time: what was read still answers.
    return dict(sorted(texts.items(), key=lambda item: (usage_context._is_test(item[0]), item[0]))), partial


def find(index, name: str, *, owner: str = "") -> dict | None:
    """The definitions and the uses of a name in the authorized files, or None when nothing writes it."""
    deadline = time.monotonic() + _SECONDS
    files, partial = _files_writing(index, name, deadline - _SECONDS / 2)
    files, withheld = _without_secrets(files)
    alias = re.compile(rf"(?<![\w$]){re.escape(name)}\s+as\s+([A-Za-z_]\w*)")
    defined, places, others = [], [], 0
    for path, source in files.items():
        if time.monotonic() >= deadline:
            partial = True
            break
        definitions, lines = question_focus.definitions(path, source), physical_lines(source)
        own = [d for d in definitions if d.leaf == name]
        chosen = [d for d in own if owner in ("", d.owner)]
        others += len(own) - len(chosen)
        defined += [(d, _row(path, d.first, lines, d.name)) for d in chosen]
        for line in sorted(usage_context._uses(path, source, {name, *alias.findall(source)}, definitions, name)):
            inside = question_focus.enclosing(definitions, line)
            if inside not in chosen:  # A recursion says nothing about who uses the function.
                places.append(_row(path, line, lines, inside.name if inside else ""))
    if not (places or defined) or owner and not defined:
        return None
    for row in places[:MAX_ROWS]:
        row["import_proven"] = len(defined) + others <= _MAX_PROVEN and row["path"].casefold().endswith(SCRIPT_SUFFIXES) and any(
            usage_context._reaches(index, row["path"], files[row["path"]], target) for target, _ in defined)
    return {"name": f"{owner}.{name}" if owner else name, "definitions": [row for _, row in defined[:MAX_ROWS]],
            "matched_definitions": len(defined), "places": places[:MAX_ROWS], "matched_places": len(places),
            "files": len({row["path"] for row in places}), "partial": partial, "withheld": bool(withheld)}


def blocks(uses: dict, commit: str) -> list:
    """The screen of the result: the places first, each with its function, then the definitions."""
    from .display import safe_text
    from .i18n import tr
    from .terminal_views import _count, _path_label
    from .theme import Field, Line, Note, Spans, Title
    count, places = uses["matched_places"], uses["places"]
    result = [Title(f"Uses of {safe_text(uses['name'])}", note=f"{tr(_count(count, 'place', 'places'))} · {tr(_count(uses['files'], 'file', 'files'))}")]
    for row in places:
        inside = "  " + tr(f"in {safe_text(row['function'])}") if row["function"] else ""
        result += [Spans((("accent", f"{_path_label(row['path'])}:{row['line']}"), ("muted", inside)), hang=2),
                   Spans((("", "    " + safe_text(row["snippet"])),), hang=4, data=True)]
    if not places:
        result.append(Line("Nothing in the scope uses this name.", "muted"))
    if count > len(places):
        result.append(Note(f"Showing the first {len(places)}. Use /scope PATH to focus on one directory.", "info"))
    if uses["partial"]:
        result.append(Note("The search was partial. Use /scope PATH and repeat it to focus on one directory.", "warn"))
    if uses["withheld"]:
        result.append(Line("Files with a possible secret were left out.", "muted"))
    for row in uses["definitions"][:5]:
        result.append(Field("Defined in", f"{_path_label(row['path'])}:{row['line']}", data=True))
    if (count := uses["matched_definitions"]) > 5:
        result.append(Line(f"{count} definitions have this name. Use callers:TYPE.NAME to choose the type.", "muted"))
    if any(not row["import_proven"] for row in places):
        result.append(Line("Found by the name in code. Another function with the same name can be the one called.", "muted"))
    return [*result, Field("Commit", safe_text(commit[:12]))]
