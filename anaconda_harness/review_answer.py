"""Read the report of a review, and put each quote at its line in the commit.

A model counts lines badly and sometimes wraps the JSON in Markdown. Both used to lose a whole review that was already paid for.
The strict check of ``repository_actions.verify`` still runs on the result: a quote that is not in the commit refuses the report.
"""
from __future__ import annotations

import json

from . import lazy_re as re, prompt_privacy
from .i18n import tr
from .python_bindings import physical_lines
from .review import unique_object

_MAX_FINDINGS, _MAX_LIMITATIONS, _MAX_ITEMS, _MAX_TEXT, _MAX_SHORT = 32, 16, 8, 4000, 2000


def check_privacy(answer: dict) -> None:
    """Inspect the exact fields of a verified answer before it becomes a local report."""
    blocked = "A verificação de privacidade bloqueou o relatório."
    if prompt_privacy.sensitive(answer["summary"]) or any(map(prompt_privacy.sensitive, answer["limitations"])):
        raise ValueError(blocked)
    for item in answer["findings"]:
        details = (item["observation"], item["recommendation"], item.get("cause"), item.get("impact"),
                   *item.get("preconditions", ()))
        if any(prompt_privacy.sensitive(text) for text in details if text):
            raise ValueError(blocked)
        for citation in (item, *item.get("references", ())):
            if prompt_privacy.sensitive(citation["path"]) or prompt_privacy.sensitive_literal(citation["quote"]):
                raise ValueError(blocked)


def strictly_parsed(text: str) -> dict:
    return json.loads(text, object_pairs_hook=unique_object)


def parsed(text: str) -> dict:
    """The JSON object of an answer, also with a Markdown fence or a sentence around it."""
    try:
        return strictly_parsed(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if not 0 <= start < end or (start == 0 and end == len(text) - 1):
            raise
        return strictly_parsed(text[start:end + 1])


def _cut(value, limit: int):
    """A text that is only too long loses its end. The strict check explains any other problem."""
    return value[:limit - 1] + "…" if isinstance(value, str) and len(value) > limit else value


def _filled(values, limit: int, count: int):
    return [_cut(value, limit) for value in values if value != ""][:count] if isinstance(values, list) else values


def _path(value, files) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    path = value.replace("\\", "/").removeprefix("./")
    if value in files or path in files:
        return value if value in files else path
    ends = [name for name in files if name.endswith("/" + path)]
    return ends[0] if len(ends) == 1 else None


def _squeezed(text: str) -> str:
    return " ".join(text.split())


def _place(item: dict, files: dict[str, str]) -> tuple[str, int, str] | None:
    """Where the quote is in the commit. The text of the quote decides, and the line number only chooses between equal lines."""
    path, line, quote = _path(item.get("path"), files), item.get("line"), item.get("quote")
    if path is None or type(line) is not int or not isinstance(quote, str) or len(quote) > _MAX_TEXT:
        return None
    quote = next((part for part in quote.splitlines() if part.strip()), "")
    if not quote or len(quote) > _MAX_SHORT or "\0" in quote:
        return None
    lines = physical_lines(files[path])
    if 1 <= line <= len(lines) and quote in lines[line - 1]:
        return path, line, quote
    found = {number: quote for number, text in enumerate(lines, 1) if quote in text}
    if not found and (wanted := _squeezed(quote)):  # the model changed only the spaces, so the quote becomes the line of the commit
        found = {number: text.strip() for number, text in enumerate(lines, 1) if wanted in _squeezed(text) and len(text) <= _MAX_SHORT}
    if len(found) > 1 and len(re.findall(r"\w", quote)) < 2:
        return None  # a loose bracket is everywhere
    nearest = sorted(found, key=lambda number: abs(number - line))[:2]
    if not nearest or len(nearest) == 2 and abs(nearest[0] - line) == abs(nearest[1] - line):
        return None
    return path, nearest[0], found[nearest[0]]


def _finding(item, files: dict[str, str]) -> tuple[object, int]:
    """The observation with its quotes in place, and how many line numbers changed. What is not in the commit stays as it came, and is refused."""
    if not isinstance(item, dict) or (place := _place(item, files)) is None:
        return item, 0
    moved, seen, references = int(place[1] != item["line"]), {place}, item.get("references")
    if isinstance(references, list):
        kept = []
        for reference in references[:3 * _MAX_ITEMS]:
            where = _place(reference, files) if isinstance(reference, dict) else None
            if where is None:
                kept.append(reference)
            elif where not in seen:
                seen.add(where)
                moved += where[1] != reference["line"]
                kept.append({**reference, "path": where[0], "line": where[1], "quote": where[2]})
        references = kept[:_MAX_ITEMS]
    changes = {"path": place[0], "line": place[1], "quote": place[2], "references": references, "preconditions": _filled(item.get("preconditions"), _MAX_SHORT, _MAX_ITEMS),
               **{name: _cut(item.get(name), _MAX_TEXT) or None for name in ("cause", "impact")}, **{name: _cut(item.get(name), _MAX_TEXT) for name in ("observation", "recommendation")}}
    return {**item, **{name: value for name, value in changes.items() if name in item}}, moved


def settled(answer, files: dict[str, str]):
    """The answer with each quote at its line in the commit. The limitations say how many line numbers changed."""
    if not isinstance(answer, dict) or not isinstance(answer.get("findings"), list) or not isinstance(answer.get("limitations"), list):
        return answer  # the strict check explains it
    results = [_finding(item, files) for item in answer["findings"][:_MAX_FINDINGS]]
    moved = sum(changes for _, changes in results)
    notes = [tr("ANACONDA corrected the line number of 1 quote from its text." if moved == 1 else f"ANACONDA corrected the line numbers of {moved} quotes from their text.")] if moved else []
    return {**answer, "summary": _cut(answer.get("summary"), _MAX_TEXT), "findings": [item for item, _ in results],
            "limitations": [*_filled(answer["limitations"], _MAX_SHORT, _MAX_LIMITATIONS - len(notes)), *notes]}
