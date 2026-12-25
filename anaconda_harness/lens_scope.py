"""Signals of the lenses in the whole scope, for `/lentes auto`.

A review reads one batch of files. This local scan looks into every file of the scope in a supported language, the code
before its tests, so the person can choose what to review. Nothing leaves this machine.
"""
from __future__ import annotations

import time
from collections import Counter
from pathlib import PurePosixPath

from . import lenses, name_definitions, snapshot
from .engineering_context import is_test_path
from .scope_lookup import MAX_EXCERPT_FILE_BYTES

_SECONDS = 20.0
_BATCH_SECONDS = 6.0  # one slow batch leaves time for the others


def scan(index) -> dict:
    """The signals of each lens with a sink, how many files were looked into and the kinds of file without a lens."""
    deadline = time.monotonic() + _SECONDS
    readable = name_definitions.readable(index)
    known = {path: entry for path, entry in readable.items() if lenses.supports(path)}
    entries = {path: entry for path, entry in known.items() if entry.size <= MAX_EXCERPT_FILE_BYTES}
    signals, read, complete = {}, 0, len(entries) == len(known)
    for group in _groups(entries):
        if time.monotonic() >= deadline:
            complete = False
            break
        try:
            texts = {path: snapshot.text_of(contents)[0] for path, contents in snapshot.scan(index, group, deadline)}
        except (ValueError, OSError):
            complete = False
            break
        choice = lenses.select({path: text for path, text in texts.items() if text is not None},
                               seconds=min(_BATCH_SECONDS, max(0.0, deadline - time.monotonic())))
        if choice.exhausted:  # some signals of these files may be missing
            complete = False
        else:
            read += len(texts)
        for ident, found in choice.signals_by_lens.items():
            sinks = {signal.path for signal in found if signal.role == "sink"}
            signals.setdefault(ident, []).extend(signal for signal in found if signal.path in sinks)
    return {
        "lentes": [{"lente": item.id, "sinais": [f"{s.path}:{s.line} ({s.role})" for s in signals[item.id]]}
                   for item in lenses.load() if signals.get(item.id)],
        "arquivos": {"total": len(known), "lidos": read},
        "sem_lente": dict(Counter(_kind(path) for path in readable.keys() - known.keys()).most_common()),
        "completo": complete,
    }


def _kind(path):
    file = PurePosixPath(path)
    return file.suffix.casefold() or file.name


def _groups(entries):
    """Batches with the size of one capture, the files of a directory together: a wrapper is often beside its callers."""
    group, used = {}, 0
    for path in sorted(entries, key=lambda path: (is_test_path(path), str(PurePosixPath(path).parent), path)):
        size = entries[path].size
        if group and (len(group) >= snapshot.MAX_FILES or used + size > snapshot.MAX_TOTAL_BYTES):
            yield group
            group, used = {}, 0
        group[path] = entries[path]
        used += size
    if group:
        yield group
