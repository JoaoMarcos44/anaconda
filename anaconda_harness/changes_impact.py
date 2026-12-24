"""Add who uses what a commit changed, when the question asks whether the change breaks or affects anything."""
from __future__ import annotations

import re
import time
from dataclasses import replace

from . import chat_context, question_focus, snapshot as snapshots, usage_context
from .context_callers import _with_companions, _without_secrets
from .engineering_context import is_test_path
from .partial_sources import _attach_citations
from .question_focus import enclosing
from .question_usage import _folded

_ASKS = re.compile(r"\b(?:quebr\w*|break\w*|broke\w*|afet\w*|affect\w*|afect\w*|impact\w*|regress\w*|riscos?|risks?|riesgos?|segur[ao]\w*|"
                   r"safe\w*|quem\s+(?:usa|chama)|who\s+(?:uses|calls)|cass\w*|kaputt|consequenci\w*|consequences?|efeitos?|side\s+effects?)\b")
_MAX_NAMES = 6
_NOTE_BYTES = 400


def asks_impact(question: str) -> bool:
    return _ASKS.search(_folded(question)) is not None


def _changed_names(files):
    """[(name, path of its definition or "" when it is gone)], production code first."""
    found = {}
    for item in sorted(files, key=lambda item: is_test_path(item.path)):
        if is_test_path(item.path):
            break
        before = {d.name for d in question_focus.definitions(item.path, item.before)} if item.before else set()
        now = {d.name for d in item.found}
        for name in sorted(before - now):
            found.setdefault(name, "")
        for piece in item.pieces:
            for line in range(piece.at, piece.at + max(1, piece.added)):
                if (home := enclosing(item.found, line)) and home.name in before:  # nobody used a new one before
                    found[home.name] = item.path
    # A name that is gone and still used is the likeliest break.
    return sorted(found.items(), key=lambda pair: pair[1] != "")[:_MAX_NAMES]


def with_uses(context, revision, files, budget):
    """The context with the places outside the changed files that use the changed names, within the budget."""
    try:
        names = _changed_names(files)
        index = snapshots.inventory(revision.location, revision.scope, permits=revision.policy.includes)
        if not names or index.commit != revision.commit:
            return context
        deadline = time.monotonic() + chat_context._INFERENCE_SECONDS
        changed, places, partial = {item.path for item in files}, {}, False
        for name, path in names:
            if (search := usage_context.outside_uses(index, name, path, changed, deadline)) is None:
                partial = True
                continue
            places[name, path], incomplete = search
            partial |= incomplete
    except Exception:  # noqa: BLE001 - a refinement over untrusted text: the changes alone still answer
        return context
    sources = {site.definition.path: site.source for sites in places.values() for site in sites}
    allowed, withheld = _without_secrets(sources)
    result, used, gone, unused, loose = context, [], [], [], []
    for (name, path), sites in places.items():
        sites = [site for site in sites if site.definition.path in allowed]
        if not sites:
            unused.append(name)
            continue
        result = _with_companions(result, [(site.definition, site.rows, site.source) for site in sites], budget - _NOTE_BYTES,
                                  f"usos de {name}")
        sent = dict(result.lines_by_path)
        shown = [site for site in sites if not site.lines.isdisjoint(sent.get(site.definition.path) or ())]
        (used if path else gone).append(f"{name} {len(shown)}/{len(sites)}")
        loose += shown if path else []
    limits = " (busca parcial)" if partial else ""
    notes = [f"{label}{limits}: {', '.join(items)}" for label, items in (
        ("nomes removidos e ainda usados fora dos arquivos mudados, lugares nas fontes", gone),
        ("lugares nas fontes que usam o que mudou, fora dos arquivos mudados", used),
        ("nenhum uso encontrado fora dos arquivos mudados", unused)) if items]
    notes += [*usage_context.loose_note(loose), *([withheld] if withheld else [])]
    noted = _attach_citations(result, "\n".join(notes), "", ()) if notes else result
    return replace(noted, notes=(*context.notes, *notes)) if noted.size_bytes <= budget else context
