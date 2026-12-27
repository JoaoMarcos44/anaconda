"""Numbered, local choices shared by the line reader and the interactive prompt."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .commands import numbered_choice


@dataclass(frozen=True)
class Picker:
    kind: Literal["model", "effort-model", "effort", "skill"]
    title: str
    guide: str
    values: tuple[str, ...]
    hints: tuple[str, ...]
    current: str | None
    model: str = ""  # provisional until a level is chosen
    effort: str = ""
    defaults: tuple[str | None, ...] = ()
    windows: tuple[tuple[str, str], ...] = ()

    def command(self, line: str) -> str | None:
        """Make a menu answer a repeatable local command, even on a failed selection."""
        if not line or line.startswith(("/", "-")):
            return None
        if self.kind == "model":
            first = line.split(maxsplit=1)[0]
            return f"/model {line}" if first.isdecimal() or first in self.values else None
        if self.kind == "skill":
            return f"/skill {line}"
        if self.kind == "effort-model":
            return f"/effort {line}"
        if line.casefold() == "back":
            return "/effort"
        level = numbered_choice(self.values, line) if line.isdecimal() else line
        return f"/effort {self.model} {level or line}"
