"""Handle patch requests, two-step confirmation, dismissal and listing in the console."""
from __future__ import annotations

from collections import Counter, deque
from contextlib import suppress
from dataclasses import dataclass, replace
import os
import re
import shlex
import sys

from . import console_ui, finding_patches, implementation, motion, patch_kind, providers, theme
from .display import Cancelled, readable, safe_text as _safe
from .i18n import tr
from .ledger import patch_record, patches
from .ledger_patches import matching_patch_ids
from .model_ui import effort_blocks
from .patch_prompt import build_request
from .privacy import display_path
from .review import DESTINATIONS, validate_settings
from .snapshot import repository_root
from .terminal_views import _count, _when, patch_actions
from .theme import Field, Item, Line, Note, Spans, Title, emit


def _rich() -> bool:
    return theme.mode().rich


def _interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


# A shell accepts `--target PATH` as well as `--target=PATH`, and so does the console.
_TEST_OPTION = re.compile(r"\s*--(?:testes|tests)(?:=|[ \t]+(?=\S))(\S*)\s?")
_PATCH_OPTION = re.compile(
    r"""\s*--(?:(previa|preview)|(alvo|target|novo|new-file|corrigir|repair)(?:=|[ \t]+)("[^"]*"|'[^']*'|[^\s'"]+))(?=\s|$)\s?"""
)


@dataclass(frozen=True)
class _Request:
    request: str
    tests: tuple[str, ...]
    target_paths: tuple[str, ...]
    new_files: tuple[str, ...]
    preview: bool
    repair_id: str | None = None


def _split_tests(arg: str) -> tuple[tuple[str, ...], str]:
    """Consume only the leading options and their separator. Keep code examples verbatim."""
    tests = []
    position = 0
    while option := _TEST_OPTION.match(arg, position):
        targets = option[1].split(",")
        if not all(targets):
            raise ValueError("Invalid test target. Use --tests=PATH[,PATH].")
        tests.extend(implementation.option_path(path) for path in targets)
        position = option.end()
    request = arg[position:]
    if not request.strip():
        raise ValueError("Use /implement [--tests=PATH[,PATH]] TEXT.")
    return tuple(tests), request


def _request_options(arg: str) -> _Request:
    """Parse the option prefix only, keeping quotes and whitespace in the request."""
    tests, request = _split_tests(arg)
    targets: list[str] = []
    new: list[str] = []
    preview = False
    repair_id = None
    while option := _PATCH_OPTION.match(request):
        if option[1]:
            preview = True
        else:
            path = option[3]
            if path[0] in "\"'":
                path = path[1:-1]
            if not path.strip() or not path.isprintable():
                raise ValueError("Enter a valid path for each file.")
            if option[2] in {"corrigir", "repair"}:
                if repair_id is not None:
                    raise ValueError("Choose only one proposal to repair.")
                repair_id = path
            else:
                (targets if option[2] in {"alvo", "target"} else new).append(implementation.option_path(path))
        more, request = _split_tests(request[option.end():])
        tests += more
    if request.lstrip().startswith("--"):
        raise ValueError("Invalid option. Use /implement [--preview] [--target=PATH] [--new-file=PATH.py] "
                         "[--tests=PATH] TEXT.")
    return _Request(request, tests, tuple(targets), tuple(new), preview, repair_id)


def _context_blocks(preparation) -> list[theme.Block]:
    blocks: list[theme.Block] = []
    optional = tuple(path for path in preparation.suggested_tests if path not in preparation.tests)
    for label, paths in (("New modules", preparation.new_files),
                         ("Supporting signatures (read-only)", preparation.neighbors),
                         ("Suggested tests (optional, use --tests)", optional)):
        if paths:
            blocks.append(Title(label, level=2))
            blocks.extend(Item(_safe(path)) for path in paths)
    for path, (shown, total) in preparation.excerpts.items():
        blocks.append(Note(f"Only a part of {_safe(path)} goes, because of its size: {shown:,} of {total:,} lines.", "info"))
    if preparation.withheld:
        blocks.append(Note(f"Fora do pedido por possível segredo: {_few(preparation.withheld)}", "warn"))
    return blocks


_MOST_MAPPED, _MOST_FOLDERS = 20, 10


def _few(paths, most: int = 5) -> str:
    return _safe(", ".join(paths[:most])) + (f" (+{len(paths) - most})" if len(paths) > most else "")


def _map_items(paths) -> list[theme.Block]:
    """The names that go in the map. A long list would hide the rest of the request, so it becomes a count of each folder."""
    if len(paths) <= _MOST_MAPPED:
        return [Item(_safe(path)) for path in paths]
    folders = Counter(path.rpartition("/")[0] or "." for path in paths).most_common()
    items = [Item(f"{_safe(folder)}/  ({_count(number, 'arquivo', 'arquivos')})") for folder, number in folders[:_MOST_FOLDERS]]
    left = folders[_MOST_FOLDERS:]
    if left:
        items.append(Line(f"… e mais {_count(sum(number for _, number in left), 'arquivo', 'arquivos')} em {_count(len(left), 'pasta', 'pastas')}", "muted"))
    return items


def _rich_summary(session, preparation) -> None:
    blocks = [Title("Patch request"), Field("Destination", DESTINATIONS[session.provider]),
              Field("Model", _safe(session.model), data=True)]
    if not providers.get(session.provider).reports_model:
        blocks.append(Note("Codex does not report the effective model: the patch's model identity will be inconclusive.", "warn"))
    blocks += [Field("Repository", _safe(display_path(str(preparation.root)))),
               Field("Authorized directory", _safe(display_path(str(preparation.location)))),
               Field("Base commit", preparation.commit),
               Field("Prompt", f"{preparation.bytes:,} UTF-8 bytes"),
               Field("Estimated cost", f"≈ {preparation.estimated_tokens:,} input tokens"),
               Field("Tests", _tests_field(preparation) if preparation.kind == patch_kind.DOCUMENTS else f"{_safe(_tests_field(preparation))} · disposable worktree"),
               Title("Target files", note=str(len(preparation.targets)), level=2)]
    blocks += [Item(_safe(path)) for path in preparation.targets]
    blocks += _context_blocks(preparation)
    mapped = [path for path in preparation.mapping if path not in preparation.targets and path not in preparation.neighbors]
    if mapped:
        blocks += [Title("Map to send (names only)", note=str(len(mapped)), level=2), *_map_items(mapped)]
    emit(*blocks)


def _summary(session, preparation) -> None:
    if _rich():
        _rich_summary(session, preparation)
        return
    blocks = [Line(""), Field("Destination", f"{DESTINATIONS[session.provider]} · {_safe(session.model)}")]
    if not providers.get(session.provider).reports_model:
        blocks.append(Note("Codex does not report the effective model: the patch's model identity will be inconclusive.", "warn"))
    blocks += [Field("Repository", _safe(display_path(str(preparation.root)))),
               Field("Authorized directory", _safe(display_path(str(preparation.location)))),
               Field("Base commit", preparation.commit),
               Line(f"Target files ({len(preparation.targets)}):")]
    blocks += [Item(_safe(path)) for path in preparation.targets]
    blocks += _context_blocks(preparation)
    mapped = [path for path in preparation.mapping if path not in preparation.targets and path not in preparation.neighbors]
    if mapped:
        blocks += [Line(f"Map to send (names only, {len(mapped)}):"), *_map_items(mapped)]
    blocks += [Field("Prompt", f"{preparation.bytes:,} UTF-8 bytes · estimated cost ≈ {preparation.estimated_tokens:,} "
                               "input tokens"),
               Field("Tests in disposable worktree", _safe(_tests_field(preparation)))]
    emit(*blocks)


_HUNK = re.compile(r"@@ -(?P<old>\d+)(?:,(?P<old_count>\d+))? \+(?P<new>\d+)(?:,(?P<new_count>\d+))? @@")


def _diff_styles(lines: list[str]) -> list[str]:
    """Style each line by its position. Inside a hunk, ``--- text`` is a removed SQL comment, not a file header."""
    styles = []
    old = new = 0  # lines that the current hunk still has on each side
    for line in lines:
        inside = old or new
        if line.startswith("diff --git "):
            styles.append("")
            old = new = 0
        elif hunk := _HUNK.match(line):
            styles.append("diff.hunk")
            old, new = (int(hunk[name]) if hunk[name] is not None else 1 for name in ("old_count", "new_count"))
        elif not inside and line.startswith(("+++", "---")):
            styles.append("muted")
        elif line.startswith("+"):
            styles.append("diff.add")
            new = max(0, new - 1)
        elif line.startswith("-"):
            styles.append("diff.del")
            old = max(0, old - 1)
        else:
            styles.append("")
            if not line.startswith("\\"):  # "\ No newline at end of file" belongs to neither side.
                old, new = max(0, old - 1), max(0, new - 1)
    return styles


_OUTPUT = 1500  # characters of test output shown
_REASON = 120  # characters of a reason in /patches


def _cutoff(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _record_reason(text: str, *, summary: bool = False) -> str:
    """Translate each stored reason before a path placeholder can absorb the next one."""
    translated = "; ".join(tr(reason) for reason in text.split("; "))
    return _safe(_cutoff(translated, _REASON) if summary else translated)


def _diff_summary(lines: list[str]) -> str:
    """``2 arquivos · +12 −3`` (files from the ``+++`` headers)."""
    styles = _diff_styles(lines)
    files = len(_diff_sections(lines, styles)) or sum(
        1 for line, style in zip(lines, styles) if style == "muted" and line.startswith("+++ "))
    more, less = styles.count("diff.add"), styles.count("diff.del")
    m = theme.mode()
    return (f"{files} {'file' if files == 1 else 'files'} {theme.glyph('dot', m)} "
            f"+{more} {'−' if m.unicode else '-'}{less}")


def _lines(diff: str) -> list[str]:
    """Lines of the diff (LF only), a CRLF's ``\\r`` dropped and tabs as spaces (readable, still escaped later)."""
    terminated = diff.endswith("\n")
    lines = diff.removesuffix("\n").split("\n")
    return [readable(line.removesuffix("\r") if terminated or index < len(lines) - 1 else line)
            for index, line in enumerate(lines)]


def _diff_sections(lines: list[str], styles: list[str]) -> list[tuple[int, int]]:
    """Find file sections without mistaking changed header-like lines for file headers."""
    starts: list[int] = []
    has_markers = False
    for index, (line, style) in enumerate(zip(lines, styles)):
        if line.startswith("diff --git ") and not style:
            starts.append(index)
            has_markers = False
        elif (style == "muted" and line.startswith("--- ") and index + 1 < len(lines)
              and styles[index + 1] == "muted" and lines[index + 1].startswith("+++ ")):
            if not starts or has_markers:
                starts.append(index)
            has_markers = True
    return [(start, starts[index + 1] if index + 1 < len(starts) else len(lines))
            for index, start in enumerate(starts)]


def _diff_path(lines: list[str], styles: list[str]) -> str:
    before = after = ""
    for line, style in zip(lines, styles):
        if style == "muted" and line.startswith("--- "):
            before = line[4:]
        elif style == "muted" and line.startswith("+++ "):
            after = line[4:]
    path = after if after and after != "/dev/null" else before
    if path and path != "/dev/null":
        return path[2:] if path.startswith(("a/", "b/")) else path
    if lines and lines[0].startswith("diff --git "):
        return lines[0].rpartition(" b/")[2] or lines[0][len("diff --git "):]
    return ""


def _diff_numbers(lines: list[str], styles: list[str]) -> list[tuple[int | None, int | None]]:
    """Track the old and new positions independently, including zero-length ranges."""
    positions: list[tuple[int | None, int | None]] = []
    old = new = old_left = new_left = 0
    for line, style in zip(lines, styles):
        old_number = new_number = None
        if style == "diff.hunk" and (hunk := _HUNK.match(line)):
            old, new = int(hunk["old"]), int(hunk["new"])
            old_left, new_left = (int(hunk[name]) if hunk[name] is not None else 1
                                  for name in ("old_count", "new_count"))
        elif style == "diff.del" and old_left:
            old_number, old, old_left = old, old + 1, old_left - 1
        elif style == "diff.add" and new_left:
            new_number, new, new_left = new, new + 1, new_left - 1
        elif not style and line.startswith(" ") and old_left and new_left:
            old_number, new_number = old, new
            old, new, old_left, new_left = old + 1, new + 1, old_left - 1, new_left - 1
        positions.append((old_number, new_number))
    return positions


def _diff_wrapped(out: theme.Fragments, parts: theme.Fragments, mode: theme.Mode, *,
                  prefix: str = "  ", prefix_style: str = "", continuation: str | None = None) -> None:
    """Wrap safe styled text by terminal cells without discarding spaces or code."""
    continuation = continuation if continuation is not None else "  " + theme.glyph("cont", mode)
    out.append((prefix_style, prefix))
    column = theme.cells(prefix)
    for style, value in parts:
        index = 0
        while index < len(value):
            start = index
            while index < len(value) and column + theme.cells(value[index]) <= mode.width:
                column += theme.cells(value[index])
                index += 1
            if index > start:
                out.append((style, value[start:index]))
            if index < len(value):
                out.extend((("", "\n"), ("class:muted", continuation)))
                column = theme.cells(continuation)
    out.append(("", "\n"))


def _diff_fragments(diff: str, mode: theme.Mode | None = None, *, preview: bool = False,
                    proposal: bool = False) -> theme.Fragments:
    """Render a complete or partial diff as safe rich fragments for review or a live preview."""
    mode = mode or theme.mode()
    lines = _lines(diff)
    styles = _diff_styles(lines)
    sections = _diff_sections(lines, styles)
    out: theme.Fragments = []

    def raw(start: int, end: int) -> None:
        for line, style in zip(lines[start:end], styles[start:end]):
            _diff_wrapped(out, [(f"class:{style}" if style else "", _safe(line))], mode)

    raw(0, sections[0][0] if sections else len(lines))
    for start, end in sections:
        file_lines, file_styles = lines[start:end], styles[start:end]
        positions = _diff_numbers(file_lines, file_styles)
        old_width = max((len(str(old)) for old, _ in positions if old is not None), default=1)
        new_width = max((len(str(new)) for _, new in positions if new is not None), default=1)
        path = _diff_path(file_lines, file_styles)
        heading = [("class:title", _safe(path)), ("", "  "),
                   ("class:diff.add", f"+{file_styles.count('diff.add')}"), ("", " "),
                   ("class:diff.del", f"-{file_styles.count('diff.del')}")]
        compact = proposal and bool(path) and file_lines[0] == f"diff --git a/{path} b/{path}"
        visible = range(len(file_lines))
        if preview:
            # Hunk headers and end-of-file markers do not use up a row of code.
            visible = deque((i for i, pair in enumerate(positions) if pair != (None, None)), maxlen=7)
            if not visible:
                if "new file mode 100644" in file_lines:
                    status = ("class:diff.add", tr("New file"))
                elif any(line.startswith("deleted file mode ") for line in file_lines):
                    status = ("class:diff.del", tr("File removal"))
                else:
                    continue
                out.extend([*heading, ("", "\n  "), status, ("", "\n")])
                continue
            out.extend([*heading, ("", "\n")])
        else:
            if proposal and out:
                out.append(("", "\n"))
            _diff_wrapped(out, heading, mode)
        for index in visible:
            line, style = file_lines[index], file_styles[index]
            old, new = positions[index]
            if compact and old is None and new is None:
                # Only the first, validated proposal folds repeated file paths. A hunk may
                # contain identical text (e.g. a removed SQL comment) and always stays visible.
                if index == 0 or (style == "muted" and line in (
                        f"--- a/{path}", f"+++ b/{path}", "--- /dev/null", "+++ /dev/null")):
                    continue
                if line.startswith(("index ", "new file mode ", "deleted file mode ")):
                    style = "muted"
            parts = [(f"class:{style}" if style else "", _safe(line))]
            if old is None and new is None:
                if not preview:
                    _diff_wrapped(out, parts, mode)
                continue
            gutter = f"{str(old) if old is not None else '':>{old_width}} {str(new) if new is not None else '':>{new_width}} "
            indent = "  " if mode.width - theme.cells(gutter) >= 5 else ""
            gutter = indent + gutter
            if preview:
                out.extend([("class:muted", gutter), *parts, ("", "\n")])
            elif mode.width - theme.cells(gutter) < 3:
                numbers = " ".join(f"{label} {number}" for label, number in (("old", old), ("new", new))
                                   if number is not None)
                _diff_wrapped(out, [("class:muted", numbers)], mode, prefix="", continuation=theme.glyph("cont", mode))
                _diff_wrapped(out, parts, mode, prefix="", continuation=theme.glyph("cont", mode))
            else:
                continuation = " " * theme.cells(gutter) + theme.glyph("cont", mode)
                _diff_wrapped(out, parts, mode, prefix=gutter, prefix_style="class:muted", continuation=continuation)
    return out


def _show_diff(diff: str, *, proposal: bool = False) -> None:
    if _rich():
        theme.emit_fragments(_diff_fragments(diff, proposal=proposal))
        return
    lines = _lines(diff)  # only LF splits: safe_text shows any other break as \u000d etc.
    styles = _diff_styles(lines)
    emit(*(Spans((("", "  "), (style, _safe(line))), hang=4, data=True) for line, style in zip(lines, styles)))


def _situation(tests: dict) -> Note:
    situation = "timed out" if tests["estourou_prazo"] else f"exit code {tests['codigo']}"
    approved = not tests["estourou_prazo"] and tests["codigo"] == 0
    return Note(f"{situation} in {tests['tempo']:.1f} s", "ok" if approved else "error")


def _patch_title(patch_id: str, state: str) -> list:
    """Rich: ``▸ Patch <curto>  ESTADO`` (the state in its tone) and the full ID as a field."""
    m = theme.mode()
    return [Line(""), Spans((("accent", theme.glyph("marker", m) + " "),
                             ("title", f"Patch {implementation.short_id(patch_id)}"), ("", "  "),
                             (_STATES.get(state, ""), _safe(_STATE_LABELS.get(state, state)))), hang=2),
            Field("ID", _safe(patch_id))]


def _working(label: str):
    """Show progress while the provider or tests run in a rich terminal."""
    return motion.Waiting(f"{label} · {motion.HINT}")


def _show_output(tests: dict, label: str) -> None:
    """Show the test exit code, elapsed time and escaped output tail."""
    note = _situation(tests)
    output = readable(tests.get("saida") or "")[-_OUTPUT:]
    clipped = len(tests.get("saida") or "") > _OUTPUT
    emit(Note(f"{label}: {note.text}", note.kind))
    if _rich():
        from .terminal import code_fragments
        if clipped:
            emit(Line(f"  (last {_OUTPUT} characters)", "muted"))
        theme.emit_fragments(code_fragments([(line, "muted") for line in output.splitlines()], indent=2))
    else:  # Line keeps the output's line breaks (safe_text with keep_newlines)
        emit(*([Line(f"(last {_OUTPUT} characters)", "muted")] if clipped else []), Line(output, "muted"))


def _show_result(result, kind: str = patch_kind.CHANGE, *, data_dir=None) -> None:
    rich = _rich()
    if rich:
        blocks = _patch_title(result.patch_id, result.state)
    else:
        blocks = [Title(f"Patch {result.patch_id} (short ID {implementation.short_id(result.patch_id)}) · "
                        f"{_STATE_LABELS.get(result.state, result.state)}")]
    if result.response is not None:
        blocks.append(Field("Rationale", _safe(result.response.justificativa)))
        blocks += [Field("Risk", _safe(risk), indent="  ", tone="warn") for risk in result.response.riscos]
    blocks += [Field("Reason", _safe(reason), indent="  ", tone="error") for reason in result.reasons]
    emit(*blocks)
    if result.diff:
        emit(Title("Proposed diff", note=_diff_summary(_lines(result.diff)), level=2) if rich
             else Line("Proposed diff:", "title"))
        _show_diff(result.diff, proposal=result.state == "VALIDADO")
    if result.tests:
        _show_output(result.tests, "Tests")
    if result.state == "VALIDADO":
        short = implementation.short_id(result.patch_id)
        if data_dir is not None and any(pid != result.patch_id for pid in matching_patch_ids(data_dir, short)):
            short = result.patch_id
        documents = kind == patch_kind.DOCUMENTS
        emit(Note("Nothing was applied or executed. Review the diff above.", "warn"))
        if rich:
            emit(*patch_actions(short, documents=documents, show_diff=bool(result.diff)))
        else:
            emit(Line(f"Next: /apply {short} or /discard {short}" if documents else
                      f"Next: /test {short}, /apply {short} or /discard {short}", "muted"))
    elif result.state == "REJEITADO":
        emit(Line("Nothing was applied. Adjust the request and use /implement again." if result.diff or result.response else
                  "Nothing was applied. The answer of the model came incomplete or in another format, so repeat the same request with /implement.", "muted"))


def _create(session, arg: str, authorized: bool) -> None:
    """Only the new template can become a source for the initial implementation."""
    from . import project

    usage = "Use /create [--preview] [--new-file=NAME/module.py] NAME [REQUEST]."
    try:
        options = _request_options(arg)
    except ValueError:
        raise ValueError(usage) from None
    words = options.request.split(maxsplit=1)
    if options.tests or options.target_paths or options.repair_id or words[0].startswith("-"):
        raise ValueError(usage)
    name, request = words[0], words[1] if len(words) == 2 else ""
    if request.startswith("--") or (options.new_files and not request):
        raise ValueError(usage)
    if request and not options.preview and session.one_shot and not authorized:
        raise ValueError("To send the initial request, use --authorized or open the console. Nothing was created.")
    plan = project.plan(session.repo, name)
    modules = implementation.initial_modules(name, plan.files, options.new_files)
    if request:
        validate_settings(session.provider, session.model, session.blue, None)
        instructions = (f"Implement the Python application in {plan.target}. The command python -m {name} prints "
                        f"the text from run(args), which must accept an empty list. Use the standard library. "
                        f"Add a behavior test in tests/test_{name}_cli.py.\nRequest: {request}")
        prompt = build_request(instructions, {plan.target: project.initial_source(name)}, {}, "", True,
                               new_files=modules)
    if options.preview:
        emit(Title("Local Python project preview"), Field("New folder", _safe(display_path(str(plan.root)))),
             *(Item(path) for path in plan.files),
             Line("The project will have its own Git repository with an initial commit."))
        if request:
            emit(Field("Requested model", _safe(session.model), data=True), Field("File to edit", plan.target),
                 *(Field("New module in proposal", _safe(path)) for path in modules),
                 Field("Request size", f"{len(prompt.encode('utf-8')):,} UTF-8 bytes"))
            if session.effort:
                emit(*effort_blocks(session.effort))
        emit(Note("Nothing was created, sent or executed.", "info"))
        return
    result = project.create(session.repo, name)
    session.select_repository(result.root, ".")
    emit(Title("Python project created"), Field("Folder", _safe(display_path(str(result.root)))),
         Field("Initial local commit", result.commit),
         Line(f"In the new folder, run python -m {name} and python -m unittest discover -s tests."))
    if not request:
        emit(Line(f"With the project selected, use /implement --target={result.target} REQUEST.", "muted"))
        return
    initial = _Request(instructions, ("tests/test_app.py",), (result.target,), modules, False)
    _implement(session, initial, authorized, initial_project=(result.commit, prompt))


def _implement(session, options: _Request, authorized: bool, *,
               initial_project: tuple[str | None, str] | None = None) -> None:
    validate_settings(session.provider, session.model, session.blue, None)
    repair_options = {"repair_id": options.repair_id} if options.repair_id else {}
    location = session.lookup_repository(announce=False)
    preparation = implementation.prepare(location, session.lookup_scope(location), session.data_dir,
                                         options.request, options.tests,
                                         include_config=session.include_config, target_paths=options.target_paths,
                                         new_files=options.new_files, preview=options.preview, **repair_options)
    if initial_project is not None:
        if (preparation.commit, preparation.prompt) != initial_project:
            raise ValueError("The project changed during creation. Review with /implement --preview. Nothing was sent.")
        preparation = replace(preparation, new_project=True)
    if options.repair_id and preparation.repair is None:
        raise ValueError("Repair details are missing. Check the proposal with /patches. Nothing was sent.")
    offer_patch(session, preparation, authorized=authorized)


def offer_patch(session, preparation: implementation.Preparation, *,
                authorized: bool = False) -> implementation.Result | None:
    """Show the exact prepared request and share the same consent gate for both entry points."""
    testable = preparation.has_python or preparation.new_files or preparation.kind == patch_kind.DOCUMENTS
    if not testable and not preparation.preview:
        raise ValueError("A patch is tested with pytest, and this project has no Python files. Write the request without /implement to get the code in the chat. Nothing was sent.")
    if preparation.preview:
        emit(Title("Local implementation preview"))
    _summary(session, preparation)
    if testable and preparation.out_of_reach:
        emit(Note("A patch is tested with pytest, and no Python test uses the files of this request. To get only the code in the chat, write it without /implement.", "warn"))
    repair = preparation.repair
    if repair is not None:
        emit(Field("Repair proposal", repair.patch_id),
             Field("Preserved tests", _safe(", ".join(repair.new_tests))),
             Note("The request includes the previous diff and tests. Pytest output remains in local history.", "info"))
    if session.effort:
        emit(*effort_blocks(session.effort))
    if preparation.preview:
        if not testable:
            emit(Note("A patch is tested with pytest, and this project has no Python files. Write the request without /implement to get the code in the chat.", "warn"))
        if not preparation.policy.allow_send:
            emit(Note("Repository policy blocks sending to the provider.", "warn"))
        emit(Note("Nothing was sent, executed or applied.", "info"))
        return None
    if not authorized and not console_ui.agreed("Send this patch request? Type yes to send (Enter cancels): "):
        raise Cancelled("Cancelled. Nothing was sent.")
    from .live_code import showing
    with _working(f"Requesting patch from {DESTINATIONS[session.provider]}") as waiting, \
            showing(waiting, patch=True, source=getattr(preparation, "source_sample", None)):
        extra = {"effort": session.effort} if session.effort else {}
        result = implementation.implement(preparation, provider=session.provider, model=session.model,
                                           blue=session.blue, data_dir=session.data_dir, **extra)
    _show_result(result, preparation.kind, data_dir=session.data_dir)
    if result.state == "VALIDADO" and preparation.location != session.repo:
        # Follow-up /test and /apply must review this checkout without enabling new chat sources.
        use_sources = session.use_sources
        session.select_repository(preparation.location, session.lookup_scope(preparation.location))
        session.use_sources = use_sources
        emit(Field("Selected repository", _safe(display_path(str(preparation.location)))))
    if result.state == "REJEITADO" and session.one_shot:
        raise ValueError(f"Patch {result.patch_id} REJECTED. See anaconda patches {result.patch_id}.")
    return result


def _tests_field(preparation) -> str:
    """What runs after the review. The new tests of a request that keeps the behavior have to pass before the patch too."""
    if preparation.tests:
        return ", ".join(preparation.tests)
    return {patch_kind.TESTS: "new tests, which must pass on the current code", patch_kind.SAME: "new tests, which must pass before and after the patch",
            patch_kind.DOCUMENTS: "none, because only documents change"}.get(preparation.kind, "only new tests from the patch")


def _confirm_application(session, patch_id: str, *, test_only: bool = False, documents: bool = False) -> None:
    reviewed = getattr(session, "reviewed", None)
    if reviewed is not None:
        if reviewed != patch_id:
            raise ValueError("--yes-i-reviewed must match the full patch ID exactly. Nothing was applied.")
        return
    if not _interactive():
        action = "Testing" if test_only else "Applying"
        raise ValueError(f"{action} requires confirmation in an interactive terminal or --yes-i-reviewed PATCH_ID. "
                         "Nothing was applied.")
    action = (" in a disposable copy without applying the patch" if test_only else
              " and, if they pass, apply the patch (without a commit)")
    question = ("Review the diff above. Apply the patch (without a commit)? Type yes to continue (Enter cancels): " if documents else
                "Review the diff above. Run the candidate tests with your local authority"
                f"{action}? Type yes to continue (Enter cancels): ")
    if not console_ui.agreed(question):
        raise Cancelled("Cancelled. Nothing was applied.")
    data_dir = getattr(session, "data_dir", None)
    full = data_dir is not None and implementation.command_id(data_dir, patch_id) == patch_id
    answer = console_ui.ask("Type the full patch ID to confirm (Enter cancels): " if full else
                            "Type the short patch ID to confirm (Enter cancels): ").strip()
    if not answer:
        raise Cancelled("Cancelled. Nothing was applied.")
    if full:
        if answer != patch_id:
            raise ValueError("The full patch ID does not match. Nothing was executed.")
        return
    if answer != implementation.short_id(patch_id):
        raise ValueError("The short patch ID does not match. Nothing was executed." if test_only else
                         "The short patch ID does not match. Nothing was applied.")
    # Another session can save a colliding patch while the confirmation prompt is open.
    if data_dir is not None and implementation.resolve_id(data_dir, answer) != patch_id:
        raise ValueError("The full patch ID does not match. Nothing was executed.")


def _last_check(check: dict, *, historical: bool = False) -> Field:
    """When the reviewed tests ran here, and how each side ended (the new test must fail on the base)."""
    dot = f" {theme.glyph('dot', theme.mode())} "
    parts = [_when(check["em"])]
    for code, place in ((check["base"], "on the base"), (check["candidato"], "with the patch")):
        if code is not None:
            parts.append(tr(f"passed {place}" if code == 0 else f"failed {place} (exit code {code})"))
    label = "Previous successful local check" if historical else "Last local check"
    return Field(label, dot.join(parts))


def _inspect(session, arg: str) -> None:
    """Display the sealed local record without requiring a checkout or starting tests."""
    patch_id = implementation.resolve_id(session.data_dir, arg)
    record = patch_record(session.data_dir, patch_id)
    diff = implementation.recorded_diff(record)
    outcomes = record["desfechos"] or {}
    receipt = record["recibo_provedor"] or {}
    blocks = [*_patch_title(patch_id, record["estado"]), Field("Base commit", record["commit_base"])]
    if receipt.get("requested_model"):
        blocks.append(Field("Requested model", _safe(receipt["requested_model"]), data=True))
    if receipt.get("requested_reasoning_effort"):
        blocks.append(Field("Requested effort", _safe(receipt["requested_reasoning_effort"])))
    if record["motivo"]:
        blocks.append(Field("Reason", _record_reason(record["motivo"]),
                            tone="error" if record["estado"] == "REJEITADO" else "", data=True))
    if previous := outcomes.get("corrige"):
        blocks.append(Field("Repairs proposal", _safe(previous)))
    if check := outcomes.get("ultima_verificacao"):
        blocks.append(_last_check(check, historical=record["estado"] == "REJEITADO"))
    emit(*blocks)  # together, so that the values share one column
    if diff:
        emit(Title("Recorded diff", note=_diff_summary(_lines(diff)), level=2))
        _show_diff(diff)
    else:
        emit(Note("This record does not contain a diff.", "info"))
    historical = record["estado"] == "REJEITADO" and bool(outcomes.get("ultima_verificacao"))
    stopped = historical and (outcomes.get("aplicacao") or outcomes.get("aplicacao_base"))
    if tests := outcomes.get("testes"):
        label = "Earlier candidate tests" if stopped else "Recorded candidate tests" if historical else "Candidate tests"
        _show_output(tests, label)
    if historical and (base := outcomes.get("testes_base")):
        _show_output(base, "Recorded tests on the base")
    elif not outcomes.get("testes") and record["estado"] == "REJEITADO" and (base := outcomes.get("testes_base")):
        _show_output(base, "New tests on the base")


def _apply(session, arg: str, *, test_only: bool = False) -> None:
    patch_id = implementation.resolve_id(session.data_dir, arg)
    record, diff = implementation.validated_diff(session.data_dir, patch_id)
    head = implementation._head(repository_root(session.repo))
    if _rich():
        blocks = [*_patch_title(patch_id, record["estado"]), Field("Base commit", _safe(record["commit_base"])),
                  Field("HEAD", _safe(head), tone="" if head == record["commit_base"] else "error")]
    else:
        blocks = [Title(f"Patch {patch_id} · short ID {implementation.short_id(patch_id)} · base {record['commit_base']}"
                        f" · HEAD {head}")]
    if head != record["commit_base"]:
        emit(*blocks)
        raise ValueError("HEAD changed since validation. Revalidate with /implement before applying. "
                         "Nothing was applied.")
    outcomes = record["desfechos"] or {}
    if test_only and "testes_solicitados" not in outcomes:
        emit(*blocks)
        raise ValueError("This patch does not contain a test plan from /implement. Nothing was executed.")
    documents = outcomes.get("pedido") == patch_kind.DOCUMENTS and not outcomes.get("testes_solicitados") and not outcomes.get("arquivos_novos")
    if test_only and documents:
        emit(*blocks)
        raise ValueError(f"This patch only changes documents, so there is no test to run. Use /apply {implementation.command_id(session.data_dir, patch_id)} to review and apply it.")
    if check := outcomes.get("ultima_verificacao"):
        blocks += [_last_check(check), Note("Tests will be repeated after confirmation.", "info")]
    elif tests := outcomes.get("testes"):
        blocks.append(Field("Tests during validation", f"exit code {tests.get('codigo')} · "
                                                   f"{_safe(' '.join(tests.get('comando', [])[3:]))}"))
    elif documents:
        blocks.append(Note("Only documents change, so there is no test to run.", "info"))
    else:
        blocks.append(Note("Tests: awaiting diff review; no candidate code has been executed.", "info"))
    emit(*blocks)
    # Before the review and the tests, which take time, and not only when the files are written.
    missing = [] if test_only else [path for paths in implementation.files_to_write(repository_root(session.repo), record, diff) for path in paths]
    if _rich():
        emit(Line("  " + _diff_summary(_lines(diff)), "muted"))
    _show_diff(diff)
    if not test_only and len(missing) < len(record["arquivos"]):
        written = ", ".join(path for path in record["arquivos"] if path not in missing)
        emit(Note(f"An application of this patch was interrupted. These files already have its changes: {_safe(written)}. "
                  "After your confirmation, the tests run and ANACONDA completes the rest and the record.", "warn"))
    _confirm_application(session, patch_id, test_only=test_only, **({"documents": True} if documents else {}))
    with _working("Running reviewed tests in the disposable worktree"):
        options = {"test_only": True} if test_only else {}
        reasons, verification = implementation.verify_after_review(session.data_dir, session.repo, patch_id, **options)
    if reasons:
        if verification.get("testes"):
            _show_output(verification["testes"], "Tests after review")
        elif verification.get("testes_base"):  # the new tests on the base commit (they must fail there)
            _show_output(verification["testes_base"], "New tests on the base")
        next_step = "/implement again, adjusting the request or --tests=PATH."
        if implementation.failed_on_base_and_candidate({**outcomes, **verification}):
            command = "anaconda implement" if session.one_shot else "/implement"
            next_step = f"{command} --preview --repair={implementation.command_id(session.data_dir, patch_id)} REQUEST."
        stopped = (verification.get("aplicacao") or verification.get("aplicacao_base")
                   or not (verification.get("testes") or verification.get("testes_base")))
        headline = ("Patch REJECTED during verification: " if stopped
                    else "Patch REJECTED after reviewed tests: ")
        raise ValueError(headline + "; ".join(map(tr, reasons))
                         + ". Next: " + next_step)
    if tests_reviewed := verification.get("testes"):
        note = _situation(tests_reviewed)
        emit(Note(f"Tests after review: {note.text}", note.kind))
    if test_only:
        emit(Note("Tests completed in the disposable copy without applying the patch to the project.", "ok"),
             Line(f"To test again and apply, use /apply {implementation.command_id(session.data_dir, patch_id)}.", "muted"))
        return
    applied = implementation.apply(session.data_dir, session.repo, patch_id, verification=verification)
    with suppress(KeyboardInterrupt):  # it is done, so "cancelled" would be false
        emit(Note(f"Patch {patch_id} APPLIED to the working tree. Nothing was committed; review with git diff.", "ok"))
        emit(*_undo_advice(session.repo, applied or record, patch_id))
        if not getattr(session, "one_shot", False):
            emit(Line("After you commit, ask: review the last commit.", "muted"),
                 *finding_patches.to_record(session.data_dir, patch_id, repository_root(session.repo)))


def _applied_files(repo, record: dict) -> tuple[list[str], list[str]]:
    """(changed, new) among the record's validated files: a file absent from HEAD was created by the patch."""
    files = list(record.get("arquivos") or [])
    existing = set(implementation._existing_in_head(repository_root(repo), files))
    return [c for c in files if c in existing], [c for c in files if c not in existing]


def _undo_advice(repo, record: dict, reference: str) -> list:
    """Offer whole-file commands only when they still refer to the reviewed changes."""
    files = list(record["arquivos"])
    conflicts = files
    try:
        root = repository_root(repo)
        if implementation._head(root) != record["commit_base"]:
            return [Note(f"The current commit differs from the base of patch {reference}. Check the project and review /patches {reference}.", "warn")]
        changed, new = _applied_files(root, record)
        conflicts = implementation._changes(root, files, staged=True)
        if not conflicts:
            if diff := implementation.recorded_diff(record):
                parts = implementation._parts(root, files, changed, diff)
                if "originais" in record["desfechos"] and changed:
                    conflicts = _restore_conflicts(root, changed, record)
                if not conflicts:
                    expected = implementation._postimages(root, record["commit_base"], parts)
                    conflicts = [name for name in files if not _matches(root / name, expected[root / name])]
            else:  # A legacy record without a diff cannot identify any local changes as its own.
                conflicts = implementation._check_tree(root, [], changed) + [name for name in new if (root / name).exists()]
            # Reconstructing a patch takes time. A later git add changes the source used by git restore.
            if not conflicts and implementation._head(root) == record["commit_base"]:
                conflicts = implementation._changes(root, files, staged=True)
                if not conflicts:
                    return _undo_blocks(changed, new)
    except (OSError, ValueError, RuntimeError, KeyError):
        pass
    names = _safe(", ".join(conflicts or files))
    return [Note(f"Possible undo conflict in {names}. Compare /patches {reference} with your files and undo only the patch lines.", "warn")]


def _restore_conflicts(root, changed, record) -> list[str]:
    """Check Git's actual checkout bytes and permissions without touching the project or updating the index."""
    from pathlib import Path
    from .kept_files import fingerprint, postimage
    from .processes import temporary_workdir

    values = record["desfechos"]["originais"]
    if not isinstance(values, list) or len(values) != len(record["arquivos"]):
        return changed
    saved = dict(zip(record["arquivos"], values, strict=True))
    # Advice must not depend on running custom file filters.
    attrs = implementation._git(root, ["--literal-pathspecs", "check-attr", "-z", "filter", "--", *changed])
    if attrs.timed_out or attrs.code or attrs.output != "".join(f"{path}\0filter\0unspecified\0" for path in changed):
        return changed
    with temporary_workdir(prefix="anaconda-restore-") as directory:
        out = Path(directory)
        result = implementation._git(root, ["--literal-pathspecs", "checkout-index", f"--prefix={out.as_posix()}/", "--", *changed])
        if result.timed_out or result.code:
            return changed
        return [path for path in changed if (image := postimage(out / path)) is None or saved.get(path) != fingerprint(image)]


def _matches(path, expected) -> bool:
    from .kept_files import postimage
    try:
        return postimage(path, len(expected.contents) + 1 if expected else 0) == expected
    except OSError:
        return False


def _cited(path: str) -> str:
    """One literal argument for the explicitly labelled POSIX-shell instruction."""
    return shlex.quote(path)


def _undo_blocks(changed: list[str], new: list[str]) -> list:
    """What changed and how to review or undo it, as text only: nothing here is run."""
    blocks = [Field("Changed files", _safe(", ".join(changed)))] if changed else []
    if new:
        blocks.append(Field("New files", _safe(", ".join(new))))
    blocks.append(Line("Review: git diff", "muted"))
    if changed or new:
        blocks.append(Line("Before undoing, check git status --short. Only restore or remove files that still match the patch.", "muted"))
    if changed:
        if os.name == "posix":
            blocks.append(Line(_safe(f"Undo (sh/Bash): git --literal-pathspecs restore -- "
                                     f"{' '.join(map(_cited, changed))}"), "muted"))
        elif all(re.fullmatch(r"\w[\w./ -]*", path) for path in changed):
            # These names mean the same in PowerShell, cmd and Bash.
            names = " ".join(f'"{path}"' if " " in path else path for path in changed)
            blocks.append(Line(_safe(f"Undo: git --literal-pathspecs restore -- {names}"), "muted"))
        else:
            blocks.append(Line("Undo: use Git to restore the files listed under Changed files.", "muted"))
    if new:
        blocks.append(Line("To undo new files, manually remove the paths listed under New files.",
                           "muted"))
    return blocks


def _card(r: dict) -> list:
    """Rich /patches: ``curto  ESTADO  data hora  arquivos``, then the full ID (and the reason) in muted."""
    blocks = [Spans((("accent", f"{implementation.short_id(r['id'])}  "), (_STATES.get(r["estado"], ""),
                     f"{tr(_safe(_STATE_LABELS.get(r['estado'], r['estado']))):<10}  "),
                    ("muted", f"{_when(r['criado_em'])}  "),
                     ("", _safe(", ".join(r["arquivos"])))), hang=4),
              Line(f"  {_safe(r['id'])}", "muted")]
    if r["motivo"]:
        blocks.append(Spans((("muted", "  " + _record_reason(r["motivo"], summary=True)),), hang=2, data=True))
    return blocks


def _list(session) -> None:
    records = patches(session.data_dir)
    if not records:
        emit(Note("No patches in local history. Request one with /implement TEXT.", "info"))
    if _rich():
        if records:
            emit(Title("Patches", note=str(len(records)), lead=False),
                 *(block for number, r in enumerate(records) for block in ([Line("")] if number else []) + _card(r)))
        return
    emit(*(Spans((("accent", f"{implementation.short_id(r['id'])}  "), ("muted", f"{r['id']}  "),
                  (_STATES.get(r["estado"], ""), f"{tr(_STATE_LABELS.get(r['estado'], r['estado'])):<10} "),
                  ("muted", f"{_when(r['criado_em'])}  "),
                  ("", _safe(", ".join(r["arquivos"]))),
                  ("muted", " · " + _record_reason(r["motivo"], summary=True) if r["motivo"] else "")), hang=2, data=True)
           for r in records))


_STATES = {"VALIDADO": "info", "APLICADO": "ok", "REJEITADO": "error", "DESCARTADO": "muted"}
_STATE_LABELS = finding_patches.LABELS


def _pending_patch(session, command: str) -> str:
    """The newest patch still waiting for a review on the current commit, for a command without an ID."""
    waiting = implementation.pending_patch(session.data_dir, session.repo)
    if not waiting:
        raise ValueError("No patch is waiting for a review on this commit. Use /patches to see the others.")
    pid = implementation.command_id(session.data_dir, waiting["id"])
    if command == "/descartar":  # It cannot be undone and has no other confirmation.
        raise ValueError(f"Use /discard {pid} to discard the newest patch.")
    emit(Line(f"Using the newest patch ({pid})", "muted"))
    return waiting["id"]


def handle_patch(session, command: str, arg: str | None, *, authorized: bool = False) -> None:
    if command in {"/testar", "/aplicar", "/descartar"} and not arg:
        arg = _pending_patch(session, command)
    if command == "/criar":
        _create(session, arg or "", authorized)
    elif command == "/implementar":
        _implement(session, _request_options(arg or ""), authorized)
    elif command in {"/testar", "/aplicar"}:
        _apply(session, arg, test_only=command == "/testar")
    elif command == "/descartar":
        record = implementation.discard(session.data_dir, implementation.resolve_id(session.data_dir, arg))
        emit(Note(f"Patch {record['id']} DISCARDED.", "ok"))
    elif command == "/patches" and arg:
        _inspect(session, arg)
    else:
        _list(session)
