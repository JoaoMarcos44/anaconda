"""What the person meant with a path that the last commit does not have: a file name without its folder, a typo or a function.

Only the paths that `/indexar` lists are compared, so a file that the policy leaves out is never named. Nothing is sent.
"""
from __future__ import annotations

import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from types import SimpleNamespace

from . import cited_files, name_definitions, snapshot
from .languages import language_for
from .path_completion import load
from .path_spelling import directory_scope, spelled, typed_scope, within_directory
from .policy import policy_for
from .privacy import display_path
from .snapshot import inventory, repository_root

_NAMED = re.compile(r"(?:(?P<path>.*[^:]):(?!:))?(?P<name>[^\W\d][\w$]*(?:(?:\.|::)[^\W\d][\w$]*)*)")
_MOST_NAMES, _SECONDS = 20_000, 0.5
_CLOSE = 0.75
_LISTED = 4
_OUTSIDE = re.compile("(?:[A-Za-z]:)?/")


def _leaf(path: str) -> str:
    return path[path.rfind("/") + 1:]


def _stem(leaf: str) -> str:
    return leaf.rpartition(".")[0] or leaf


def _similar(paths, text: str) -> list[str]:
    """The paths with this file name in any folder, else the ones that an extension or a typo separates from it."""
    typed = text.replace("\\", "/").strip("/").removeprefix("./").casefold()
    leaf = _leaf(typed)
    if len(leaf) < 2:
        return []
    order = lambda path: (path.count("/"), path)
    if same := [path for path in paths if _leaf(path).casefold() == leaf]:
        return sorted([path for path in same if path.casefold().endswith("/" + typed)] or same, key=order)
    stem, deadline, found = _stem(leaf), time.monotonic() + _SECONDS, {}
    matcher = SequenceMatcher(b=stem, autojunk=False)
    for name in list(dict.fromkeys(_leaf(path).casefold() for path in paths))[:_MOST_NAMES]:
        other = _stem(name)
        longest = max(len(other), len(stem))
        if abs(len(other) - len(stem)) > 3 or time.monotonic() > deadline:
            continue
        matcher.set_seq1(other)
        # Three or four letters: one of them can differ. Longer names: a quarter of them.
        cutoff = _CLOSE if longest > 4 else (longest - 1) / longest if longest > 2 and other[:1] == stem[:1] else 1.0
        if matcher.real_quick_ratio() >= cutoff and matcher.quick_ratio() >= cutoff and (ratio := matcher.ratio()) >= cutoff:
            found[name] = ratio, name.endswith(leaf[len(stem):])
    best = {name for name, score in found.items() if score == max(found.values())}
    return sorted((path for path in paths if _leaf(path).casefold() in best), key=order)


def some_of(paths) -> str:
    listed = ", ".join(map(display_path, paths[:_LISTED]))
    return listed + (f" (+{len(paths) - _LISTED})" if len(paths) > _LISTED else "")


def look_alike(paths, text: str) -> str:
    """The names to suggest for a path that is not there, or an empty text."""
    return some_of([path for path in _similar(paths, text) if path != text])


_UNAVAILABLE = "Arquivo indisponível no escopo permitido."
_NO_SCOPE = "A pasta ou arquivo do escopo não existe no último commit (HEAD)."


def absent(error: ValueError) -> bool:
    """Whether a command failed because the commit has no such path, and not for its size, type or encoding."""
    return str(error) in {_UNAVAILABLE, _NO_SCOPE} and getattr(error, "read_refusal", None) is None


def _whole(session) -> tuple[str, ...]:
    """The paths of the whole repository, or of the folder where the session started, whatever the scope is."""
    try:
        location = session.repo.resolve()
        scope = directory_scope(repository_root(location), location)
        if session.scope == scope and session.local_checkout is None:
            return load(session)
        return tuple(name_definitions.readable(_index(session, location, scope)))
    except (OSError, ValueError, RuntimeError):
        return ()


def _index(session, location: Path, scope: str):
    return inventory(location, scope, permits=policy_for(session.data_dir, location).includes, include_config=session.include_config)


def not_found(session, scope: str, *, current_scope: bool = False) -> ValueError:
    """The error of a command that selects `scope`, with the paths that look like it."""
    paths = load(session) if current_scope else _whole(session)
    if not (similar := look_alike(paths, scope)):
        return ValueError(f"Path {display_path(scope)} was not found in the latest commit. Use /index to list files.")
    return ValueError(f"Path {display_path(scope)} was not found in the latest commit. Did you mean {similar}?")


def definition(session, text: str, *, select_scope: bool = False) -> tuple[str, int] | None:
    """(path, line) of the declaration that `NAME`, `Type.NAME` or `PATH:NAME` names, or None when the text is not one."""
    if (match := _NAMED.fullmatch(text)) is None:
        return None
    location = session.lookup_repository(announce=False)
    name, scope = match["name"], session.lookup_scope(location)
    if match["path"]:
        target = typed_scope(location, match["path"])
        if not select_scope and not within_directory(target, scope):
            raise ValueError(_UNAVAILABLE)
        scope = target
    try:
        index = _index(session, location, scope)
    except ValueError as error:
        raise (not_found(session, scope, current_scope=not select_scope) if absent(error) else error) from None
    *owner, leaf = re.split(r"\.|::", name)
    found = name_definitions.find(index, f"{owner[-1]}::{leaf}" if owner else leaf)
    places = dict(found.locations)
    for method in sorted(found.methods)[:_LISTED + 1]:
        places.update(name_definitions.find(index, method).locations)
    types = {path for (path, _), kinds in places.items() if not {"function", "method", "macro"}.issuperset(kinds)}
    # The constructors have the name of the type and are inside it.
    places = {place: kinds for place, kinds in places.items() if place[0] not in types or set(kinds) != {"method"}}
    if not places:
        if match["path"]:
            raise ValueError(f"Nenhuma função com o nome “{name}” em {display_path(scope)}. Procure com /buscar {name}.")
        return None
    if len(places) > 1:
        listed = some_of([f"{path}:{line}" for path, line in sorted(places)])
        raise ValueError(f"“{name}” tem {len(places)} definições: {listed}. Escolha uma com CAMINHO:LINHA.")
    return next(iter(places))


def to_read(session, location: Path, text: str, line: int | None, last: int | None) -> str:
    """What `/ler` opens instead of a file that does not exist, or a ValueError that names the candidates."""
    typed = text.replace("\\", "/").removeprefix("./")
    if _OUTSIDE.match(typed):  # the absolute paths of this repository are already relative here
        raise ValueError("scope must be a relative POSIX path")
    if location == session.lookup_repository(announce=False) and (paths := load(session)) and typed not in paths:
        folder = "" if typed.strip("/") == "." else typed.strip("/") + "/"
        if inside := [path for path in paths if path.startswith(folder)]:
            raise ValueError(f"{display_path(folder or '.')} é uma pasta. Arquivos dela: {some_of(inside)}. Abra um com /ler CAMINHO.")
        similar = _similar(paths, text)
        if len(similar) == 1:
            candidate = similar[0]
            if candidate.casefold() == typed.casefold():
                # A filtered inventory cannot prove that another case is unambiguous in Git.
                if spelled(repository_root(location), snapshot._scope(typed)) != candidate:
                    raise ValueError(_UNAVAILABLE)
            elif candidate.casefold().endswith("/" + typed.casefold()):
                # A committed path outside the scope is not shorthand for a different file inside it.
                root, path = repository_root(location), snapshot._scope(typed)
                if snapshot.head_kind(root, path) is not None or spelled(root, path) != path:
                    raise ValueError(_UNAVAILABLE)
            else:
                candidate = None
            if candidate is not None:
                return candidate + (f":{line}" if line else "") + (f"-{last}" if last else "")
        if line is None and (place := definition(session, text)) is not None:
            return f"{place[0]}:{place[1]}"
        if similar:  # an extension that is missing or wrong also comes here
            raise ValueError(f"Arquivo indisponível no escopo permitido. Você quis dizer {some_of(similar)}?")
        if line is None and text.isidentifier():
            raise ValueError(f"Nenhum arquivo permitido e nenhuma função com o nome “{text}” no escopo. Procure com /buscar {text}.")
        policy = policy_for(session.data_dir, location)
        here = SimpleNamespace(root=repository_root(location), scope=session.lookup_scope(location), policy=policy)
        if (path := cited_files.only_in_folder(here, typed)) and not snapshot.exclusion(path, b"100644", policy.includes):
            raise ValueError(f"O arquivo {display_path(path)} está na pasta, mas não no último commit, de onde sai a leitura. Faça o commit dele e tente de novo.")
    raise ValueError(_UNAVAILABLE)


def with_line(session, text: str) -> str:
    """`PATH:LINE` for `/fatiar` when the text names a function. Any other text returns as it is."""
    if text.rpartition(":")[2].isdecimal() or language_for(text) or (place := definition(session, text, select_scope=True)) is None:
        return text
    path, line = place
    if path.casefold().endswith((".py", ".pyw", ".pyi")):
        raise ValueError(f"Em Python, /fatiar parte de uma linha de dentro da função, que começa em {display_path(path)}:{line}. "
                         f"Para ver a função inteira, use /ler {display_path(path)}:{line}.")
    return f"{path}:{line}"
