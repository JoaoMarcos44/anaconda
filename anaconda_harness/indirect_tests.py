"""Tests that reach a function through the functions that call it, for "which tests cover total()?".

A function with no test of its own is often covered by the test of its caller. The way up is short and bounded, and each
Python step needs a resolved call. Other languages can also use a name that the scope defines only once.
"""
from __future__ import annotations

import time
from itertools import groupby
from typing import NamedTuple

from . import question_focus
from .context_callers import _named, _shown
from .languages import SCRIPT_SUFFIXES

_MAX_CALLERS = 8
_MAX_DEPTH = 3
_LISTED = 8


class _Reach(NamedTuple):
    steps: list  # the sites on the way: each one calls the previous function
    tests: list  # (name of the function that the test calls, site)
    complete: bool


def _trusted(site, unique):
    """A fixture, a local binding or an external import can hide even a unique Python name."""
    path = site.definition.path.casefold()
    if path.endswith(".py"):
        return site.proven
    return unique or (site.proven and path.endswith(tuple(SCRIPT_SUFFIXES)))


def _callers(sites):
    """The distinct production functions among already resolved sites."""
    from . import usage_context
    seen, chosen = set(), []
    for site in sites:
        definition = site.definition
        if not definition.leaf or usage_context._is_test(definition.path) or definition in seen:
            continue
        seen.add(definition)
        chosen.append(site)
    return chosen


def reach(index, name, sites, found, deadline) -> _Reach:
    """Follow the callers of `name` up to the tests."""
    from . import usage_context  # it uses this module
    steps, tests, complete = [], [], True
    alone = len(_named([d for items in found.values() for d in items], name, exact=True)) == 1
    waiting = [(site,) for site in _callers(site for site in sites if _trusted(site, alone))]
    known = {way[-1].definition for way in waiting}
    # An unresolved Python mention is useful as a warning, but must not
    # suppress a confirmed indirect call from the same test function.
    direct = {site.definition for site in sites if usage_context._is_test(site.definition.path)
              and (site.proven or not site.definition.path.casefold().endswith(".py"))}
    followed = 0
    while waiting:
        way = waiting.pop(0)
        if followed >= _MAX_CALLERS or time.monotonic() >= deadline:
            return _Reach(steps, tests, False)
        followed += 1
        caller = way[-1].definition
        search = usage_context._files_using(index, caller.name, prefer_tests=True, anchor=caller.path)
        if search is None:
            complete = False
            continue
        here = {}
        for path, source in search.files.items():
            if time.monotonic() >= deadline:
                return _Reach(steps, tests, False)
            here[path] = question_focus.definitions(path, source)
        same = _named([d for items in here.values() for d in items], caller.leaf, exact=True)
        targets = [d for d in same if d.path == caller.path and d.name == caller.name]
        uses, whole = usage_context._sites(index, search.files, here, caller.name, targets, deadline, prefer_tests=True)
        complete = complete and whole and not search.partial
        trusted = [site for site in uses if _trusted(site, len(same) == 1)]
        reached = [site for site in trusted if usage_context._is_test(site.definition.path) and site.definition not in direct]
        if reached:
            steps.extend(step for step in way if step not in steps)
            route = tuple((step.definition.path, step.lines) for step in way)
            tests.extend((caller.name, site._replace(via=route)) for site in reached)
            direct.update(site.definition for site in reached)
        above = [site for site in _callers(trusted) if site.definition not in known]
        if above and len(way) >= _MAX_DEPTH:
            complete = False
            continue
        known.update(site.definition for site in above)
        waiting.extend((*way, site) for site in above)
    return _Reach(steps, tests, complete)


def _locations(places, labels):
    """Keep the original order. Two redacted paths must still form separate groups."""
    parts = []
    for (path, caller), calls in groupby(places, key=lambda entry: entry[:2]):
        lines = ",".join(str(row) for _, _, row in calls)
        parts.append(f"{labels[path]}:{lines} ({labels[caller]})")
    return ", ".join(parts)


def note(name: str, found: _Reach, sent=None, *, limit=None) -> str:
    """Cite only visible paths. Drop optional labels before they displace the calls they describe."""
    if not found.tests:
        return ""

    if sent is not None:
        # Several hundred tests can share the same intermediate calls.
        sent = {path: None if rows is None else frozenset(rows) for path, rows in sent.items()}

    def visible(path, lines):
        rows = sent.get(path, ()) if sent is not None else None
        return lines if rows is None else lines.intersection(rows)

    places, labels = [], {}
    count = 0
    for caller, site in found.tests:
        path = site.definition.path
        lines = visible(path, site.lines)
        if not lines or (sent is not None and not all(visible(p, calls) for p, calls in site.via)):
            continue
        count += 1
        if count <= _LISTED:
            places.append((path, caller, min(lines)))
            for value in (path, caller):
                if value not in labels:
                    labels[value] = _shown(value)

    limits = "" if found.complete else " (busca parcial)"
    total = len(found.tests)
    summary = f"caminhos indiretos para {name} nas fontes ({count}/{total}){limits}"
    while places:  # At most _LISTED attempts, each one keeping full file names.
        more = f" e mais {count - len(places)}" if count > len(places) else ""
        listed = _locations(places, labels) + more
        if count < total:
            text = f"{summary} · {listed}"
        elif found.complete:
            text = f"testes que chegam a {name} por quem a chama: {listed}"
        else:
            text = f"testes indiretos de {name} (busca parcial): {listed}"
        if limit is None or len(text.encode("utf-8")) <= limit:
            return text
        places.pop()
    return summary
