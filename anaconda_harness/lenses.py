"""Select lenses from policy-filtered text and bound their contribution to the review prompt.

Selection uses no disk or network access. Questions requiring runtime evidence remain
textual hypotheses for a human reviewer."""
from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from ._lenses.call_sites import LINE_COST_7B as LINE_COST_7B
from ._lenses.catalog import (
    CODE as CODE, CONFIG as CONFIG, CONFIG_SUFFIXES as CONFIG_SUFFIXES, Item as Item, LANGUAGES as LANGUAGES,
    LINKS as LINKS, Lens, MAX_SUMMARY as MAX_SUMMARY, Neutralizer as Neutralizer, ROLES as ROLES,
    SCOPES as SCOPES, Selection, Signal as Signal, VARIABLE_MARKER as VARIABLE_MARKER, _language, _require,
    validate,
)
from ._lenses.field_types import _seg_types_go as _seg_types_go
from ._lenses.index import TIME_BUDGET_SECONDS, _Exhausted, _Index
from ._lenses.patterns import NEUTRALIZATION_COST as NEUTRALIZATION_COST
from ._lenses.prefilter import _can_match as _can_match, _prefilter as _prefilter, _trie as _trie
from ._lenses.redirects import _redirect_validated as _redirect_validated
from ._lenses.response_fields import _seg_secret as _seg_secret
from ._lenses.scan import (
    MAX_NEUTRALIZATION_ATTEMPTS as MAX_NEUTRALIZATION_ATTEMPTS, WRAPPER_DEPTH as WRAPPER_DEPTH, _findings,
    _recall_7b_sinks as _recall_7b_sinks, _wrappers,
)
from ._lenses.scopes import NEIGHBORHOOD as NEIGHBORHOOD, _Context as _Context
from ._lenses.syntax import (
    MAX_INDENT as MAX_INDENT, MAX_JOIN as MAX_JOIN, MAX_LINE as MAX_LINE, _functions as _functions, _logic,
    _scan_lines, _trim as _trim,
)

FILE = Path(__file__).with_name("lenses.json").resolve()
DEFAULT_FOCUS_BUDGET_BYTES = 8192
INDEX_BUDGET_BYTES = 1200
_CWE = re.compile(r"(?:CWE-)?([1-9][0-9]{0,4})", re.IGNORECASE)
_HEADER = ("Lentes de classe de falha (somente leitura estática do texto fornecido; "
              "cite cada etapa ou registre a lacuna):")
_HEADER_INDEX = ("Índice de lentes (nenhum sinal específico encontrado; consulte só se o texto "
                     "sugerir a família):")


@lru_cache(maxsize=1)
def load() -> tuple[Lens, ...]:
    return validate(json.loads(FILE.read_text(encoding="utf-8")))


def lens(id_or_cwe: str | int) -> Lens:
    """Find a lens by its id or by a covered CWE ("CWE-89", "89" or 89)."""
    all_items = load()
    if isinstance(id_or_cwe, str):
        for item in all_items:
            if item.id == id_or_cwe:
                return item
        number = _CWE.fullmatch(id_or_cwe.strip())
        id_or_cwe = int(number.group(1)) if number else None
    if type(id_or_cwe) is int:
        for item in all_items:
            if id_or_cwe in item.cwes:
                return item
    raise KeyError(f"Lente desconhecida: {id_or_cwe!r}")


def supports(path: str) -> bool:
    """Whether the lenses know the language of a file."""
    return _language(path) is not None


# Bound the selection by work first. The clock is a last resort.
WORK_BUDGET = 1_000_000


def select(texts_by_path: dict[str, str], *, seconds: float = TIME_BUDGET_SECONDS) -> Selection:
    """Select lenses whose sink signals occur in already-authorized, in-memory source text."""
    if not isinstance(texts_by_path, dict) or not all(
            isinstance(c, str) and isinstance(t, str) for c, t in texts_by_path.items()):
        raise ValueError("Informe um dicionário caminho → texto já lido do inventário autorizado.")
    all_items, signals, omitted, files = load(), {}, [], {}
    for path in sorted(texts_by_path):
        language = _language(path)
        if language is None:
            omitted.append(path)
            continue
        files[path] = (language, _scan_lines(language, texts_by_path[path]))
    exhausted = False
    index = _Index(files, time.monotonic() + seconds, WORK_BUDGET)
    for path, (language, lines) in files.items():
        logical = [_logic(lines, i) for i in range(len(lines))]
        for item in all_items:
            try:
                index.spend(0)
                signals.setdefault(item.id, []).extend(_findings(item, language, path, lines, logical, index))
            except _Exhausted:
                exhausted = True
                break
        if exhausted:
            break
    try:
        if exhausted or index.exhausted():
            raise _Exhausted
        _wrappers(files, signals, index)
    except _Exhausted:
        exhausted = True
    selected = tuple(l for l in all_items
                       if (exhausted and files) or any(s.role == "sink" for s in signals.get(l.id, ())))
    return Selection(selected, {l.id: tuple(signals.get(l.id, ())) for l in selected}, tuple(omitted),
                   index=bool(files) and not selected, exhausted=exhausted and bool(files))


def _block(item: Lens) -> str:
    cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
    lines = [f"[{item.id}] {item.title} ({cwes})"]
    lines += [f"- {i.role}: {i.text}" for i in item.checklist]
    lines.append("- Controles esperados: " + "; ".join(item.controls) + ".")
    lines += [f"- Hipótese para verificação humana: {h}" for h in item.human_hypotheses]
    return "\n".join(lines)


def text_index() -> str:
    """Compact index of every lens (title plus one-line checklist) for selections without signals."""
    lines = [_HEADER_INDEX] + [f"[{l.id}] {l.title}: {l.summary}" for l in load()]
    text = "\n".join(lines)
    _require(len(text.encode("utf-8")) <= INDEX_BUDGET_BYTES, "índice acima do orçamento")
    return text


def focus(lenses: Iterable[Lens], *, budget_bytes: int = DEFAULT_FOCUS_BUDGET_BYTES, index: bool = False) -> str:
    """Render lens guidance for case_focus, cutting lower-priority lenses to fit the byte budget.

    With no lens and index=True (Selection.index), return the compact index instead of "".
    """
    ordered = sorted(dict.fromkeys(lenses), key=lambda l: (l.priority, l.id))
    if not ordered:
        return text_index() if index else ""
    blocks = [_block(item) for item in ordered]
    for count in range(len(blocks), -1, -1):
        parts = [_HEADER, *blocks[:count]]
        if count < len(blocks):
            parts.append("Lentes omitidas pelo orçamento: " + ", ".join(l.id for l in ordered[count:]) + ".")
        text = "\n".join(parts)
        if len(text.encode("utf-8")) <= budget_bytes:
            return text
    raise ValueError("Orçamento de bytes insuficiente para o foco das lentes.")
