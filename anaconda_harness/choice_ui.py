"""Numbered, local choices shared by the line reader and the interactive prompt."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Literal

from .commands import COMMANDS, command_name, effort_model_ref, numbered_choice, parse_command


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

    model_number: int | None = None  # Numeric model IDs would otherwise be read as row numbers.
    model_ids: tuple[str, ...] = ()  # Distinguish the pending model from similar IDs on step two.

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
        if self.kind == "effort-model" and self.model != self.current and self.position(self.model) is not None:
            return self.model
        return None

    @cached_property
    def _indices(self) -> dict[str, int]:
        """Index this immutable catalog once, preserving the displayed order for prefixes."""
        return {value.casefold(): index for index, value in enumerate(self.values)}

    def position(self, name: str | None) -> int | None:
        """Use the same catalog index for navigation and display, preserving exact IDs."""
        if not name:
            return None
        index = self._indices.get(name.casefold())
        return index if index is not None and self.values[index] == name else None

    def matches(self, text: str) -> tuple[str, ...]:
        """Resolve a visible number or exact name before matching a typed prefix."""
        if not text:
            return ()
        if text.isdecimal():
            choice = numbered_choice(self.values, text)
            return (choice,) if choice else ()
        prefix = text.casefold()
        if prefix in self._indices:
            return (self.values[self._indices[prefix]],)
        return tuple(self.values[i] for name, i in self._indices.items() if name.startswith(prefix))

    def paired_levels(self, model: str, prefix: str = "") -> tuple[str, ...]:
        """Use the same model and level matches for navigation, preview and confirmation."""
        return self._levels_for(self.matches(model), prefix)

    def _levels_for(self, names: tuple[str, ...], prefix: str) -> tuple[str, ...]:
        if not self.model_levels or len(names) != 1:
            return ()
        levels = self.model_levels[self._indices[names[0].casefold()]]
        if prefix.isdecimal():
            # Use the numbering of the second step, including auto at position one.
            level = numbered_choice(levels, prefix)
            return (level,) if level else ()
        prefix = prefix.casefold()
        return tuple(level for level in levels if level.startswith(prefix))

    def _level_shortcut(self, text: str) -> bool:
        if self.kind != "effort-model":
            return False
        from .codex_models import EFFORTS

        return text.casefold() in ("auto", *EFFORTS)

    def completion_text(self, value: str) -> str:
        """Insert an unambiguous row number for IDs that double as local commands or levels."""
        if self.model_levels and (value.isdecimal() or self._level_shortcut(value) or command_name(value) in COMMANDS):
            return str(self._indices[value.casefold()] + 1)
        return value

    def preview(self, text: str) -> tuple[tuple[str, ...], tuple[str, ...] | None]:
        """Return matching rows and, when a level was typed, its matching choices."""
        text = text.strip()
        if not self.model_levels or not text:
            return self.matches(text), None
        first, *rest = text.split(maxsplit=1)
        # /effort LEVEL always applies to the active model, even if a model has the same name.
        if not rest and self._level_shortcut(first):
            names = (self.current,) if self.position(self.current) is not None else ()
            if not names and self.current and first.casefold() == "auto":
                return (), ("auto",)  # Valid for the active model without selecting a catalog row.
            return names, self._levels_for(names, first)
        names = self.matches(first)
        return names, self._levels_for(names, rest[0]) if rest else None

    def accepts(self, text: str) -> bool:
        """A question can follow /models, even if its opening word matches a model."""
        text = text.strip()
        if text.startswith(("/", "-")):
            return False
        if not text:
            return True
        first, *rest = text.split(maxsplit=1)
        if first.casefold() in {"model", "effort"} or (self.model_levels and command_name(first) in COMMANDS):
            # The session dispatches bare commands before consulting the picker.
            try:
                if parse_command(text) is not None:
                    return False
            except ValueError:
                return False
        if self.kind != "model" or first.isdecimal():
            return True
        if rest and (text.endswith("?") or (" " in rest[0] and not effort_model_ref(first))):
            return False
        return bool(self.matches(first)) or effort_model_ref(first)

    def command(self, line: str) -> str | None:
        """Make a menu answer a repeatable local command, even on a failed selection."""
        line = line.strip()
        if not line or not self.accepts(line):
            return None
        first, *rest = line.split(maxsplit=1)
        if not rest and self._level_shortcut(first):
            return f"/effort {first}"
        matches = self.matches(first)
        levels = self._levels_for(matches, rest[0]) if rest else ()
        if len(matches) > 1 or len(levels) > 1:
            raise ValueError("Several options match. Use Tab or the arrow keys to choose one.")
        if matches:
            name = first if first.isdecimal() else matches[0]
            if not rest and self._level_shortcut(name):
                # A prefix resolved to a model named like a level. Keep it a model selection.
                name = str(self._indices[name.casefold()] + 1)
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
        return f"/effort {self.model_number or self.model} {level or line}"
