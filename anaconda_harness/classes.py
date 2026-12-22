"""Look up failure classes (CWE, CAPEC and VRT), resolve lenses and report coverage using the bundled
catalog only."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re

from . import lenses

CATALOG = Path(__file__).with_name("catalog-v1.json").resolve()
SCHEMAS = ("cwe", "capec", "vrt")
BUCKETS_WITH_LENS = ("estatico", "config")
HUMAN_BUCKETS = ("dinamico", "nao_aplicavel")
_NUMBERED = re.compile(r"(CWE|CAPEC)-?([1-9][0-9]{0,5})", re.IGNORECASE)
_VRT = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")


@dataclass(frozen=True)
class Resolution:
    target: str
    lens: lenses.Lens | None
    entry: dict | None
    family: str | None

    @property
    def human(self) -> bool:
        return self.entry is not None and self.entry["bucket"] in HUMAN_BUCKETS


@lru_cache(maxsize=1)
def _entries() -> dict[str, dict]:
    return {e["id"]: e for e in json.loads(CATALOG.read_text(encoding="utf-8"))["entradas"]}


def _families() -> set[str]:
    return {e["familia"] for e in _entries().values() if e["familia"]}


def normalize(class_name: str, schema: str | None = None) -> tuple[str, str]:
    """Return (scheme, catalog id) for 'CWE-89', '89' with scheme 'cwe', 'capec-66' or a dotted VRT id."""
    if not isinstance(class_name, str) or not class_name.strip() or len(class_name) > 256:
        raise ValueError("Informe uma classe CWE-n, CAPEC-n ou um identificador VRT.")
    if schema is not None and schema not in SCHEMAS:
        raise ValueError("Esquema de classe deve ser cwe, capec ou vrt.")
    text = class_name.strip()
    if schema in ("cwe", "capec") and text.isascii() and text.isdecimal():
        text = f"{schema}-{text}"
    numbered = _NUMBERED.fullmatch(text)
    if numbered:
        parsed, ident = numbered.group(1).lower(), f"{numbered.group(1).upper()}-{int(numbered.group(2))}"
    elif _VRT.fullmatch(text.lower()):
        parsed, ident = "vrt", text.lower()
    else:
        raise ValueError(f"Classe fora do catálogo: {text[:80]}")
    entry = _entries().get(ident)
    if entry is None or entry["fonte"] != parsed or (schema is not None and schema != parsed):
        raise ValueError(f"Classe fora do catálogo: {ident[:80]}")
    return parsed, ident


def entry_lens(entry: dict) -> lenses.Lens | None:
    """A CWE listed by a lens uses it; otherwise only static/config entries of a lens family do."""
    if entry["fonte"] == "cwe":
        try:
            return lenses.lens(entry["id"])
        except KeyError:
            pass
    if entry["bucket"] in BUCKETS_WITH_LENS and entry["familia"]:
        try:
            return lenses.lens(entry["familia"])
        except KeyError:
            return None
    return None


def resolver(target: str) -> Resolution:
    """Resolve a lens id/family name or a catalog class to its lens, when one exists."""
    text = target.strip() if isinstance(target, str) else ""
    if text.casefold() in _families():
        family = text.casefold()
        try:
            return Resolution(family, lenses.lens(family), None, family)
        except KeyError:
            return Resolution(family, None, None, family)
    _, ident = normalize(text)
    entry = _entries()[ident]
    return Resolution(ident, entry_lens(entry), entry, entry["familia"] or None)


def coverage() -> list[dict]:
    """Per family: static/config catalog entries that resolve to a lens versus their total."""
    lines = {}
    for entry in _entries().values():
        if not entry["familia"] or entry["bucket"] not in BUCKETS_WITH_LENS:
            continue
        line = lines.setdefault(entry["familia"], {"familia": entry["familia"], "total": 0, "com_lente": 0})
        line["total"] += 1
        line["com_lente"] += entry_lens(entry) is not None
    ids = {l.id for l in lenses.load()}
    return [{**line, "lente": line["familia"] if line["familia"] in ids else None}
            for _, line in sorted(lines.items())]
