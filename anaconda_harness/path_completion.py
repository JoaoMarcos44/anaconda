"""Paths for the Tab key: the committed files of the scope, in path commands and in questions."""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import PurePosixPath

from ._syntax.outline import supports_definitions, supports_imports
from .display import safe_text
from .languages import language_for
from .privacy import display_path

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


def load(session) -> tuple[str, ...]:
    """The eligible paths at HEAD and the large files that /ler opens. Nothing is sent and no error interrupts the typing."""
    from .git_cache import head_state
    from .name_definitions import readable
    from .policy import policy_for
    from .snapshot import inventory
    if session.tab_paths:
        return session.tab_paths
    try:
        location = session.lookup_repository(announce=False)
        scope, state = session.lookup_scope(location), head_state(location)
        index = inventory(location, scope, permits=policy_for(session.data_dir, location).includes,
                          include_config=session.include_config)
    except Exception:  # noqa: BLE001 - outside a repository, without a commit or with an unreadable policy: no paths
        return ()
    session.indexed_directory, session.tab_paths, session.tab_state = index.scope, tuple(sorted(readable(index))), state
    return session.tab_paths


def kept(session) -> tuple[str, ...]:
    """The paths that the last Tab read, or none when a commit changed them since. No program starts for this."""
    from .git_cache import head_state
    if session.tab_paths and session.tab_state is not None and (
            state := head_state(session.lookup_repository(announce=False))) not in (None, session.tab_state):
        session.tab_paths, session.tab_state = (), state
    return session.tab_paths
