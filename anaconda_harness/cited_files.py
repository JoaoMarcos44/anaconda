"""Why a file that a question cites is not in the sources: it has no commit yet, more than one has its name, or its name has a typo."""
from __future__ import annotations

from pathlib import PurePosixPath

from . import snapshot
from .privacy import display_path


class NotCommitted(ValueError):
    """The file exists, and only a commit is missing."""


def only_in_folder(revision, written: str) -> str | None:
    """The path of a file that is in the folder of the project and not in its last commit, or None."""
    path = written.replace("\\", "/").removeprefix("./")
    pure = PurePosixPath(path)
    if pure.is_absolute() or ":" in path or ".." in pure.parts or not pure.name or snapshot.secret_name(path):
        return None
    inside = [path] if revision.scope == "." else [path, f"{revision.scope}/{path}"]
    for place in inside:
        try:
            folder = revision.root.joinpath(*PurePosixPath(place).parts)
            if (folder.is_file() and folder.resolve().is_relative_to(revision.root.resolve()) and revision.policy.includes(place)
                    and snapshot.head_kind(revision.root, place) is None):
                return place
        except (OSError, ValueError):
            continue
    return None


def _outside(revision, path: str) -> bool:
    """Whether the commit has this file, with a type and a policy that let it go, in another folder than the chosen scope."""
    if revision.scope == "." or snapshot.exclusion(path, b"100644", revision.policy.includes):
        return False
    try:
        return snapshot.head_kind(revision.root, path) == "blob"
    except ValueError:
        return False


def without_commit(path: str) -> NotCommitted:
    return NotCommitted(f"O arquivo {display_path(path)} está na pasta, mas não no último commit, de onde saem as fontes. "
                      "Faça o commit dele e pergunte de novo.")


def check(index, revision, cited) -> None:
    """Stop a request that cites a file which has no commit, or a name that is almost the one of a file."""
    for path in cited:
        if snapshot.is_document_path(path) or any(name == path or name.endswith("/" + path) for name in index.resolution_paths):
            continue
        if "Arquivo citado ausente" not in str(error := refusal(index, revision, path, ())):
            raise error


def refusal(index, revision, written: str, matches) -> ValueError:
    """The error for a citation that does not name exactly one file of the scope. It never names a file that the policy leaves out."""
    from . import nearby  # only an error needs the list of the paths
    if len(matches) > 1:
        return ValueError(f"Mais de um arquivo tem o nome {display_path(written)}: {nearby.some_of(sorted(matches))}. Cite o caminho completo.")
    if path := only_in_folder(revision, written):
        return without_commit(path)
    if _outside(revision, written):
        return ValueError(f"O arquivo {display_path(written)} fica fora do escopo atual, {display_path(revision.scope)}. Use /escopo . e pergunte de novo.")
    if similar := nearby.look_alike(index.resolution_paths, written):
        return ValueError(f"O arquivo {display_path(written)} não está no último commit. Você quis dizer {similar}?")
    return ValueError("Arquivo citado ausente ou ambíguo no escopo autorizado. Confira /indexar e /escopo.")
