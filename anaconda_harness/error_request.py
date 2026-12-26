"""The files of `corrija esse erro: Traceback …`: the ones where the error happened, and not the paths of another computer."""
from __future__ import annotations

from typing import NamedTuple

from . import engineering_context, error_places, error_text, patch_kind, snapshot
from .development_targets import Selection, find_targets
from .patching import _protected

_MOST_FILES = 3


class Asked(NamedTuple):
    found: Selection
    text: str  # the request, with the places in the way the repository names them
    kind: str
    places: tuple[str, ...]


def _tested(index, tests) -> list[str]:
    """The code that the tests of a failure import."""
    files = snapshot.read_inventory(index, [path for path in tests if path in index.entries]).files
    return [path for path in engineering_context.dependency_paths(files, list(index.entries), index.scope) if not _protected(path)]


def files(index, revision, text: str) -> Asked | None:
    """The targets for a request with a pasted error, or None when it has none that needs this."""
    meant = error_places.marked(text, lambda: index, lambda: revision)
    if meant == text or meant == error_places.SETUP_QUESTION:
        return None
    kind = patch_kind.of(error_text.before(text))
    readable = {**index.entries, **snapshot.large_files(index)}
    places = [place for place in error_places.cited(text, lambda: index) if place.path in readable]
    if not places:
        return Asked(find_targets(index, meant), text, kind, ())
    paths = list(dict.fromkeys(place.path for place in places if not _protected(place.path)))
    code = [path for path in paths if not engineering_context.is_test_path(path)][:_MOST_FILES] or _tested(index, paths)[:_MOST_FILES]
    if not code:
        code = paths[:_MOST_FILES]
    if not code:
        return None
    shown = tuple(f"{place.path}:{place.line}" for place in places)
    return Asked(Selection(targets=tuple(code), tests=engineering_context.suggested_tests(tuple(code), list(index.entries))),
                 f"{text}\n\nPlaces of the error in this repository: {', '.join(shown)}", kind, shown)


def about_the_computer(text: str, index) -> bool:
    """Whether the error is about a program or package that is missing, which a patch does not solve."""
    return error_places.marked(text, lambda: index) == error_places.SETUP_QUESTION
