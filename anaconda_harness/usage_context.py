"""Select the places that use a name when the question asks who calls it, where it is used or what a change breaks.

The definition alone cannot answer that. A call in Python is proven through its imports, as in `/buscar callers:`. Other
uses are found by the name in code, outside comments and strings, and a note says that their target is not proven.
"""
from __future__ import annotations

import time
from collections import defaultdict
from contextlib import suppress
from dataclasses import replace
from heapq import heappop, heappush
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, cross_file, envelope, indirect_tests, question_focus, scope_lookup, snapshot as snapshots
from .architecture import _aliases, _module
from .caller_evidence import module_test_calls, only_parameter_mentions
from .chat_context import SourceContext
from .context_callers import (
    _HOMONYM_LINES, _INFERENCE_MAX_BYTES, _INFERENCE_MAX_FILES, _MAX_HOMONYMS, _batches, _definition_alone,
    _definition_rows, _named, _oversized_note, _python_targets, _shown, _with_companions, _without_secrets,
)
from .engineering_context import is_test_path
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES, language_for
from .slicing import compared_function_rows, physical_lines
from .source_layout import _masked

_NOTE_BYTES = 256  # room for the line that says what the sources leave out
_MAX_SITES = 100  # places counted
_MAX_SENT = 40
_AROUND = 1
_IMPORT = re.compile(r"\s*(?:from\s+[\w.]+\s+import\b|import\b|use\s|using\s|export\s.*\bfrom\b|package\s|#\s*include\b|"
                     r"(?:const|let|var)\s[^=]*=\s*require\s*\([^()]*\)(?:\.\w+)?\s*;?\s*$)")
# Publishing a name does not use it: `module.exports = { total }`, `exports.total = total`, `export { total }`.
_EXPORTED = re.compile(r"(?m)^[ \t]*(?:(?:module\.)?exports[ \t]*=[ \t]*\{[\w$\s,:]*\}|export[ \t]*\{[\w$\s,]*\}(?![ \t]*from\b)|"
                       r"(?:module\.)?exports(?:\.[\w$]+)?[ \t]*=[ \t]*[\w$]+[ \t]*;?[ \t]*$|export[ \t]+default[ \t]+[\w$]+[ \t]*;?[ \t]*$)")
_LISTED = 12
_TEST_FILE = re.compile(r"(?:^|/)(?:__tests__|specs?)/|[._-](?:test|spec)\.\w+$|_test\.(?:go|dart)$|Tests?\.(?:java|kt|cs|php|scala|swift)$|_unittest\.\w+$")


class _Site(NamedTuple):
    definition: question_focus.Definition
    rows: object  # {line: text} or a CallSite with its import evidence
    source: str
    lines: frozenset[int]  # resolved Python callees, otherwise occurrences of the name
    proven: bool
    via: tuple[tuple[str, frozenset[int]], ...] = ()  # earlier calls on an indirect test path

    def for_notes(self):
        """Keep locations for smaller selections, without retaining the source files."""
        return self._replace(rows=None, source="")


class _Search(NamedTuple):
    files: dict[str, str]
    partial: bool


def _usage_paths(index, paths, possible, prefer_tests, anchor):
    """Choose files under the existing read limits and preserve normal caller order."""
    tests = {p for p in paths if _is_test(p)}

    def ordinary(path):
        return path in tests, path

    if len(paths) <= _INFERENCE_MAX_FILES and sum(index.entries[p].size for p in paths) <= _INFERENCE_MAX_BYTES:
        return sorted(paths, key=ordinary)

    # Keep the cited file and likely declarations. A broad declaration pattern
    # can also match calls, so reserve a test for an explicit coverage question.
    first_test = min(tests, default=None) if prefer_tests else None

    def priority(path):
        if path == anchor:
            return 0, path
        if path == first_test:
            return 1, path
        if path in possible and path not in tests:
            return 2, path
        return (3 if (path in tests) == prefer_tests else 4), path

    chosen, used = [], 0
    for path in sorted(paths, key=priority):
        if len(chosen) == _INFERENCE_MAX_FILES:
            break
        size = index.entries[path].size
        if used + size <= _INFERENCE_MAX_BYTES:
            chosen.append(path)
            used += size
    return sorted(chosen, key=ordinary)


def _files_using(index, name, only=None, *, prefer_tests=False, anchor=None):
    """The authorized files that write the name, or None when the scope is beyond the lookup."""
    paths = [only] if only else [path for path in index.entries if language_for(path)]
    paths = [path for path in paths if path in index.entries]
    possible = set()
    if scope_lookup.exceeds_capture(index, paths):
        if (found := scope_lookup.files_naming(index, paths, [name], exact=True)) is None:
            return None
        paths = [path for path, _ in found]
        possible = {path for path, declares in found if declares}
    chosen = _usage_paths(index, paths, possible, prefer_tests, anchor)
    files = {path: text for batch in _batches(index, chosen)
             for path, text in snapshots.read_inventory(index, batch).files.items()}
    word = re.compile(rf"(?<![\w$]){re.escape(scope_lookup.split(name)[1])}(?![\w$])")
    large = {path: text for path, text in scope_lookup.oversized_texts(index, [name]).items() if only in (None, path)}
    unread = any(entry.size > scope_lookup.MAX_EXCERPT_FILE_BYTES and only in (None, path)
                 for path, entry in index.oversized.items())
    return _Search({path: text for path, text in {**files, **large}.items() if word.search(text)},
                   len(chosen) < len(paths) or unread)


def _uses(path, source, words, definitions, leaf):
    """{line} where the code writes one of the words, without imports and the header of its own definitions."""
    lines = physical_lines(source)
    masked = _masked(PurePosixPath(path).suffix.casefold(), source) or lines
    pattern = re.compile(r"(?<![\w$])(?:" + "|".join(map(re.escape, sorted(words))) + r")(?![\w$])")
    headers = {n for d in definitions if d.leaf == leaf for n in range(d.first, d.signature_end + 1)}
    if PurePosixPath(path).suffix.casefold() in SCRIPT_SUFFIXES:
        text = "\n".join(masked[:len(lines)])
        line, position = 1, 0
        for match in _EXPORTED.finditer(text):
            line += text.count("\n", position, match.start())
            position = match.start()
            headers.update(range(line, line + match[0].count("\n") + 1))
    declared = re.compile(rf"\b(?:def|class|func|function|fn|interface|struct|enum|trait|type|record)\s+{re.escape(leaf)}\b")
    return {n for n, text in enumerate(masked[:len(lines)], 1)
            if n not in headers and pattern.search(text) and not _IMPORT.match(text) and not declared.search(text)}


def _grouped_uses(definitions, uses):
    """Group lines in source order with the same innermost and tie rules as enclosing()."""
    grouped = defaultdict(set)
    if len(uses) <= 1:
        for line in uses:
            grouped[question_focus.enclosing(definitions, line)].add(line)
        return grouped
    # A decorator can start before the definition itself. Order the intervals
    # by their actual start, keeping original position for equal-size overlaps.
    pending = sorted((d.start, i, d) for i, d in enumerate(definitions))
    active = []
    pos = 0
    for line in sorted(uses):
        while pos < len(pending) and pending[pos][0] <= line:
            _, index, item = pending[pos]
            heappush(active, (item.last - item.first, index, item))
            pos += 1
        while active and active[0][2].last < line:
            heappop(active)
        grouped[active[0][2] if active else None].add(line)
    return grouped


def _window(lines, uses, first, last):
    return {n: lines[n - 1] for use in uses for n in range(max(first, use - _AROUND), min(last, use + _AROUND) + 1)
            if lines[n - 1].strip()}


def _reaches(index, path, source, target):
    """Whether a call in `path` can be one of the target: the same language and, in scripts, the import of its file."""
    caller, called = (PurePosixPath(item).suffix.casefold() for item in (path, target.path))
    if caller in SCRIPT_SUFFIXES and called in SCRIPT_SUFFIXES:
        return path == target.path or cross_file.script_links(
            path, source, target.owner or target.leaf, target.path, index.entries, index.scope)
    if caller in C_SUFFIXES and called in C_SUFFIXES:
        return True  # C++ calls C, and a header can hold either.
    return language_for(path) == language_for(target.path)


def _sites(index, files, found, name, targets, deadline, alternatives=(), *, with_direct_imports=False,
           prefer_tests=False):
    """(the places that use the name, proven calls first and tests last; whether every file was looked into)."""
    leaf, sites, complete = scope_lookup.split(name)[1], [], True
    links = _python_targets(index, files, [d for items in found.values() for d in items], deadline)
    alias = re.compile(rf"(?<![\w$]){re.escape(leaf)}\s+as\s+([A-Za-z_]\w*)")
    # A coverage question must reach its direct tests before a crowded production file exhausts the limit.
    paths = sorted(files, key=lambda path: not _is_test(path)) if prefer_tests else files
    for path in paths:
        if time.monotonic() >= deadline:
            complete = False
            break
        source, definitions = files[path], found[path]
        words = {leaf, *alias.findall(source)}
        grouped = _grouped_uses(definitions, _uses(path, source, words, definitions, leaf))
        if not grouped:
            continue
        lines = physical_lines(source)
        reached = [target for target in targets if _reaches(index, path, source, target)]
        linked = bool(reached) and PurePosixPath(path).suffix.casefold() in SCRIPT_SUFFIXES
        # Keep the same ordering even at the limit. An early mention may still
        # give up its place to a later proven call in this file.
        tentative = []
        for definition, uses in grouped.items():
            if definition in targets:
                continue  # A recursion says nothing about who uses the function.
            if time.monotonic() >= deadline:
                complete = False
                break
            # A declaration without a use is not an omitted caller at the exact limit.
            if (definition and path.casefold().endswith(".py")
                    and only_parameter_mentions(source, definition, lines, uses, words, links, declarations_only=True)):
                continue
            if len(sites) >= _MAX_SITES:
                complete = False
                break
            if definition is None:
                proven = linked
                if prefer_tests and reached and path.casefold().endswith(".py") and _is_test(path):
                    if calls := module_test_calls(path, source, uses, reached, links):
                        uses, proven = calls, True
                imports = {n: text for n, text in enumerate(lines, 1) if _IMPORT.match(text) and leaf in text}
                outside = question_focus.Definition(path, "", "", "", min(uses), min(uses), max(uses))
                rows = {**imports, **_window(lines, uses, 1, len(lines))}
                (sites if proven else tentative).append(_Site(outside, rows, source, frozenset(uses), proven))
                continue
            rows = next((rows for target in reached if (rows := question_focus.call_rows(
                source, definition, target.name, target_path=target.path, targets=links,
                with_direct_imports=with_direct_imports, with_call_lines=True))), None)
            proven = rows is not None or linked
            if isinstance(rows, question_focus.CallSite) and rows.call_lines:
                uses = rows.call_lines
            if (not proven and reached and (with_direct_imports or prefer_tests and _is_test(path))
                    and path.casefold().endswith(".py")
                    and only_parameter_mentions(source, definition, lines, uses, words, links)):
                continue
            # A single call proven to reach another Python definition belongs to that one.
            if (not proven and alternatives and len(uses) == 1 and path.casefold().endswith(".py")
                    and sum(word in words for word in re.findall(r"\w+", lines[min(uses) - 1])) == 1
                    and any(question_focus.call_rows(source, definition, other.name, target_path=other.path, targets=links)
                            for other in alternatives)):
                continue
            if not proven and len(sites) + len(tentative) >= _MAX_SITES:
                complete = False
                continue
            if rows is None:
                rows = {**_definition_rows(source, definition, 0), **_window(lines, uses, definition.start, definition.last)}
            (sites if proven else tentative).append(_Site(definition, rows, source, frozenset(uses), proven))
        remaining = _MAX_SITES - len(sites)
        if len(tentative) > remaining:
            complete = False
        sites.extend(tentative[:remaining])
        if not complete:
            break
    return sorted(sites, key=lambda site: (_is_test(site.definition.path), not site.proven)), complete


def outside_uses(index, name, path, skip, deadline):
    """(places outside the `skip` files that use the name, whether the search was partial), or None beyond the lookup.

    `path` defines the name. Without one, the name no longer exists there and any use may be broken.
    """
    if (search := _files_using(index, name, anchor=path)) is None:
        return None
    found = {file: question_focus.definitions(file, source) for file, source in search.files.items()}
    targets = [d for d in _named([d for items in found.values() for d in items], name, exact=True) if d.path == path]
    if path and not targets:
        return [], True
    sites, complete = _sites(index, search.files, found, name, targets, deadline)
    places = [site for site in sites if site.definition.path not in skip and (site.proven or not path or not _elsewhere(found, site, name))]
    return places[:_MAX_SENT], search.partial or not complete


def _elsewhere(found, site, name):
    """An unproven use in a file that defines the same name itself is a use of that other definition."""
    return bool(_named(found[site.definition.path], name, exact=True))


def _module_members(found, name, path, scope):
    """Match Python module prefixes against actual declarations. An exact class member keeps precedence."""
    matches = []
    for file, items in found.items():
        if (not path or file == path) and any(d.name == name for d in items):
            return []
        if not file.casefold().endswith(".py"):
            continue
        aliases = _aliases(_module(file), scope)
        if file == path:
            aliases.add(PurePosixPath(file).stem)
        matches.extend(d for d in items if any(name == f"{module}.{d.name}" for module in aliases))
    return matches


def _add_target(context, target, limit):
    """Use spare space for a complete definition before adding tests that it would later displace."""
    if target is None or target[0].path in context.paths:
        return context
    definition = _definition_alone(context.revision, *target, limit)
    if definition is None or definition.notes:
        return context  # Keep a short selection's scope and omission notices intact.
    text = envelope.annotated(context.text, definition.text)
    rows = (*definition.lines_by_path, *context.lines_by_path)
    trial = replace(definition, text=text, lines_by_path=rows, paths=(*definition.paths, *context.paths),
                    fallback_factory=lambda: context)
    return trial if trial.size_bytes <= limit else context


def _short_roles(context, headings):
    """Shorten only our exact envelope headings, also on each smaller approved selection."""
    if context is None:
        return None
    text = "\n".join(headings.get(line, line) for line in context.text.split("\n"))

    def fallback():
        return _short_roles(context.fallback_context, headings)

    return replace(context, text=text, base_context=None, fallback_factory=fallback if context.may_reduce else None)


def _visible(sent, path, lines):
    rows = sent.get(path, ())
    return rows is None or not lines.isdisjoint(rows)


def _shared_steps(sites):
    """An intact, unambiguous path through at least two Python caller files."""
    callers = tuple((s.definition.path, s.lines) for s in sites if not s.via)
    tests = [s for s in sites if s.via]
    if (tests and len({path for path, _ in callers}) > 1
            and all(s.definition.path.casefold().endswith(".py") for s in sites)
            and all(s.via == callers for s in tests)):
        return callers
    return ()


def _ordered_companions(context, choices, limit, role, fits=None):
    """Take a prefix. Later steps cannot replace a longer, earlier step."""
    for choice in choices:
        candidate = _with_companions(context, [choice], limit, role, fits=fits)
        if candidate is context:
            break
        context = candidate
    return context


def _available_paths(sites, files, route):
    """Do not bridge a missing or withheld step in a single Python chain."""
    available = []
    for site in sites:
        if len(available) >= _MAX_SENT:
            break
        if site.definition.path in files:
            available.append(site)
        elif route and not site.via:
            break
    return available


def _initial_paths(context, sites, role, budget, steps):
    """Attach the callers in route order before attempting any of their tests."""
    parts = [(s.definition, s.rows, s.source) for s in sites]
    if steps:
        context = _ordered_companions(context, parts[:len(steps)], budget, role)
        sent = dict(context.lines_by_path)
        if not all(_visible(sent, *step) for step in steps):
            return context
        parts = parts[len(steps):]
    return _with_companions(context, parts, budget, role)


def _short_path_roles(context, role, shown):
    headings = {envelope.header(path, role): envelope.header(path, "teste" if path in shown else "chamada")
                for path in context.paths}
    return _short_roles(context, headings)


def _chain_roles(short, target):
    headings = {envelope.header(p, "chamada"): envelope.header(p, "uso") for p in short.paths}
    old = envelope.header(target.path, f"definição sem análise de dependências: {target.name}")
    headings[old] = envelope.header(target.path, envelope.CHAIN_TARGET)
    return _short_roles(short, headings)


def _fill_paths(context, sites, role, total, describe, target, route):
    """Spend unused notice space on more of the same paths without replacing any selected calls."""
    def fits(candidate, limit=None):
        # A new call can add citations and a single Python block can need a longer legend.
        return chat_context._sized(envelope.annotated(candidate.text, describe(candidate, limit=limit))) <= total

    sent = dict(context.lines_by_path)
    pending = [s for s in sites if not _visible(sent, s.definition.path, s.lines)]
    if not pending:
        return context
    shared = bool(route) and len(sites) - len(route) > 1
    limit = total - len(describe(context).encode("utf-8")) - 1
    if limit > context.size_bytes:
        steps = [(s.definition, s.rows, s.source) for s in pending if not s.via]
        if steps:
            add_steps = _ordered_companions if route else _with_companions
            context = add_steps(context, steps, limit, role, fits=fits)
            sent = dict(context.lines_by_path)
    ready = [s for s in pending if s.via and all(_visible(sent, *link) for link in s.via)]
    if not ready:
        if not route or not target or all(_visible(sent, *step) for step in route):
            return context
        has_target = target[0].path in sent
        # With one test keep the usual full headings unless the first caller cannot fit
        # or the newly fitting target displaces an existing caller.
        if not shared and not has_target and sent:
            return context
        steps = sites[:len(route) if shared or has_target else 1]
        missing = ((s.definition, s.rows, s.source) for s in steps
                   if not _visible(sent, s.definition.path, s.lines))
        short = _short_path_roles(context, role, set())
        extra = _ordered_companions(short, missing, limit, "chamada", fits)
        return context if has_target and extra is short else extra
    if limit > context.size_bytes:
        tests = [(s.definition, s.rows, s.source) for s in ready]
        context = _with_companions(context, tests, limit, role, fits=fits)
        sent = dict(context.lines_by_path)

    # When several tests share a target, prefer another proven call over repeated labels.
    # Keep the original blocks unless the shorter roles actually let more evidence through.
    shown = {s.definition.path for s in sites if s.via and _visible(sent, s.definition.path, s.lines)}
    early = len(shown) < 2
    if early and not shared:
        return context
    missing = [(s.definition, s.rows, s.source) for s in ready if not _visible(sent, s.definition.path, s.lines)]
    if not missing:
        return context
    short = _short_path_roles(context, role, shown)
    limit = total - len(describe(short, limit=0).encode("utf-8")) - 1
    with_target = _add_target(short, target, limit)

    def fits_briefly(candidate):
        return fits(candidate, 0)

    if early:
        # Don't reserve a place for a test before the target fits with it. Extend only a prefix
        # of the existing order, so a shorter test cannot soon be displaced by an earlier file.
        if not target or target[0].path not in with_target.paths:
            return context
        first = next(s.definition.path for s in sites if s.via)
        if shown and first not in shown:
            return context
        # Multiple functions in one file share a heading. Keep the original titles if the
        # compact ones don't fit another call, and always account for gaps between functions.
        grouped = not with_target.notes and all(s.definition.path == first for s in sites if s.via)
        base = _chain_roles(with_target, target[0]) if grouped else with_target
        extra = _ordered_companions(base, missing, limit, "teste", fits_briefly)
        if extra is base:
            return with_target if shown and with_target is not short else context
    else:
        extra = _with_companions(with_target, missing, limit, "teste", fits=fits_briefly)
    return context if extra is short else extra


def _complete_paths(context, sites, role, total, summary, target, shared):
    """Try a single combined notice only if it makes every remaining test path visible."""
    sent = dict(context.lines_by_path)

    tests = [s for s in sites if s.via]
    missing = [s for s in tests if not _visible(sent, s.definition.path, s.lines)]
    if not missing or not all(_visible(sent, *step) for site in tests for step in site.via):
        return None
    shown = {s.definition.path for s in tests if _visible(sent, s.definition.path, s.lines)}
    if not shown or (len(shown) < 2 and not shared):
        return None

    limit = total - len(summary.encode("utf-8")) - 1
    pending = [(s.definition, s.rows, s.source) for s in missing]

    def finish(base):
        if base.size_bytes >= limit:
            return None
        complete = _with_companions(base, pending, limit, "teste")
        included = dict(complete.lines_by_path)
        if not all(_visible(included, s.definition.path, s.lines) for s in tests):
            return None
        return complete if chat_context._sized(envelope.annotated(complete.text, summary)) <= total else None

    short = _short_path_roles(context, role, shown)
    if full := finish(short):
        return full
    # Multiple Python callers repeat the same role. The summary already names the target.
    if not shared:
        return None
    return finish(_chain_roles(short, target))


def select(index, revision, budget, name, path=None, *, declared=False, tests=False, explain=None, defer_notes=False):
    """(context, note) with the definition and the places that use the name, or None to keep the usual selection.

    `path` is a file the question cites: the one that defines the name or, otherwise, the only one to look into.
    `declared`: the name is a plain word, so it only counts when the scope declares it.
    `tests`: the question asks which tests cover the name, so only the uses in tests go.
    `explain`: a separate request about the cited "file" or "function" in addition to the uses.
    `defer_notes`: reserve space within the budget for notes and defer them. A fixed diagnostic stays text.
    """
    deadline = time.monotonic() + chat_context._INFERENCE_SECONDS
    total = budget
    if defer_notes:
        budget -= _NOTE_BYTES
    # A module rarely spells its own name, even when its callers do.
    qualified = "." in name and (tests or name.count(".") > 1)
    lookup = scope_lookup.split(name)[1] if qualified else name
    if (search := _files_using(index, lookup, prefer_tests=tests, anchor=path)) is None:
        return None
    found = {path: question_focus.definitions(path, source) for path, source in search.files.items()}
    definitions = [d for items in found.values() for d in items]
    defined = _named(definitions, name, exact=True)
    if qualified and (members := _module_members(found, name, path, index.scope)):
        if path and not any(d.path == path for d in members) and any(d.leaf == lookup for d in found.get(path, ())):
            return SourceContext(revision, (), ""), f"o nome {name} não corresponde à definição em {_shown(path)}"
        defined = members
        name = members[0].name
    if declared and not defined and not _declaration(search.files, name):
        return None
    here = [d for d in defined if d.path == path]
    if path and declared and explain == "function" and len(here) != 1:
        return None  # A plain subject needs one exact definition in the cited file.
    if path and not here:
        only = _files_using(index, name, only=path)
        if only is None or not only.files:
            return None
        search = _Search(only.files, only.partial or search.partial)
        defined = [d for d in defined if d.path in search.files]
    targets = here or defined
    if len(targets) > _MAX_HOMONYMS:
        targets = []
    alternatives = []
    specific = explain == "function" and len(here) == 1 and here[0].path.casefold().endswith(".py")
    if (tests or specific) and targets:
        alternatives = [d for d in definitions if d.leaf == lookup and d not in targets and d.path.casefold().endswith(".py")]
        if len(alternatives) > _MAX_HOMONYMS:
            alternatives = []
    sites, complete = _sites(index, search.files, found, name, targets, deadline, alternatives,
                             with_direct_imports=explain == "function" and not tests, prefer_tests=tests)
    if not sites and not targets:
        return None
    through = None
    if tests:
        through = indirect_tests.reach(index, name, sites, found, deadline)
        sites = [site for site in sites if _is_test(site.definition.path)]
    # The whole file decides, as for any other source: one with a possible secret gives no line.
    indirect = [*through.steps, *(site for _, site in through.tests)] if through else []
    used = {site.definition.path: site.source for site in (*sites, *indirect)} | {d.path: search.files[d.path] for d in targets}
    files, withheld = _without_secrets(used)
    context = SourceContext(revision, (), "")
    if targets := [d for d in targets if d.path in files]:
        first, *others = targets
        context = _definition_alone(revision, first, files[first.path], budget // 3) or context
        rest = [(d, _definition_rows(files[d.path], d, _HOMONYM_LINES), files[d.path]) for d in others]
        context = _with_companions(context, rest, budget // 2)
    elif declaration := _declaration(files, name):
        context = _with_companions(context, [declaration], budget, f"declaração de {name}")
    places = [site for site in sites if site.definition.path in files][:_MAX_SENT]
    context = _with_companions(context, [(site.definition, site.rows, site.source) for site in places], budget, f"usos de {name}")
    if indirect:
        route = _shared_steps(indirect) if defer_notes and not sites else ()
        indirect = _available_paths(indirect, files, route)
        role = f"caminho até os testes de {name}"
        context = _initial_paths(context, indirect, role, budget, route)
    # Spend only the remaining space on a simultaneous request about the cited file or calculation.
    if explain and not tests and len(here) == 1 and targets == here and time.monotonic() < deadline:
        source = files[path]
        rows = {}
        if explain == "file" and len(source) <= budget:
            rows = dict(enumerate(physical_lines(source), 1))
        elif explain == "function" and path.casefold().endswith(".py") and name.isidentifier() and not here[0].owner:
            rows = compared_function_rows(source, (name,))
        if rows:
            context = _with_companions(context, [(here[0], rows, source)], budget)
        # A plain import is useful only with an included call. Never displace a caller or setup to fit it.
        sent = dict(context.lines_by_path)
        imports, owners = [], {}
        for site in places:
            definition, evidence = site.definition, site.rows
            if not isinstance(evidence, question_focus.CallSite) or site.lines.isdisjoint(sent.get(definition.path) or ()):
                continue
            if evidence.direct_imports:
                imports.append((definition, dict(evidence.direct_imports), site.source))
            if evidence.owner_header:
                line, text = evidence.owner_header
                owners.setdefault((definition.path, line), (definition, {line: text}, site.source))
        # Restore the class name only after all calls, dependencies and import bindings fit.
        if imports or owners:
            context = _with_companions(context, [*imports, *owners.values()], budget)
    absent = ""
    if not defined:
        with suppress(ValueError):
            absent = _oversized_note(index, [name])
    partial = search.partial or not complete
    fixed = chat_context.partial_scope(revision.scope), absent, withheld
    direct = [site.for_notes() for site in sites]
    if through:
        through = through._replace(steps=[], tests=[(caller, site.for_notes()) for caller, site in through.tests])

    def describe(selected, limit=None):
        if tests and not direct:
            first = (f"nenhum teste do escopo chama diretamente{' (busca parcial)' if partial else ''}: {name}",)
        else:
            first = _notes(selected, name, direct, partial)
        prefix = "\n".join(filter(None, (*first, *fixed)))
        if not through or not through.tests:
            return prefix
        remaining = limit
        if prefix and limit is not None:
            remaining -= len(prefix.encode("utf-8")) + 1  # newline
        via = indirect_tests.note(name, through, dict(selected.lines_by_path), limit=remaining)
        return "\n".join(filter(None, (prefix, via)))

    if defer_notes and indirect and not direct:
        target = (targets[0], files[targets[0].path]) if len(targets) == len(here or defined) == 1 else None
        context = _fill_paths(context, indirect, role, total, describe, target, route)
        if (target and target[0].path in context.paths and through.complete and not partial
                and not any(fixed) and not context.notes
                and sum(bool(site.via) for site in indirect) == len(through.tests)):
            count = len(through.tests)
            summary = f"{name}: sem testes diretos, {count}/{count} caminhos indiretos"
            if full := _complete_paths(context, indirect, role, total, summary, target[0], bool(route) and count > 1):
                confirmed = full.lines_by_path

                def notice(selected, limit=None):
                    # A reduced follow-up no longer proves the full count.
                    return summary if selected.lines_by_path == confirmed else describe(selected, limit=limit)

                return full, notice
    return context, describe if defer_notes else describe(context)


def _is_test(path):
    return is_test_path(path) or _TEST_FILE.search(path) is not None


def _declaration(files, name):
    """A class or a constant with exactly this name: (definition, its line, source), or None."""
    pattern = re.compile(rf"^[ \t]*(?:(?:export|default|public|private|protected|static|final|abstract|pub)[ \t]+)*"
                         rf"(?:(?:class|interface|enum|struct|trait|type|record|const|static|let|var)[ \t]+)?"
                         rf"{re.escape(scope_lookup.split(name)[1])}\b[ \t]*(?:[:=({{<]|$)", re.MULTILINE)
    for path, source in files.items():
        if match := pattern.search(source):
            line = source.count("\n", 0, match.end()) + 1
            lines = physical_lines(source)
            if line <= len(lines):
                return question_focus.Definition(path, name, "", name, line, line, line), {line: lines[line - 1]}, source
    return None


def loose_note(sites):
    """The places among the sent ones whose target is only a matching name."""
    if not (places := [f"{_shown(site.definition.path)}:{min(site.lines)}" for site in sites if not site.proven]):
        return ()
    more = f" e mais {len(places) - _LISTED}" if len(places) > _LISTED else ""
    return (f"usos achados só pelo nome, sem prova do destino: {', '.join(places[:_LISTED])}{more}",)


def _notes(context, name, sites, partial):
    """What the model and the person should know about the search: what stayed out and what is not proven."""
    sent = dict(context.lines_by_path)

    def shown(site):
        rows = sent.get(site.definition.path, ())
        if rows is None or (site.proven and not site.lines.isdisjoint(rows)):
            return site
        if not site.proven and (lines := site.lines.intersection(rows)):
            return site._replace(lines=lines)
        return None

    limits = " (busca parcial)" if partial else ""
    if not sites:
        return (f"nenhum uso encontrado no escopo{limits}: {name}",)
    fitting = [visible for site in sites if (visible := shown(site))]
    notes = []
    if len(fitting) < len(sites) or limits:
        notes.append(f"{len(fitting)} de {len(sites)} lugares que usam o nome estão nas fontes{limits}: {name}")
    return (*notes, *loose_note(fitting))
