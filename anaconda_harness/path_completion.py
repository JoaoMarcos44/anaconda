"""Paths for the Tab key: the committed files of the scope, in path commands and in questions."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import nullcontext
from functools import lru_cache, partial
from itertools import tee
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from ._syntax.outline import supports_definitions, supports_imports
from .display import safe_text
from .languages import language_for
from .privacy import display_path

if TYPE_CHECKING:
    from .policy import ScopePolicy

_LAST_WORD = re.compile(r"(?:^|[\s\"'`(\[,;])([\w@.][\w@./\\+-]+)\Z")
_LIMIT = 100


def _shown(text: str) -> bool:
    return display_path(text) == text and safe_text(text) == text


def _prefixed(paths: Iterable[str], prefix: str, ending: str = "") -> Iterator[str]:
    """Scan a normalized prefix without collecting or sorting the inventory."""
    for path in paths:
        if ending and not path.endswith(ending):
            continue
        if not prefix:
            yield path
            continue
        folded = path.casefold()
        if "\\" in folded:
            folded = folded.replace("\\", "/")
        if folded.startswith(prefix):
            yield path


class _MatchRange(NamedTuple):
    languages: tuple[str, ...]
    prefix_size: int
    ending_size: int
    start: int
    stop: int

    def covers(self, paths, prefix, ending, languages):
        if self.languages and self.languages != languages:
            return False
        first = paths[self.start]
        if self.ending_size and not ending.endswith(first[-self.ending_size:]):
            return False
        return not self.prefix_size or prefix.startswith(first.replace("\\", "/").casefold()[:self.prefix_size])


class PathIndex:
    """An immutable listing and lazy matches for file names and symbol selectors."""

    def __init__(self, paths: Iterable[str]):
        self.paths = tuple(paths)
        # Two bounded spans: plain prefixes and queries with text after the cursor.
        self._ranges: list[_MatchRange | None] = [None, None]
        self._last: tuple[tuple[str, ...], str, int, tuple[str, ...]] = ((), "", 0, ())
        self._initials: frozenset[str] | None = None
        self._same_file: tuple[str, ...] = ()
        self._colon_paths: tuple[str, ...] | None = None

    def starting(self, prefix: str, languages: tuple[str, ...] = (), *, ending: str = "") -> Iterator[str]:
        """Reuse only ranges that contain every possible match, before checking command and visibility."""
        if not prefix and not languages and not ending:
            yield from self.paths
            return
        paths = self.paths
        start, stop = 0, len(paths)
        for span in self._ranges:
            if span and span.covers(paths, prefix, ending, languages):
                start, stop = max(start, span.start), min(stop, span.stop)
        slot = int(bool(ending))
        options: Iterable[str] = paths if stop - start == len(paths) else map(paths.__getitem__, range(start, stop))
        first = None
        cursor = start
        if prefix or ending:
            options = _prefixed(options, prefix, ending)
        for path in options:
            if languages and language_for(path) not in languages:
                continue
            # Locate only hits. The cursor never goes back, even for duplicate paths.
            cursor = paths.index(path, cursor, stop) + 1
            if first is None:
                first = cursor - 1
                # The menu may stop at 100 results. Keep canonical labels and positions, never typed text.
                self._ranges[slot] = _MatchRange(languages, len(prefix), len(ending), first, stop)
            yield path
        if first is not None:
            # Only exhaustion rules out later matches, including disjoint Unicode spellings.
            self._ranges[slot] = _MatchRange(languages, len(prefix), len(ending), first, cursor)

    def with_colon(self) -> tuple[str, ...]:
        """A symbol suffix can also match an actual path only if it contains a colon."""
        if self._colon_paths is None:
            self._colon_paths = tuple(path for path in self.paths if ":" in path)
        return self._colon_paths

    def spellings(self, folded: str) -> tuple[str, ...]:
        """Keep one set of names from the inventory, never the user's selector or a miss."""
        if self._same_file and self._same_file[0].casefold() == folded:
            return self._same_file
        matches = tuple(path for path in self.paths if path.casefold() == folded)
        if matches:
            self._same_file = matches
        return matches

    def __iter__(self) -> Iterator[str]:
        return iter(self.paths)

    def has_ending(self, ending: str) -> bool:
        """A missing ending rules out both the direct scan and the basename fallback."""
        span = self._ranges[1]
        if span and self.paths[span.start].endswith(ending):
            return True
        for path in self.paths:
            if path.endswith(ending):
                return True
        return False

    def refined(self, prefix: str, languages: tuple[str, ...] = (), ending: str = "") -> Iterable[str] | None:
        if self._initials is not None and prefix[:1] not in self._initials:
            return ()
        previous, miss, ending_size, names = self._last
        if not miss or (previous and previous != languages) or not prefix.startswith(miss):
            return None
        # A direct path could have been excluded only by its ending.
        if ending_size and not ending.endswith(names[0][-ending_size:]):
            return None
        if prefix == miss:
            return names
        return (path for path in names if path.rpartition("/")[2].casefold().startswith(prefix))

    def ranked(self, prefix: str, *, remember: bool, languages: tuple[str, ...] = (), ending: str = "") -> tuple[str, ...]:
        # Sort by shortest file name, then path, without allocating a key per path.
        lengths: dict[int, list[str]] = {}
        for path in self.paths:
            if ending and not path.endswith(ending):
                continue
            name = path.rpartition("/")[2]
            if name.casefold().startswith(prefix):
                lengths.setdefault(len(name), []).append(path)
        for group in lengths.values():
            group.sort()
        names = tuple(path for size in sorted(lengths) for path in lengths[size])
        if remember and names and len(prefix) <= 512:
            # Only retain inventory text. A miss can be a word from a private question.
            stem = names[0].rpartition("/")[2].casefold()[:len(prefix)]
            self._last = languages, stem, len(ending), names
        elif remember and not ending and not names and self._initials is None:
            self._initials = frozenset(part[0].casefold()[0] for path in self.paths
                                       for part in (path, path.rpartition("/")[2]) if part)
        return names


def _eligible(path: str, command: str) -> bool:
    """Check each command independently, even when its file-name order is cached."""
    if not command and any(char.isspace() for char in path):
        return False  # A question does not quote paths.
    if command == "fatiar" and not language_for(path):
        return False
    if command == "buscar" and not path.casefold().endswith(".py"):
        return False
    if command == "defs" and not supports_definitions(path):
        return False
    if command == "imports" and not supports_imports(path):
        return False
    return _shown(path)


def candidates(paths: Iterable[str], command: str, prefix: str, scope_root: str = ".", *,
               languages: tuple[str, ...] = (), ending: str = "") -> Iterator[tuple[str, str]]:
    """(path, kind) for matching paths and folders, falling back to the file name."""
    if ":" in prefix and isinstance(paths, PathIndex):
        paths = paths.with_colon()
        if not paths:
            return
    by_name = command in {"ler", "fatiar", "analisar", "escopo", ""} and len(prefix) >= 2 and "/" not in prefix
    # A folder can end with the requested text even if none of its children do.
    file_ending = "" if command == "escopo" else ending
    fallback = paths if by_name else None
    if by_name and isinstance(paths, PathIndex):
        cached = paths.refined(prefix, languages, file_ending)
        if cached is not None:
            yield from _named(cached, command, languages, ending)
            return
        if file_ending and not paths.has_ending(file_ending):
            return
    elif by_name and isinstance(paths, Iterator):
        # Preserve the fallback for one-shot inputs without delaying the first direct result.
        paths, fallback = tee(paths)

    folders, matched = set(), False
    direct = paths.starting(prefix, languages, ending=file_ending) if isinstance(paths, PathIndex) else (
        path for path in _prefixed(paths, prefix, file_ending) if not languages or language_for(path) in languages)
    for path in direct:
        matched = True
        if not _eligible(path, command):
            continue
        fallback = None
        if command == "escopo":
            for parent in reversed(PurePosixPath(path).parents[:-1]):
                folder = str(parent)
                if not parent.is_relative_to(scope_root) or not folder.casefold().startswith(prefix) or folder in folders:
                    continue
                if (not ending or folder.endswith(ending)) and _shown(folder):
                    folders.add(folder)
                    yield folder, "pasta"
            if ending and not path.endswith(ending):
                continue
        yield path, ""
    if fallback is not None:
        # A miss inside a language selection says nothing about files in other languages.
        index = fallback if isinstance(fallback, PathIndex) else PathIndex(fallback)
        ranked = index.ranked(prefix, remember=not matched, languages=languages, ending=file_ending)
        yield from _named(ranked, command, languages, "" if file_ending else ending)


def _named(paths: Iterable[str], command: str, languages: tuple[str, ...], ending: str) -> Iterator[tuple[str, str]]:
    for path in paths:
        if ending and not path.endswith(ending):
            continue
        if (not languages or language_for(path) in languages) and _eligible(path, command):
            yield path, ""


def of_a_file(paths: Iterable[str], argument: str, names, *, slicing: bool = False) -> Iterator[tuple[str, int]]:
    """(name, offset) for PATH:prefix, PATH:Type.prefix or PATH:Type::prefix."""
    # Only a single colon introduces the symbol. A path can itself contain colons.
    split = None
    for match in re.finditer(r"(?<!:):(?!:)", argument):
        split = match.start()
    if split is None:
        return
    written, typed = argument[:split], argument[split + 1:]
    if len(written) > 1 and written[0] in "\"'" and written[-1] == written[0]:
        written = written[1:-1]
    path = written.replace("\\", "/").removeprefix("./")
    if not path or names is None or typed[:1].isdecimal():
        return
    if slicing and language_for(path) == "Python":
        return  # Python slices require a line inside the function.
    folded = path.casefold()
    matches = (paths.spellings(folded) if isinstance(paths, PathIndex)
               else tuple(known for known in paths if known.casefold() == folded))
    if path not in matches and len(matches) != 1:
        return
    # The loader checks the typed spelling against the full Git inventory.
    # A filtered menu alone cannot resolve a case-insensitive alias.
    prefix = typed.replace("::", ".").casefold()
    for name in names(path):
        if name.casefold().startswith(prefix) or name.rpartition(".")[2].casefold().startswith(prefix):
            yield name.replace(".", "::") if "::" in typed else name, -len(typed)


def in_question(paths: Iterable[str] | Callable[[], Iterable[str]], text: str, *,
                ending: str = "") -> Iterator[tuple[str, int]]:
    """(path, how far back it starts) for the last word of a question."""
    # Start one character earlier so a truncated word cannot look like a new token.
    word = _LAST_WORD.search(text, max(0, len(text) - 513))
    if word is None or len(word[1]) > 512:
        return
    typed = word[1].removeprefix("@")
    if len(typed) < 2:
        return
    prefix = typed.replace("\\", "/").removeprefix("./").casefold()
    if callable(paths):
        paths = paths()
    count = 0
    for path, _ in candidates(paths, "", prefix, ending=ending):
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
