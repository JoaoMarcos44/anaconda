"""Numbered, local choices shared by the line reader and the interactive prompt."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .commands import effort_model_ref, numbered_choice, parse_command


@dataclass(frozen=True)
class Picker:
    kind: Literal["model", "effort-model", "effort", "skill"]
    title: str
    guide: str
    values: tuple[str, ...]
    hints: tuple[str, ...]  # Localized once when the menu opens.
    current: str | None
    model: str = ""  # provisional until a level is chosen
    effort: str = ""
    defaults: tuple[str | None, ...] = ()
    windows: tuple[tuple[str, str], ...] = ()
    model_levels: tuple[tuple[str, ...], ...] = ()
    summaries: tuple[str, ...] = ()  # Short descriptions for a narrower list.

    @property
    def action(self) -> tuple[str, str] | None:
        """An extra command offered by Tab, separate from numbered choices."""
        if self.kind == "skill":
            return "off", "Clear focus"
        if self.kind == "effort":
            return "back", "Back to models"
        return None

    @property
    def pending_model(self) -> str | None:
        """Highlight the last unconfirmed model when returning from its effort list."""
        if self.kind == "effort-model" and self.model != self.current and self.model in self.values:
            return self.model
        return None

    def matches(self, text: str) -> tuple[str, ...]:
        """Resolve a visible number or exact name before matching a typed prefix."""
        if not text:
            return ()
        if text.isdecimal():
            choice = numbered_choice(self.values, text)
            return (choice,) if choice else ()
        prefix = text.casefold()
        matches = tuple(value for value in self.values if value.casefold().startswith(prefix))
        for value in matches:
            if value.casefold() == prefix:
                return (value,)
        return matches

    def paired_levels(self, model: str, prefix: str = "") -> tuple[str, ...]:
        """Use the same model and level matches for navigation, preview and confirmation."""
        names = self.matches(model)
        if not self.model_levels or len(names) != 1:
            return ()
        levels = self.model_levels[self.values.index(names[0])]
        prefix = prefix.casefold()
        return tuple(level for level in levels if level.startswith(prefix))

    def preview(self, text: str) -> tuple[tuple[str, ...], tuple[str, ...] | None]:
        """Return matching rows and, when a level was typed, its matching choices."""
        text = text.strip()
        if not self.model_levels or not text:
            return self.matches(text), None
        first, *rest = text.split(maxsplit=1)
        names = self.matches(first)
        if rest:
            return names, self.paired_levels(first, rest[0])
        if self.kind == "effort-model" and not names and self.current in self.values:
            from .codex_models import EFFORTS

            # A bare /effort level applies to the current model, even after going back.
            if first.casefold() in ("auto", *EFFORTS):
                return (self.current,), self.paired_levels(self.current, first)
        return names, None

    def accepts(self, text: str) -> bool:
        """A question can follow /models, even if its opening word matches a model."""
        text = text.strip()
        if text.startswith(("/", "-")):
            return False
        if not text:
            return True
        first, *rest = text.split(maxsplit=1)
        if first.casefold() in {"model", "effort"} and parse_command(text) is not None:
            return False  # The console will execute the shortcut, not the highlighted row.
        if self.kind != "model" or first.isdecimal():
            return True
        if rest and (text.endswith("?") or (" " in rest[0] and not effort_model_ref(first))):
            return False
        return bool(self.matches(first)) or effort_model_ref(first)

    def command(self, line: str) -> str | None:
        """Make a menu answer a repeatable local command, even on a failed selection."""
        if not line or not self.accepts(line):
            return None
        first, *rest = line.split(maxsplit=1)
        matches = self.matches(first)
        levels = self.paired_levels(first, rest[0]) if rest and self.model_levels else ()
        if len(matches) > 1 or len(levels) > 1:
            raise ValueError("Several options match. Use Tab or the arrow keys to choose one.")
        if matches:
            name = first if first.isdecimal() else matches[0]
            line = " ".join((name, *(levels or rest)))
        if self.kind == "model":
            if matches or first.isdecimal():
                return f"/model {line}"
            raise ValueError("Choose a listed model with /effort, or use /model ID for a custom model.")
        if self.kind == "skill":
            return f"/skill {line}"
        if self.kind == "effort-model":
            return f"/effort {line}"
        if line.casefold() == "back":
            return "/effort"
        level = numbered_choice(self.values, line) if line.isdecimal() else line
        return f"/effort {self.model} {level or line}"
