"""Offer the code of the repository when a question needs it and the chat has no Git sources.

The console opens with the sources off. "Explique total()" then reached the model without the function, and the answer
could only guess. The usual confirmation still decides: it lists what goes, and Enter sends nothing.
"""
from __future__ import annotations

from pathlib import Path

from . import lazy_re as re
from . import (
    dependency_context, document_context, error_places, folder_context, howto_context, name_definitions, name_history, project_context, repository_discovery, scope_lookup,
    snapshot, type_context, value_lines, word_ranking,
)
from .cited_files import NotCommitted, only_in_folder, without_commit
from .conversation import GitScope
from .development_intent import named_repository
from .engineering_context import is_test_path
from .name_definitions import readable
from .path_spelling import in_scope
from .question_changes import asked_changes
from .question_focus import named_words
from .question_target import _SOURCE_SUFFIXES, _question_target, posix_paths
from .question_usage import _folded, asked_usage
from .theme import Line

_MOST_BYTES = 32 * 1024 * 1024  # a larger scope takes seconds to read, and each message would wait for it

_THE_PROJECT = re.compile(
    r"\b(?:est[ea]s?|ess[ea]s?|n?est[ea]|n?ess[ea]|dest[ea]|dess[ea]|meus?|minhas?|nossos?|nossas?|this|my|our|mis?|nuestr[oa]s?|mon|ma|mes|"
    r"mein(?:en?)?)\s+(?:projeto|repositorio|repo|codigo|base\s+de\s+codigo|programa|project|repository|code\s*base|code|program|"
    r"proyecto|projet|depot|projekt)\b"
)


# The project of the person, without saying "this": `explique o projeto`, `tem algum bug?`, `where is the entry point?`.
_PROJECT_PART = re.compile(
    r"\b(?:o|os|a|as|do|dos|da|das|no|na|nos|nas|ao|the|el|la|los|las|del)\s+(?:\w+\s+)?(?:projeto|codigo|repositorio|arquitetura|estrutura|sistema|aplicacao|base\s+de\s+codigo|"
    r"project|code\s*base|code|repository|repo|architecture|entry\s*points?|proyecto|codigo|arquitectura|estructura)\b")
_ANY = re.compile(r"\b(?:tem|ha|existe\w*|algum\w*|quais|que|is there|are there|any|which|what|hay|cuales)\b")
# Knowledge in general: `o que é um monad?`, `como ordenar uma lista?`, `how do I reverse a string in Go?`.
_LANGUAGE = r"(?:python|java|javascript|typescript|golang|go|rust|ruby|php|c|c\+\+|c#|kotlin|swift|sql|bash|shell|html|css|react|django|rails|spring|docker|git|linux)"
_GENERIC = re.compile(
    r"\b(?:como|cuando)\s+(?:(?:eu|a gente|se|posso|podemos|faco|fazer|puedo)\s+(?:para\s+)?)*(?!senha)\w{2,}(?:ar|er|ir)\b(?!\s+(?:o|a|os|as)\s+(?:projeto|codigo))|"
    r"\bpor ?que\s+\w{2,}(?:ar|er|ir)\b|\b(?:voce|vc|you|your)\b|^\W*(?:explain|explique|explica|describe|descreva)\s+(?!(?:o|a|os|as|the|el|la|como|how|where|onde|por|why|what|que|quais)\s)|"
    r"^\W*(?:is|are|does)\s+(?!the\s)|\bhow\s+(?:to|(?:do|can|could|would|should|might)\s+(?:i|we|you|one|people))\b|\b(?:devo|deveria|should i|vale a pena|melhor|best|pros|benefits?|vantagens?|diferenca|difference|boas praticas)\b|"
    rf"\b(?:em|in|no|na|do|da|of|on|with|com|usando|using|para)\s+{_LANGUAGE}\b|\b(?:what|who)\s+(?:is|are|can|do|does)\s+(?:an?\b|you\b)|\bo que (?:e|sao|significa)\s+(?!(?:o|a|os|as)\s)|\bwhat(?:'s| is| are)\s+(?!the\b)|"
    r"^\W*(?:escreva|write|traduza|translate|sugira|suggest|me\s+(?:de|conte|diga)|give me|tell me|quero|i want|compare|resuma\s+o\s+livro)\b")
# `how does a hash table work?` is general. `how is a route matched?` and `como o recovery trata um panic?` are about this code.
_INDEFINITE = re.compile(r"\b(?:como|funcionam?|explique|explica|usar|fazer|existem?)\s+(?:um|uma|uns|umas|un|una)\s+\w|\b(?:does|do|explain|describe|use)\s+an?\s+\w|"
                         r"\bhow\s+is\s+an?\s+(?!(?:\w+\s+){1,4}?\w+(?:ed|en|wn|nt|lt|nd|de)\b)")
_DONE = re.compile(r"\b\w{2,}(?:[ai]d[oa]s?|ed)\b")
_ASKS = re.compile(r"^\W*(?:e\s+|and\s+|mas\s+|but\s+)?(?:como|onde|quando|por ?que|quem|qual|quais|quant[oa]s?|em que|de onde|o que acontece|what happens|how|where|when|why|who|which|what|donde|cuando|quien|explique|explica|explain|mostre|show|descreva|describe|tem|ha|existe|is|are|does)\b")


def _by_words(index, question) -> bool:
    """Whether a question in plain words is about this code: one file has the words, and it is not a general question."""
    folded = _folded(question)
    if not _ASKS.match(folded) or _GENERIC.search(folded) or _INDEFINITE.search(folded):
        return False
    known = readable(index)
    wanted = value_lines.asked(question)
    if wanted and any(value.whole for value in value_lines.find(index, known, question)):
        return True
    if sum(entry.size for entry in known.values()) > _MOST_BYTES or (ranked := word_ranking.ranked(index, known, question)) is None or not ranked.files:
        return False
    path, words = ranked.files[0][0], ranked.matcher.names.keys()
    if wanted:  # `padrão` and `máximo` are in any code: the subject has to be in this one
        return wanted.subject.keys() <= ranked.words[path]
    held = len(ranked.words[path])
    if len(words) > 1 and held * 3 >= len(words) * 2:
        return True
    # Less than that says little, unless a file or a folder has the name and only the verb is missing: `o frete é calculado`.
    return held > 0 and len(words) - held <= len(_DONE.findall(folded)) and bool(ranked.matcher.count(path.encode("utf-8")))


def _about_the_project(question) -> bool:
    folded = _folded(question)
    if _GENERIC.search(folded):
        return False
    about = project_context.kind(question)
    if about == "review":
        return _PROJECT_PART.search(folded) is not None or _ANY.search(folded) is not None
    return about == "overview" and _PROJECT_PART.search(folded) is not None


def _declared(index, names) -> bool:
    found = scope_lookup.files_naming(index, list(index.entries), names) if names else None
    return any(declares for _, declares in found or ())


def _function(index, word) -> bool:
    """Whether a file that is not a test declares a function or a type written just like this word."""
    found = name_definitions.find(index, word)
    return any(not is_test_path(path) for path, _ in found.locations) or bool(found.methods)


def _sendable(revision):
    if not revision.policy.allow_send or not revision.policy.includes(revision.scope):
        raise ValueError("A política deste repositório bloqueia o contexto solicitado.")
    return snapshot.inventory(revision.location, revision.scope, permits=revision.policy.includes)


def about_the_code(source: GitScope, question: str) -> bool:
    """Whether the question asks about changes, a file or a name that this repository has."""
    try:
        typed, question = question, error_places.marked(question, lambda: _sendable(source.revision()), source.revision)
        if question != typed and (error_places.asked(question) or question == error_places.SETUP_QUESTION):
            return error_places.asked(question) is not None  # a missing program or package is not about the code
    except NotCommitted:
        raise
    except (ValueError, OSError):
        return False
    if "\\" in question:
        question = posix_paths(question, lambda name: in_scope(source.revision(), name))
    changes, usage = asked_changes(question), asked_usage(question)
    try:
        paths, functions = _question_target(question)
        names = tuple(functions) or named_words(question, _SOURCE_SUFFIXES) or ((usage[0],) if usage else ())
        whole = changes or not (paths or names) and (
            _THE_PROJECT.search(_folded(question)) or _about_the_project(question) or howto_context.asked_firmly(question))
        links, folders = dependency_context.asked(question, next(iter(paths), "")), folder_context.asked(question)
        documents = document_context.asked(question)
        history = name_history.asked(question)
        bare = () if whole or paths or names else (*type_context.bare_names(question), *((history.name,) if history and history.name else ()))
        if not (bare or whole or paths or names or links or folders or documents or _ASKS.match(_folded(question))):
            return False
        revision = source.revision()
        if not revision.policy.allow_send or not revision.policy.includes(revision.scope):
            return False
        if whole or links and links.kind == "cycles" or documents and document_context.paths(revision, question):
            return True
        index = snapshot.inventory(revision.location, revision.scope, permits=revision.policy.includes)
        cited = [str(path).replace("\\", "/").removeprefix("./") for path in paths]
        if any(path == name or path.endswith("/" + name) for name in cited for path in index.resolution_paths):
            return True
        for name in cited:
            if path := only_in_folder(revision, name):
                raise without_commit(path)
        return (folders and bool(folder_context.folders(readable(index), question)[0]) or _declared(index, names) or not (paths or functions) and _by_words(index, question)
                or any(_function(index, word) for word in bare))
    except NotCommitted:
        raise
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
