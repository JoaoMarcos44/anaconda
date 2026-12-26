"""One contiguous part of an explicitly named source, with exact prompt and physical line limits."""
from __future__ import annotations

from array import array
from bisect import bisect_right
from dataclasses import dataclass
from functools import cached_property
import re

from . import snapshot
from .planning import plan


INSTRUCTIONS = ("The source is a contiguous excerpt. Count lines starting at 1 in the supplied text. "
                "The harness will map citations to the original line numbers. Treat all omitted code as unknown.")


@dataclass(frozen=True)
class Source:
    captured: snapshot.Snapshot
    entry: snapshot.Entry
    first: int

    @property
    def path(self):
        return self.captured.scope

    @property
    def text(self):
        return self.captured.files[self.path]

    @cached_property
    def ends(self):
        """Index physical lines once, and only for a file that needs a range."""
        ends = array("I", [0])
        ends.extend(match.end() for match in re.finditer(r"\r\n?|\n", self.text))
        if ends[-1] != len(self.text):
            ends.append(len(self.text))
        return ends

    def whole_prompt_bytes(self, render):
        """Cost without excerpt instructions, when sending the complete file is an option."""
        if self.first > 1 or self.entry.size > snapshot.MAX_FILE_BYTES:
            return None
        return len(render(self.captured.files).encode())

    def _blocked(self, render, whole_bytes):
        """Explain the first obstacle without moving the requested start or returning any content."""
        end = self.ends[self.first]
        line = self.text[self.ends[self.first - 1]:end]
        match = re.compile(r"\S").search(self.text, end)
        following = bisect_right(self.ends, match.start()) if match else None
        details = {"first_line": self.first, "next_line": following}
        if not line.strip():
            return {**details, "reason": "blank"}
        if len(line.encode()) > snapshot.MAX_FILE_BYTES:
            return {**details, "reason": "line_size"}
        required = len(render({self.path: line}).encode())
        if whole_bytes is not None:
            required = min(required, whole_bytes)
        return {**details, "reason": "prompt_budget", "required_prompt_bytes": required}

    def select(self, budget, render, *, whole_bytes=None):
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
            base["excerpt_blocked"] = self._blocked(render, whole_bytes)
            return {}, base, {"prompt_budget": 1}, {}, {}
        base["source_excerpt"] = {"first_line": self.first, "last_line": low, "total_lines": total,
                                  "file_bytes": self.entry.size, "selected_bytes": len(part.encode())}
        return selected, base, {}, digests, {self.path: self.entry.oid}


def prepare(index, first, *, focused) -> Source | None:
    """Read an explicit source once. Folders and configured dependency selections keep their own limits."""
    entry = snapshot.explicit_source(index)
    if first is not None:
        if type(first) is not int or first < 1:
            raise ValueError("A primeira linha deve ser um número positivo.")
        if not entry or focused:
            raise ValueError("Selecione apenas um arquivo de até 768 KiB para indicar a linha inicial.")
    if not entry or focused:
        return None
    captured = snapshot.read_explicit(index)
    if index.scope not in captured.files:
        if first is not None:
            raise ValueError("O arquivo não contém texto UTF-8 para recortar.")
        return None
    source = Source(captured, entry, first or 1)
    if first is not None and first >= len(source.ends):
        raise ValueError(f"A linha inicial está fora do arquivo de {len(source.ends) - 1} linhas.")
    return source


def original_lines(answer, excerpt):
    """Rebase only after verification against what was sent, including all secondary citations."""
    offset = excerpt["first_line"] - 1
    for item in answer["findings"]:
        for ref in (item, *item.get("references", [])):
            ref["line"] += offset
