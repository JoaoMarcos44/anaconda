"""The local rules in the files that an analysis leaves out.

A saved analysis covers one batch with a byte limit, so its records stay small. The rules themselves are fast, so this scan
checks every Python file of the scope and says where the other findings are. It keeps no source text and sends nothing.
"""
from __future__ import annotations

import time

from . import name_definitions, snapshot
from .engineering_context import is_test_path
from .slicing import parse_source
from .static_rules import BY_ID, RULES, dispatch, inspect_tree

_SECONDS = 10.0
_MAX_FINDINGS = 200
_SHOWN = 10  # rows of one rule in one file
_LINES = 8
_SEVERITY = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
_LEFT_OUT = ("total_size", "file_limit", "file_size", "review_budget")


def scan(index, rule_ids=(), *, skip=frozenset()) -> dict:
    """The findings of the rules in the Python files outside `skip`: where they are, without their text."""
    deadline = time.monotonic() + _SECONDS
    by_node = dispatch([BY_ID[ident] for ident in rule_ids] if rule_ids else RULES)
    entries = {path: entry for path, entry in name_definitions.readable(index).items()
               if path.casefold().endswith(".py") and path not in skip}
    order = sorted(entries, key=lambda path: (is_test_path(path), path))
    findings, read, unread, omitted, complete = [], 0, 0, 0, True
    try:
        for path, contents in snapshot.scan(index, {path: entries[path] for path in order}, deadline) if order else ():
            if time.monotonic() >= deadline:
                complete = False
                break
            read += 1
            source = snapshot.text_of(contents)[0]
            try:
                tree = parse_source(source) if source is not None else None
            except (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError):
                tree = None
            if tree is None:
                unread += 1
                continue
            found, more = inspect_tree(path, source, tree, by_node, _MAX_FINDINGS)
            findings += [{key: item[key] for key in ("rule_id", "severity", "path", "line", "observation")} for item in found]
            omitted += more
    except (ValueError, OSError):
        complete = False
    rank = {name: position for position, name in enumerate(_SEVERITY)}
    findings.sort(key=lambda item: (is_test_path(item["path"]), rank.get(item["severity"], len(rank)), item["path"], item["line"]))
    return {"files": {"total": len(entries), "read": read, "unparsed": unread}, "findings": findings[:_MAX_FINDINGS],
            "total": len(findings) + omitted, "files_with_findings": len({item["path"] for item in findings}), "complete": complete}


def left_out(report: dict) -> bool:
    """Whether a saved analysis stopped at a limit. A chosen batch is complete in itself."""
    coverage = report["coverage"]
    return not coverage.get("source_batch") and any(coverage.get("skipped", {}).get(reason) for reason in _LEFT_OUT)


def show(session, report: dict, scope: str, values: dict) -> None:
    """After an analysis that left files out, check the rules in the others and list where the findings are."""
    if not left_out(report):
        return
    from .display import Cancelled
    from .terminal import _working
    from .theme import Note, emit
    try:
        with _working("Checking the rules in the other files"):
            found = session.repository_action("rules", scope=scope, targets=tuple(report["coverage"]["scanned"]),
                                              **{key: value for key, value in values.items() if key == "languages"})
    except (KeyboardInterrupt, Cancelled):
        emit(Note("The other files were not checked. The analysis above is saved.", "info"))
        return
    emit(*blocks(found, session.one_shot))


def blocks(found: dict, one_shot: bool = False) -> list:
    from .display import safe_text
    from .i18n import tr
    from .terminal_views import _count, _path_label
    from .theme import Line, Note, Spans, Title
    files, total = found["files"], found["total"]
    if not files["total"]:
        return []
    result = [Title("Rules in the other files", level=2)]
    read = _count(files["read"], "Python file", "Python files")
    if not found["complete"]:
        checked = f"{files['read']} of {_count(files['total'], 'Python file', 'Python files')}"
        result.append(Note(f"Time limit reached: {checked} checked. Repeat with --scope PATH to check the rest." if one_shot
                           else f"Time limit reached: {checked} checked. Use /analyze PATH to check one directory.", "warn"))
    if not total:
        return [*result, Line(f"0 findings in {read} outside this batch.", "muted")]
    result.append(Line(f"{_count(total, 'finding', 'findings')} in {_count(found['files_with_findings'], 'file', 'files')}. "
                       f"Checked: {read} outside this batch."))
    groups = {}
    for item in found["findings"]:
        groups.setdefault((item["path"], item["rule_id"], item["observation"]), []).append(item["line"])
    rows = list(groups.items())[:_SHOWN]
    for (path, rule, observation), lines in rows:
        where = ", ".join(map(str, lines[:_LINES])) + (" …" if len(lines) > _LINES else "")
        result.append(Spans((("warn", f"{rule}  "), ("accent", f"{_path_label(path)}:{where}  "), ("", tr(safe_text(observation)))), hang=2))
    if (rest := total - sum(len(lines) for _, lines in rows)) > 0:
        result.append(Line(f"… and {_count(rest, 'more finding', 'more findings')}.", "muted"))
    return [*result, Line("They are not in the saved analysis. Use anaconda analyze --scope PATH to record the ones of a file or directory."
                          if one_shot else
                          "They are not in the saved analysis. Use /analyze PATH to record the ones of a file or directory.", "muted")]
