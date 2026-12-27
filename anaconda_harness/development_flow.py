"""Local exploration and consent for ordinary software engineering requests."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from . import asked_actions, changes_context, cited_files, console_ui, engineering_context, error_request, finding_patches, finding_request, implementation, patch_follow_up, patch_kind, patch_ui, repository_discovery, snapshot
from .commands import numbered_choice
from .development_intent import Intent
from .conversation import GitScope
from .development_targets import Selection, find_targets, named_paths, names_a_path, read_targets
from .display import Cancelled
from .patching import Limits
from .policy import permitted_inventory, policy_for
from .question_changes import asked_changes
from .review import validate_settings
from .terminal_views import _count, _path_label, _working
from .theme import Field, Item, Line, Note, Title, emit

_MAX_WHERE = 2_000

if TYPE_CHECKING:
    from .terminal import Session


def _show_choices(items, heading: str, hint: str):
    shown = items[:50]
    emit(Title(heading, note=str(len(items)), level=2),
         *(Line(f"  {number}. {_path_label(item)}") for number, item in enumerate(shown, 1)))
    if len(shown) < len(items):
        emit(Note(f"Showing the first {len(shown)} matches. Use {hint} for another path.", "info"))
    return shown


def _choose(items, kind: str, *, interactive: bool, file_hint: str = "/implement --target=PATH TEXT"):
    heading = "Matching repositories" if kind == "repository" else "Matching files"
    hint = "/repo PATH" if kind == "repository" else file_hint
    shown = _show_choices(items, heading, hint)
    if not interactive:
        raise ValueError(f"Please narrow the selection with {hint}. Nothing was sent.")
    answer = console_ui.ask(f"Choose a {kind} number (Enter cancels): ").strip()
    if not answer:
        raise Cancelled("Cancelled. Nothing was sent.")
    selected = numbered_choice(shown, answer)
    if selected is None:
        raise ValueError("Choose a number from the list. Nothing was sent.")
    return selected


def check_checkout(selected: Path) -> None:
    if not repository_discovery.is_repository(selected):
        raise ValueError("The checkout is no longer available. List local repositories again.")
    root, state = snapshot.repository_context(selected)
    if root != selected or state != "repo":
        raise ValueError("The selected checkout needs a readable Git commit. Use /repo PATH.")


def select_checkout(session: Session, number: str) -> None:
    """Use the displayed list without repeating discovery or enabling chat sources."""
    selected = numbered_choice(session.repository_choices, number)
    if selected is None:
        raise ValueError("Choose a repository number from the list or press Enter to cancel.")
    session.repository_choices = ()
    check_checkout(selected)
    if selected != session.repo:
        session.select_repository(selected)
        session.use_sources = False
    emit(Field("Selected repository", _path_label(selected), data=True), Line("Nothing was sent.", "muted"))


def _repository(session: Session, intent: Intent) -> tuple[Path, Path, bool] | None:
    current, state = snapshot.repository_context(session.repo)
    name = intent.repository
    if current is not None and intent.action != "repositories":
        if not name or repository_discovery.matches_repository(current, name):
            if state != "repo":
                raise ValueError("This repository needs a readable commit before inspecting files.")
            return current, session.repo, False
        if session.use_sources or session.scope != "." or session.investigation_id or current != session.repo:
            if found := repository_discovery.discover_repositories(session.repo, name):
                raise ValueError(f"The request names a different repository. Use /repo {_path_label(found[0])} to switch.")
            raise ValueError("The request names a different repository. Use /repo PATH to switch explicitly.")
    if (current is None and session.local_checkout and intent.action != "repositories"
            and (not name or repository_discovery.matches_repository(session.local_checkout, name))):
        check_checkout(session.local_checkout)
        return session.local_checkout, session.local_checkout, False

    emit(Line("Searching nearby development folders for Git repositories…", "muted"))
    with _working("Looking for local repositories"):
        found = repository_discovery.discover_repositories(session.repo, name)
    if not found:
        raise ValueError("No matching local Git repository found. Use /repo PATH to select one.")
    if intent.action == "repositories":
        shown = _show_choices(found, "Local Git repositories", "/repo PATH")
        if not session.one_shot:
            session.repository_choices = shown
            session.repository_query = session.failed_line  # A number has no meaning when the list closes.
            emit(Line("Type a repository number and press Enter. Press Enter alone to cancel.", "brand"))
        emit(Line("Use /repo PATH to select a checkout. Nothing was sent.", "muted"))
        return None

    if len(found) == 1 and name and current is None:
        selected = found[0]
    else:
        selected = _choose(found, "repository", interactive=not session.one_shot and intent.action != "preview")
    check_checkout(selected)
    remember = current is None and not session.one_shot and intent.action in {"explore", "read", "preview"}
    return selected, selected, remember


def _remember_checkout(session: Session, location: Path) -> None:
    if session.local_checkout != location:
        session.clear_index()
        session.local_checkout = location
        session.local_scope = None
        if session.page and session.page.get("location") != location:
            session.page = None
        emit(Line("Using this checkout for local follow-ups. Use /repo PATH to select it for other commands.",
                  "muted"))


def select_local_scope(session: Session, value: str) -> None:
    """Keep a temporary search scope separate from chat and the original --scope."""
    location = session.lookup_repository()
    scope = snapshot._scope(value.replace("\\", "/"))
    if (session.scope != "." and scope != session.scope and not scope.startswith(session.scope + "/")
            or not policy_for(session.data_dir, location).includes(scope)):
        raise ValueError("The requested path is outside the allowed scope.")
    if snapshot.head_kind(location, scope) is None:
        raise ValueError("Path not found in the latest commit. Use /index to list files.")
    session.clear_navigation()
    session.local_checkout, session.local_scope = location, scope
    emit(Field("Local scope", _path_label(scope), data=True), Line("Chat sources are unchanged.", "muted"))


def _changed_files(session: Session, location: Path, scope: str, text: str, index) -> tuple[Selection, str] | None:
    """(the files of "corrija o último commit" as targets, the request with the lines that changed), or None."""
    if (asked := asked_changes(text)) is None or names_a_path(text):
        return None
    commit, changed = changes_context.changed_lines(GitScope(location, scope, session.data_dir), asked)
    changed = {path: lines for path, lines in changed.items() if path in index.entries or path in snapshot.large_files(index)}
    if not changed:
        return None
    emit(Field("Changed files", _count(len(changed), "file", "files")))
    code = [path for path in changed if not engineering_context.is_test_path(path)] or list(changed)
    tests = engineering_context.suggested_tests(code, list(index.entries))
    where = "\n".join(f"{path}: {_spans(lines) or 'only removed lines'}" for path, lines in changed.items() if path in code)
    chosen = Selection(targets=tuple(code), tests=tests) if len(code) <= Limits().max_files else Selection(choices=tuple(code))
    return chosen, f"{text}\n\nNew lines in commit {commit}, by file:\n{where[:_MAX_WHERE]}"


def _revision(session: Session, location: Path, scope: str):
    return GitScope(location, scope, session.data_dir).revision()


def _spans(lines) -> str:
    parts: list[list[int]] = []
    for line in lines:
        if parts and line == parts[-1][1] + 1:
            parts[-1][1] = line
        else:
            parts.append([line, line])
    return ", ".join(str(first) if first == last else f"{first}-{last}" for first, last in parts)


def _offer(session: Session, location: Path, scope: str, index, text: str, targets, tests, kind: str | None, *, preview: bool, new_files=(), findings=()) -> None:
    """Prepare the patch request for these files, show it and ask."""
    policy = policy_for(session.data_dir, index.repo)
    validate_settings(session.provider, session.model, session.blue, None)
    emit(Field("New file", ", ".join(map(_path_label, new_files)), data=True) if new_files else Field("Reading", ", ".join(map(_path_label, targets)), data=True),
         Line("Checking related files and privacy before preparing the patch request…", "muted"))
    with _working("Reading selected files and checking privacy"):
        prepared = implementation.prepare(location, scope, session.data_dir, text, tests,
                                          include_config=session.include_config, target_paths=targets, new_files=new_files,
                                          preview=preview or session.one_shot or not policy.allow_send, kind=kind)
    if (prepared.root, prepared.commit, prepared.policy) != (index.repo, index.commit, policy):
        raise ValueError("The checkout or policy changed during discovery. Please retry. Nothing was sent.")
    patch_ui.offer_patch(session, replace(prepared, findings=tuple(findings)) if findings else prepared)


def _about_documents(text: str) -> bool:
    paths = named_paths(text)
    return bool(paths) and all(map(snapshot.is_document_path, paths))


def _has_python(session: Session, location: Path) -> bool:
    """Whether pytest can test a patch here: the new test of a patch is a Python file that has something to import."""
    root = snapshot.repository_root(location)
    index = snapshot.inventory(root, ".", permits=policy_for(session.data_dir, root).includes)
    return any(path.casefold().endswith(".py") for path in (*index.entries, *index.oversized))


def continue_request(session: Session, text: str) -> bool:
    """Prepare a patch for "corrija isso", about what the conversation was about, or for a finding. False when the chat has to answer it."""
    follows = patch_follow_up.asks(text) and session.use_sources and session.chat.context is not None
    if not follows and not finding_request.mentions(text):
        return False
    location = session.repo
    try:
        if not _has_python(session, location):
            return False  # no patch there, and the chat answers with the code
        index = permitted_inventory(session.data_dir, location, session.scope, include_config=session.include_config)
    except ValueError:
        return False  # the chat reports what is wrong with the repository
    finding = finding_request.order(session, index, text)
    if (found := finding or (patch_follow_up.continued(session, index, text) if follows else None)) is None:
        return False
    if patch_kind.out_of_reach(index, found.targets or found.choices):
        return False  # the chat answers with the code, as in a project without Python
    emit(Title("Patch request from the review" if finding else "Patch request from this conversation"), Field("Findings" if finding else "Subject", found.about, data=True))
    if found.findings:
        emit(*finding_patches.earlier(session.data_dir, found.findings, index.commit))
    if found.answer_bytes:
        emit(Note(f"The last answer goes with the request: {found.answer_bytes:,} bytes.", "info"))
    emit(Line("To get only an answer in the chat, use /ask TEXT.", "muted"))
    targets = found.targets or (_choose(found.choices, "file", interactive=not session.one_shot),)
    _offer(session, location, session.scope, index, found.text, targets,
           engineering_context.suggested_tests(targets, list(index.entries)), found.kind, preview=False, findings=found.findings)
    return True


def _from_here(target: Path) -> str:
    """A path of the project as `/copiar` takes it, which starts at the folder of the terminal."""
    try:
        shown = target.relative_to(Path.cwd()).as_posix()
    except (ValueError, OSError):
        shown = str(target)
    return f'"{shown}"' if " " in shown else shown


def _creates(session: Session, location: Path, scope: str, index, text: str, *, preview: bool) -> bool:
    """Prepare `crie um arquivo loja/datas.py com ...`. The tests of a patch only run Python, so any other file comes as an answer."""
    path = asked_actions.new_file(text)
    if not path and asked_actions.nameless_file(text):
        raise ValueError("Say where the new file goes, with a path such as src/dates.py. Nothing was sent.")
    if not path or any(known == path or known.endswith(f"/{path}") for known in index.resolution_paths) or (index.repo / path).exists():
        return False
    if path.casefold().endswith(".py"):
        _offer(session, location, scope, index, text, (), (), None, preview=preview, new_files=(path if scope == "." or path.startswith(f"{scope}/") else f"{scope}/{path}",))
        return True
    if session.one_shot or preview:
        raise ValueError("A patch only creates Python files, which pytest can test. Use /ask TEXT to get the code of any other file. Nothing was sent.")
    saved = _from_here(index.repo / path)
    emit(Note(f"A patch only creates Python files, which pytest can test. The request goes as a question. Then /copy 1 {_path_label(saved)} saves the code of the answer.", "info"))
    session.ask(text)
    return True


def handle_request(session: Session, text: str, intent: Intent) -> None:
    """Never send a failed or cancelled development request through ordinary chat."""
    asked = text  # without the lines that the last commit adds to it
    emit(Title("Exploring locally"))
    if intent.rsi:
        emit(Note("RSI measures context selection. No RSI cycle has started.", "info"))
        if intent.action == "rsi":
            selected = _repository(session, intent) if intent.repository else None
            selected_scope = session.lookup_scope(selected[1]) if selected else session.scope
            if selected:
                emit(Field("Repository", _path_label(selected[0]), data=True),
                     Field("Scope", _path_label(selected_scope), data=True))
            repo = "." if selected else "PATH"
            scope = "." if selected_scope == "." else "SCOPE"
            emit(Line("Run the local estimate from the repository root in your shell."),
                 Line(f"  anaconda rsi cycle --preview --repo {repo} --scope {scope}"),
                 Line("Check the development dataset before a real cycle."),
                 Line(f"  anaconda rsi check-cases --dev-set ../dev --repo {repo}"),
                 Line(f"  anaconda rsi seal --dev-set ../dev --repo {repo}"),
                 Line(f"  anaconda rsi verify --dev-set ../dev --repo {repo}"),
                 Line(f"  anaconda rsi baseline --dev-set ../dev --repo {repo} --check-cases"),
                 Line("  anaconda rsi status --run latest"),
                 Line("A real cycle requires a sealed --dev-set, --authorized and patch review."))
            return
        emit(Line("Preparing the requested software change as a patch for review.", "muted"))
    resolved = _repository(session, intent)
    if resolved is None:
        return
    root, location, remember = resolved
    scope = session.lookup_scope(location)
    policy = policy_for(session.data_dir, root)
    if not policy.includes(scope):
        raise ValueError("Repository policy excludes the selected scope. Nothing was sent.")
    emit(Field("Repository", _path_label(root), data=True),
         Field("Scope", "root" if scope == "." else _path_label(scope), data=scope != "."),
         Line("Indexing committed files at HEAD…", "muted"))
    with _working("Indexing Git files"):
        index = snapshot.inventory(location, scope, permits=policy.includes,
                                   include_config=session.include_config)
    if index.repo != root:
        raise ValueError("The repository changed during discovery. Please retry.")
    count = len(index.resolution_paths if intent.action in {"read", "explore"} else index.entries)
    emit(Field("Git inventory", f"{count} eligible file{'s' if count != 1 else ''} at {index.commit[:12]}"))
    if intent.action == "read":
        paths, line = read_targets(index, text)
        path = paths[0] if len(paths) == 1 else _choose(
            paths, "file", interactive=not session.one_shot, file_hint="/read PATH")
        reference = f"{path}:{line}" if line else path
        emit(Field("Reading", _path_label(reference), data=True))
        session.read_page(reference, location=location, expected_commit=index.commit)
        if remember:
            _remember_checkout(session, location)
        emit(Line("Nothing was sent.", "muted"))
        return
    if intent.action == "implement" and not session.one_shot and not _has_python(session, location) and not _about_documents(text):
        emit(Note("A patch is tested with pytest, and this project has no Python files. The request goes as a question, and the answer brings the code for you to apply.", "info"))
        session.ask(text)
        return
    if intent.action in {"implement", "preview"} and _creates(session, location, scope, index, text, preview=intent.action == "preview"):
        return
    explore = intent.action == "explore"
    if not explore and error_request.about_the_computer(text, index):
        emit(Note("This error is about a program or package that is missing, and a patch does not change that. The request goes as a question.", "info"))
        session.ask(text)
        return
    emit(Line("Looking for matching files, definitions and tests…", "muted"))
    wanted = None
    with _working("Finding relevant files") as activity:
        def progress(batch: int, searched: int, total: int) -> None:
            activity.set_label(f"Searching batch {batch} · {searched} of {total} files checked")

        session.lookup_cache.bind(index, location, scope, session.data_dir, policy, session.include_config)
        if not explore and (changes := _changed_files(session, location, scope, text, index)):
            match, text = changes
        elif not explore and (wanted := error_request.files(index, _revision(session, location, scope), text)):
            match, text = wanted.found, wanted.text
        else:
            if not explore:
                cited_files.check(index, _revision(session, location, scope), named_paths(text))
            match = find_targets(index, text, repository=intent.repository, cache=session.lookup_cache,
                                 explore=explore, progress=progress)
    if wanted and wanted.places:
        emit(Field("Error in", ", ".join(map(_path_label, wanted.places)), data=True))
    if match.searched:
        searched, total = match.searched
        emit(Field("Searched", f"contents of {searched} of {total} candidate file{'s' if total != 1 else ''}"))
    if match.withheld:
        emit(Note(f"Privacy checks withheld {_count(match.withheld, 'file', 'files')}. Nothing was sent.", "warn"))
    if match.partial:
        emit(Note("Partial results. Use /scope PATH to narrow the search.", "warn"))
    if match.layout:
        if remember:
            _remember_checkout(session, location)
        emit(Title("Project layout", level=2),
             *(Field(_path_label(folder), f"{n} file{'s' if n != 1 else ''}") for folder, n in match.layout),
             Line("Use /index for a file list. Nothing was sent.", "muted"))
        return
    if match.locations and not explore:
        emit(*(Item(f"{_path_label(path)}:{line}") for path, line in match.locations))
    targets, tests = match.targets, match.tests
    if match.choices:
        choice = _choose(match.choices, "file", interactive=not session.one_shot and intent.action == "implement")
        targets = (*targets, choice)
        tests = engineering_context.suggested_tests(targets, list(index.entries))
    if not targets:
        if match.searched or match.partial:
            raise ValueError("No match in the files searched. Try /search TERM or specify a tracked path.")
        raise ValueError("No matching files in this scope. Try /search TERM or specify a tracked path.")
    for path in targets:
        if snapshot.is_document_path(path):
            if (scope != "." and path != scope and not path.startswith(scope + "/")
                    or not policy.includes(path)):
                raise ValueError("The documentation file is outside the selected scope or repository policy.")
            if explore:
                document = snapshot.inventory_document(location, path, permits=policy.includes)
                if document.commit != index.commit or path not in document.entries:
                    raise ValueError("The requested documentation file is unavailable at this commit.")

    if explore:
        lines = dict(match.locations)
        emit(Title("Matching files", level=2),
             *(Item(_path_label(path) + (f":{lines[path]}" if path in lines else "")) for path in targets))
        if tests:
            emit(Field("Related tests", ", ".join(map(_path_label, tests)), data=True))
        if remember:
            _remember_checkout(session, location)
        elif location != session.repo and location != session.local_checkout:
            emit(Line("Use /repo PATH to select this checkout for follow-up commands.", "muted"))
        emit(Line("Use /read PATH to inspect a file. Nothing was sent.", "muted"))
        return

    if intent.action not in {"implement", "preview"}:
        raise ValueError("Unknown local action. Nothing was sent.")
    if intent.action == "implement" and not session.one_shot and patch_kind.out_of_reach(index, targets):
        emit(Note("A patch is tested with pytest, and no Python test uses the files of this request. The request goes as a question, and the answer brings the code for you to apply.", "info"))
        session.ask(asked)
        return
    _offer(session, location, scope, index, text, targets, tests, wanted.kind if wanted else patch_kind.of(asked, tuple(targets)), preview=intent.action == "preview")
    if remember:
        _remember_checkout(session, location)
