"""Render compact, ordered findings with localized severity and short IDs in rich mode. JSON, Markdown
and plain output use separate renderers."""
from __future__ import annotations

import re
import unicodedata

from . import theme
from .display import safe_text as _safe
from .i18n import language, tr, word
from .privacy import display_path
from .static_rules import BY_ID
from .theme import Field, Line, Spans, Title

NEXT = "Use /status ID to see the details of a finding, or type “fix ID” to request the patch."
LISTED = 15  # Findings per list in the console.
REPORTED = 10  # Detailed findings in rich /relatorio output.
_TITLE_CELLS = 60
_ORDER = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
# Severity maps to the finding label, singular and plural counts, and tone.
_SEVERITY = {"CRITICAL": ("crítica", "crítico", "críticos", "error"), "HIGH": ("alta", "alto", "altos", "error"),
             "MEDIUM": ("média", "médio", "médios", "warn"), "LOW": ("baixa", "baixo", "baixos", "muted")}
STATES = {"HYPOTHESIS": "hipótese", "UNDER_REVIEW": "em revisão", "SUPPORTED": "sustentado",
          "REJECTED": "rejeitado", "HUMAN_VERIFIED": "verificado por humano", "REPORTED": "reportado",
          "PATCHED": "corrigido"}
_ENGLISH_STATES = {name: name.replace("_", " ").casefold() for name in STATES} | {"HUMAN_VERIFIED": "verified by a person"}
_ENGLISH_SEVERITY = {name: name.casefold() for name in _SEVERITY}


def _key(value) -> str:
    return value.upper() if isinstance(value, str) else ""


def severity(value) -> tuple[str, str]:
    """``("média", "warn")``; ``("—", "muted")`` when the finding has none."""
    entry = _SEVERITY.get(_key(value))
    if not entry:
        return "—", "muted"
    return (_ENGLISH_SEVERITY[_key(value)] if language() == "en" else entry[0]), entry[3]


def state(value) -> str:
    return (_ENGLISH_STATES if language() == "en" else STATES).get(value, _safe(value))


def _plain_words(text: str) -> str:
    """``Em revisão``, ``EM_REVISAO`` and ``em-revisao`` all become ``em revisao``."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.split(r"[\s_-]+", bare.casefold())).strip()


_TYPED_STATES = {_plain_words(name): canonical for canonical, name in STATES.items()}
_TYPED_STATES.update({_plain_words(text): canonical for canonical, name in _ENGLISH_STATES.items()
                      for text in (canonical, name)})


def typed_state(text: str) -> str | None:
    """The canonical state for what a person typed (Portuguese or canonical, any case, accents optional)."""
    return _TYPED_STATES.get(_plain_words(text))


def state_word(value) -> str:
    """The state as one word to type: ``em-revisao`` or ``under-review``."""
    return _plain_words(state(value)).replace(" ", "-")


def natural(path) -> tuple:
    """Order paths as people do: ``m2`` before ``m10``."""
    return _natural(path)


def _natural(path) -> tuple:
    return tuple(int(part) if index % 2 else part.casefold()
                 for index, part in enumerate(re.split(r"(\d+)", str(path))))


def ordered(findings) -> list:
    """By severity (highest first), then path in natural order (a2 before a10), then line."""
    rank = {name: index for index, name in enumerate(_ORDER)}
    return sorted(findings, key=lambda f: (rank.get(_key(f.get("severity")), len(_ORDER)), _natural(f.get("path", "")),
                                           f.get("line") if isinstance(f.get("line"), int) else 0))


def short_id(finding_id) -> str:
    text = str(finding_id)
    return text[len("finding_"):][:8] if text.startswith("finding_") else text[:8]


def where(finding) -> str:
    return f"{_safe(display_path(str(finding.get('path'))))}:{_safe(finding.get('line'))}"


def _counted(name: str, number: int) -> str:
    return _ENGLISH_SEVERITY[name] if language() == "en" else _SEVERITY[name][1 if number == 1 else 2]


def counts(findings) -> str:
    """``22 · 2 médios · 20 baixos`` (only the severities present)."""
    parts = [str(len(findings))]
    for name in _ORDER:
        number = sum(1 for f in findings if _key(f.get("severity")) == name)
        if number:
            parts.append(f"{number} {_counted(name, number)}")
    return " · ".join(parts)


def count_spans(findings) -> tuple:
    """The same text as :func:`counts`, each severity in its tone."""
    dot = theme.glyph("dot", theme.mode())
    parts = [("", str(len(findings)))]
    for name in _ORDER:
        number = sum(1 for f in findings if _key(f.get("severity")) == name)
        if number:
            parts += [("muted", f" {dot} "), (_SEVERITY[name][3], f"{number} {_counted(name, number)}")]
    return tuple(parts)


def headline(finding) -> str:
    """The rule name, else the observation cut to a short title."""
    rule = BY_ID.get(finding.get("rule_id"))
    if rule is not None:
        return tr(rule.name)
    text = _safe(finding.get("observation", ""))
    if theme.cells(text) <= _TITLE_CELLS:
        return text
    ellipsis = theme.glyph("ellipsis", theme.mode())
    head, _ = theme._split_cells(text, _TITLE_CELLS - theme.cells(ellipsis))
    return head.rstrip() + ellipsis


def _columns(findings) -> tuple[int, int]:
    return (max((theme.cells(severity(f.get("severity"))[0]) for f in findings), default=0),
            max((theme.cells(_safe(f.get("rule_id") or "")) for f in findings), default=0))


def row(finding, sev_width: int, rule_width: int, *, with_id: bool = True, with_title: bool = True,
        states: dict | None = None) -> Spans:
    """``  a1b2c3d4  média  ANA101  app/a.py:4  Valor padrão mutável`` (the ID never splits: it is one word)."""
    label, tone = severity(finding.get("severity"))
    parts = [("", "  ")]
    if with_id:
        parts.append(("muted", short_id(finding.get("finding_id")) + "  "))
    parts.append((tone, label + " " * (sev_width - theme.cells(label)) + "  "))
    if rule_width:
        rule = _safe(finding.get("rule_id") or "")
        parts.append(("warn", rule + " " * (rule_width - theme.cells(rule)) + "  "))
    parts.append(("accent", where(finding)))
    if with_title:
        parts.append(("", "  " + headline(finding)))
    current = (states or {}).get(finding.get("finding_id"))
    if current and current != "HYPOTHESIS":
        parts.append(("muted", f" {theme.glyph('dot', theme.mode())} {state(current)}"))
    return Spans(tuple(parts), hang=12 if with_id else 4)


def _more(findings, limit: int | None, where: str | None) -> list:
    if limit is None or len(findings) <= limit or not where:
        return []
    remaining = len(findings) - limit
    label = word("achado" if remaining == 1 else "achados")
    return [Line(f"  … e mais {remaining} {label} — {where}", "muted")]


def finding_list(findings, *, states: dict | None = None, limit: int | None = LISTED, where: str | None = None) -> list:
    """Rows sorted and cut at ``limit`` (None: every finding); ``where`` says where the rest is."""
    shown = ordered(findings)[:limit]
    sev_width, rule_width = _columns(shown)
    blocks = [row(finding, sev_width, rule_width, states=states) for finding in shown]
    return blocks + _more(findings, limit, where)


def finding_text(finding, key: str) -> str:
    """Only a built-in rule's own text comes from the UI catalogue."""
    value = finding[key]
    rule = BY_ID.get(finding.get("rule_id"))
    if rule and value == getattr(rule, key):
        return tr(_safe(value))
    return _safe(value)


def reasons(finding) -> list:
    """What the review says about a finding besides the observation: the line, the cause, the impact and what to do."""
    blocks = []
    for label, key in (("Citação", "quote"), ("Causa", "cause"), ("Impacto", "impact"), ("Condições", "preconditions"), ("Recomendação", "recommendation")):
        value = finding.get(key)
        text = "; ".join(map(str, value)) if isinstance(value, list) else value if isinstance(value, str) else ""
        if text.strip():
            shown = finding_text(finding, key).strip() if key == "recommendation" else _safe(text.strip())
            blocks.append(Field(label, shown, data=True))
    return blocks


def _reference_row(ref):
    text = where(ref) + "  " + _safe(ref["quote"].strip())
    return Spans((("", "      "), ("muted", text)), hang=6, data=True)


def detailed_list(findings, *, limit: int = REPORTED, where: str | None = None) -> list:
    """Rich /relatorio: each row, then its quote (muted) and recommendation, a blank line between."""
    shown = ordered(findings)[:limit]
    sev_width, rule_width = _columns(shown)
    blocks = []
    for number, finding in enumerate(shown):
        if number:
            blocks.append(Line(""))
        blocks.append(row(finding, sev_width, rule_width))
        if finding.get("quote"):
            blocks.append(Spans((("", "      "), ("muted", _safe(str(finding["quote"]).strip()))), hang=6,
                                data=True))
        blocks.extend(_reference_row(ref) for ref in finding.get("references", ()))
        if finding.get("partial_evidence"):
            blocks.append(Line("      Evidência parcial. Confira o trecho completo no commit.", "warn"))
        for label, key in (("Causa", "cause"), ("Impacto", "impact")):
            if isinstance(value := finding.get(key), str) and value.strip():
                blocks.append(Spans((("", "      "), ("muted", tr(label) + ": "), ("", _safe(value.strip()))), hang=6, data=True))
        if finding.get("recommendation"):
            blocks.append(Spans((("", "      "), ("", finding_text(finding, "recommendation"))), hang=6))
    more = _more(findings, limit, where)
    return blocks + ([Line("")] + more if more else [])


def findings_title(findings) -> Title:
    return Title("Achados", note=counts(findings))
