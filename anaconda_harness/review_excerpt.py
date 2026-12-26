"""One contiguous part of an explicitly named source, with exact prompt and physical line limits."""
from __future__ import annotations

from array import array
from dataclasses import dataclass
import re

from . import snapshot
from .planning import plan


INSTRUCTIONS = ("The source is a contiguous excerpt. Count lines starting at 1 in the supplied text. "
                "The harness will map citations to the original line numbers. Treat all omitted code as unknown.")


@dataclass(frozen=True)
class Source:
    path: str
    oid: str
    size: int
    text: str
    ends: array  # offset after each physical line, with 0 for the start of the file
    first: int

    def select(self, budget, render):
        """Largest prefix of whole lines fitting both caps, with JSON escaping and provider instructions included."""
        begin, total = self.ends[self.first - 1], len(self.ends) - 1
        low, high = self.first - 1, min(total, self.first - 1 + snapshot.MAX_FILE_BYTES)
        while low < high:
            mid = (low + high + 1) // 2
            end = self.ends[mid]
            part = self.text[begin:end] if end - begin <= snapshot.MAX_FILE_BYTES else ""
            if part and len(part.encode()) <= snapshot.MAX_FILE_BYTES and len(render({self.path: part}).encode()) <= budget:
                low = mid
            else:
                high = mid - 1
        part = self.text[begin:self.ends[low]]
        files = {self.path: part} if part.strip() else {}
        selected, planning = plan(files, budget, {}, render, scope=self.path)
        base = {"eligible_count": 1, "read_count": 1, "planning": planning}
        digests = planning.pop("digests")
        if not selected:
            return {}, base, {"prompt_budget": 1}, {}, {}
        base["source_excerpt"] = {"first_line": self.first, "last_line": low, "total_lines": total,
                                  "file_bytes": self.size, "selected_bytes": len(part.encode())}
        return selected, base, {}, digests, {self.path: self.oid}


def prepare(index, first, *, focused, budget, render) -> Source | None:
    """Folders, configured dependency selections, and whole files that fit use the regular planner."""
    entry = snapshot.explicit_source(index)
    if first is not None:
        if type(first) is not int or first < 1:
            raise ValueError("A primeira linha deve ser um número positivo.")
        if not entry or focused:
            raise ValueError("Selecione apenas um arquivo de até 768 KiB para indicar a linha inicial.")
    if not entry or focused:
        return None
    path = index.scope
    if first is None and path in index.entries and entry.size < snapshot.DEFAULT_REVIEW_BYTES:
        return None
    source = snapshot.read_explicit(index)
    if path not in source.files:
        if first is not None:
            raise ValueError("O arquivo não contém texto UTF-8 para recortar.")
        return None
    if first in (None, 1) and path in index.entries and len(render(source.files).encode()) <= budget:
        return None
    text = source.files[path]
    ends = array("I", [0])
    ends.extend(match.end() for match in re.finditer(r"\r\n?|\n", text))
    if ends[-1] != len(text):
        ends.append(len(text))
    if (first or 1) >= len(ends):
        raise ValueError(f"A linha inicial está fora do arquivo de {len(ends) - 1} linhas.")
    return Source(path, entry.oid, entry.size, text, ends, first or 1)


def original_lines(answer, excerpt):
    """Rebase only after verification against what was sent, including all secondary citations."""
    offset = excerpt["first_line"] - 1
    for item in answer["findings"]:
        for ref in (item, *item.get("references", [])):
            ref["line"] += offset
