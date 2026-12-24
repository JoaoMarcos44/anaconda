"""Offer the code of the repository when a question needs it and the chat has no Git sources.

The console opens with the sources off. "Explique total()" then reached the model without the function, and the answer
could only guess. The usual confirmation still decides: it lists what goes, and Enter sends nothing.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import repository_discovery, scope_lookup, snapshot
from .conversation import GitScope
from .development_intent import named_repository
from .question_changes import asked_changes
from .question_focus import named_words
from .question_target import _SOURCE_SUFFIXES, _question_target
from .question_usage import _folded, asked_usage
from .theme import Line

_THE_PROJECT = re.compile(
    r"\b(?:est[ea]s?|ess[ea]s?|n?est[ea]|n?ess[ea]|dest[ea]|dess[ea]|meus?|minhas?|nossos?|nossas?|this|my|our|mis?|nuestr[oa]s?|mon|ma|mes|"
    r"mein(?:en?)?)\s+(?:projeto|repositorio|repo|codigo|base\s+de\s+codigo|programa|project|repository|code\s*base|code|program|"
    r"proyecto|projet|depot|projekt)\b"
)


def _declared(index, names) -> bool:
    found = scope_lookup.files_naming(index, list(index.entries), names) if names else None
    return any(declares for _, declares in found or ())


def about_the_code(source: GitScope, question: str) -> bool:
    """Whether the question asks about changes, a file or a name that this repository has."""
    changes, usage = asked_changes(question), asked_usage(question)
    try:
        paths, functions = _question_target(question)
        names = tuple(functions) or named_words(question, _SOURCE_SUFFIXES) or ((usage[0],) if usage else ())
        if not (changes or paths or names or _THE_PROJECT.search(_folded(question))):
            return False
        revision = source.revision()
        if not revision.policy.allow_send or not revision.policy.includes(revision.scope):
            return False
        if changes or not (paths or names):
            return True
        index = snapshot.inventory(revision.location, revision.scope, permits=revision.policy.includes)
        cited = [str(path).replace("\\", "/").removeprefix("./") for path in paths]
        return (any(path == name or path.endswith("/" + name) for name in cited for path in index.resolution_paths)
                or _declared(index, names))
    except (ValueError, OSError):
        return False  # Outside a repository, or a question that the usual route refuses with its own message.


def _elsewhere(session, question: str) -> tuple[Path, ...]:
    """Local checkouts of the repository that the question names, when it is not the current one."""
    name = named_repository(question)
    if name is None:
        return ()
    root, _ = snapshot.repository_context(session.local_checkout or session.repo)
    if root is not None and repository_discovery.matches_repository(root, name):
        return ()
    return tuple(path for path in repository_discovery.discover_repositories(session.repo, name) if path != root)


def check_repository(session, question: str) -> None:
    """Refuse to answer about another repository with the code of this one. /ask still sends the question."""
    if session.one_shot or not (found := _elsewhere(session, question)):
        return
    if len(found) == 1 and not session.use_sources and session.scope == "." and not session.investigation_id:
        return  # The offer below shows this checkout before anything is sent.
    from .terminal_views import _path_label
    places = ", ".join(_path_label(path) for path in found[:3])
    raise ValueError(f"The question names another repository: {places}. Use /repo PATH to switch, or /ask TEXT to ask it here.")


def offered(session, question: str) -> GitScope | None:
    """The sources to confirm with this question, or None to send it alone."""
    from . import console_ui  # lazy: --help must not load the terminal library
    if session.use_sources or session.sources_declined or session.one_shot or not console_ui.interactive_terminal():
        return None
    # A checkout found by a local search is the one the person is looking at. The confirmation shows its path.
    location = session.local_checkout or session.repo
    if found := _elsewhere(session, question):
        if len(found) > 1:
            return None
        location = found[0]
    source = GitScope(location, session.lookup_scope(location), session.data_dir, session.slice_line, session.include_config)
    return source if about_the_code(source, question) else None


def reason(session, source: GitScope):
    """Why the confirmation opens, naming the repository when it is not the one on screen."""
    from .terminal_views import _path_label
    if source.location in {session.repo, session.local_checkout}:
        return Line("This question is about the code in this repository. It only goes after you check the sources.", "muted")
    return Line(f"This question is about the code in the repository {_path_label(source.location.name)}. "
                "It only goes after you check the sources.", "muted")


def accepted(session, chat, source: GitScope) -> None:
    """Keep the confirmed sources for the next questions."""
    if source.location != session.repo:
        session.repo, session.scope, session.audit_id, session.investigation_id = source.location, source.scope, None, None
        session.clear_navigation()
    session.chat, session.use_sources = chat, True
