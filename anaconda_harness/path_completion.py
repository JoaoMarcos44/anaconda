"""Paths for the Tab key: the committed files of the scope, in path commands and in questions."""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from contextlib import nullcontext
from functools import lru_cache, partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from ._syntax.outline import supports_definitions, supports_imports
from .display import safe_text
from .languages import language_for
from .privacy import display_path

if TYPE_CHECKING:
    from .policy import ScopePolicy

_LAST_WORD = re.compile(r"(?:^|[\s\"'`(\[,;])([\w@.][\w@./\\+-]+)$")
_LIMIT = 100


def _shown(text: str) -> bool:
    return display_path(text) == text and safe_text(text) == text


def candidates(paths: Iterable[str], command: str, prefix: str, scope_root: str = ".") -> Iterator[tuple[str, str]]:
    """(path, kind) of the files, and the folders for /escopo, that start with the typed text or have such a file name."""
    folders, listed = set(), False
    for path in paths:
        if not path.replace("\\", "/").casefold().startswith(prefix):
            continue
        if command == "fatiar" and not language_for(path):
            continue
        if command == "buscar" and not path.casefold().endswith(".py"):
            continue
        if command == "defs" and not supports_definitions(path):
            continue
        if command == "imports" and not supports_imports(path):
            continue
        if not _shown(path):
            continue
        if command == "escopo":
            for parent in reversed(PurePosixPath(path).parents[:-1]):
                folder = str(parent)
                if not parent.is_relative_to(scope_root) or not folder.casefold().startswith(prefix) or folder in folders:
                    continue
                if _shown(folder):
                    folders.add(folder)
                    listed = True
                    yield folder, "pasta"
        listed = True
        yield path, ""
    if listed or command not in {"ler", "fatiar", "analisar", "escopo", ""} or len(prefix) < 2 or "/" in prefix:
        return
    # In a large project the person knows the file name, not its folder.
    named = [path for path in paths if path[path.rfind("/") + 1:].casefold().startswith(prefix)
             and (command != "fatiar" or language_for(path))]
    for path in sorted(named, key=lambda path: (len(path) - path.rfind("/"), path)):  # the closest name first
        if _shown(path):
            yield path, ""


def of_a_file(paths: Iterable[str], argument: str, names) -> Iterator[tuple[str, int]]:
    """(name, how far back it starts) for `src/a.py:tot` in /ler and /fatiar. `names(path)` reads the functions of a file."""
    written, colon, typed = argument.rpartition(":")
    if len(written) > 1 and written[0] in "\"'" and written[-1] == written[0]:
        written = written[1:-1]
    path = written.replace("\\", "/").removeprefix("./")
    if not colon or not path or names is None or typed[:1].isdecimal():
        return
    folded = path.casefold()
    matches = [known for known in paths if known.casefold() == folded]
    if path not in matches and len(matches) != 1:
        return
    typed = typed.replace("::", ".").casefold()
    for name in names(path):
        if name.casefold().startswith(typed) or name.rpartition(".")[2].casefold().startswith(typed):
            yield name, -len(argument.rpartition(":")[2])


def in_question(paths: Iterable[str], text: str) -> Iterator[tuple[str, int]]:
    """(path, how far back it starts) for the last word of a question."""
    if (word := _LAST_WORD.search(text[-512:])) is None:
        return
    typed = word[1].removeprefix("@")
    if len(typed) < 2:
        return
    prefix = typed.replace("\\", "/").removeprefix("./").casefold()
    count = 0
    for path, _ in candidates(paths, "", prefix):
        if any(char.isspace() for char in path):
            continue  # A question does not quote paths.
        yield path, -len(word[1])
        count += 1
        if count == _LIMIT:
            return


class MenuState(NamedTuple):
    revision: tuple[Path, str]
    selection: tuple
    policy: ScopePolicy


def menu_state(session, location) -> MenuState:
    """Use Git's answer when dates cannot establish HEAD. A staged ledger can also invalidate the policy."""
    from . import git_cache, snapshot
    from .policy import policy_for

    with git_cache.during(session.git_cache) if git_cache.current() is None else nullcontext():
        revision = snapshot.repository_revision(location)
        selection = location, session.lookup_scope(location), session.include_config, session.data_dir
        return MenuState(revision, selection, policy_for(session.data_dir, revision[0]))


class Listing(NamedTuple):
    state: MenuState | None
    paths: tuple[str, ...]


class Menu:
    """A single prompt may stay open across several commits or policy changes."""

    def __init__(self, session):
        self.session = session
        self.listing: Listing | None = None
        self._names = lru_cache(maxsize=8)(partial(function_names, session))

    def paths(self) -> tuple[str, ...]:
        paths = kept(self.session) or load(self.session)
        chosen, filtered_state = self.session.tab_filter
        current = Listing(filtered_state if chosen else self.session.tab_state, paths)
        # A second prompt may already have refreshed the session's paths.
        if current != self.listing:
            self._names.cache_clear()
            self.listing = current
        return paths

    def names(self, path: str) -> tuple[str, ...]:
        return self._names(path) if self.paths() else ()


def load(session) -> tuple[str, ...]:
    """The eligible paths at HEAD and the large files that /ler opens. Nothing is sent and no error interrupts the typing."""
    from .name_definitions import readable
    from .policy import permitted_inventory
    if session.tab_paths:
        kept(session)
        if session.tab_paths:
            return session.tab_paths
    try:
        location = session.lookup_repository(announce=False)
        scope, state = session.lookup_scope(location), menu_state(session, location)
        index = permitted_inventory(session.data_dir, location, scope, include_config=session.include_config)
        paths = tuple(sorted(readable(index)))
        if (index.repo, index.commit) != state.revision or state != menu_state(session, location):
            return ()  # The menu changed while the paths were being collected. The next Tab can retry.
    except Exception:  # noqa: BLE001 - outside a repository, without a commit or with an unreadable policy: no paths
        return ()
    session.indexed_directory, session.tab_paths, session.tab_state = index.scope, paths, state
    return session.tab_paths


_MOST_NAMES = 200


def function_names(session, path: str) -> tuple[str, ...]:
    """The functions and types that a file of the commit declares, for `/ler src/a.py:`. A file with a possible secret gives none."""
    from . import snapshot
    from .path_spelling import spelled, within_directory
    from .policy import permitted_inventory
    from .privacy import privacy_flags
    from .question_focus import definitions
    try:
        location = session.lookup_repository(announce=False)
        known = kept(session)
        if not known and session.paths:
            known = load(session)  # An unfiltered /index can also precede a case-insensitive lookup.
        if known and path not in known:
            # A sibling differing only in case might be absent from a filtered menu.
            path = spelled(snapshot.repository_root(location), path)
            if path not in known:
                return ()
        if not within_directory(path, session.lookup_scope(location)):
            return ()
        index = permitted_inventory(session.data_dir, location, path, include_config=session.include_config)
        text = snapshot.read_inventory(index, [path]).files.get(path) if path in index.entries else snapshot.oversized_text(
            index, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0]
        if text is None or privacy_flags({path: text}):
            return ()
        found = [(item.first, name) for item in definitions(path, text) for name in (item.owner, item.name) if name]
        state = menu_state(session, location)
        if state.revision != (index.repo, index.commit) or not state.policy.includes(path):
            return ()
    except Exception:  # noqa: BLE001 - as in `load`: no error interrupts the typing
        return ()
    return tuple(dict.fromkeys(name for _, name in sorted(found) if _shown(name) and ":" not in name))[:_MOST_NAMES]


def kept(session) -> tuple[str, ...]:
    """Reuse Tab paths while the commit and profile are unchanged.

    `/indexar --linguagem=Java` limits them to what it listed.
    """
    chosen, before = session.tab_filter
    if not chosen and not session.tab_paths:
        return ()
    try:
        location = session.lookup_repository(announce=False)
        state = menu_state(session, location)

        if chosen and (before is None or before.revision != state.revision or before.selection != state.selection):
            chosen, session.tab_filter = (), ((), None)
        elif chosen and before != state:
            chosen = tuple(path for path in chosen if state.policy.includes(path))
            session.tab_filter = chosen, state
        if session.tab_paths and session.tab_state != state:
            session.tab_paths, session.tab_state = (), None
    except Exception:  # noqa: BLE001 - an unreadable checkout or profile cannot supply suggestions
        session.clear_index()
        return ()
    return chosen or session.tab_paths
