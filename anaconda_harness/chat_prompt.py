"""The exact text of one chat request: instructions, confirmed sources and the turns that fit."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from . import chat_context, chat_history, prompt_privacy, providers
from .chat_context import ChatSettings, SourceContext
from .display import activity
from .ledger import conversation_receipt
from .provenance import require_identity
from .review import _CheckedPrompt


def _messages(history: list[tuple[str, str]], question: str) -> list[dict]:
    return [*chat_history.messages(history), {"role": "user", "content": question}]


def _confirmed_rows(lines: tuple[int, ...], restorable: tuple[int, ...] | None) -> set[int]:
    allowed = set(lines)
    return allowed | set(restorable) if restorable else allowed


def _within_confirmed(base: SourceContext, confirmed: SourceContext) -> bool:
    """A fallback may only send files and lines the confirmed selection already covered (None = whole file)."""
    lines, restorable = dict(confirmed.lines_by_path), dict(confirmed.restorable)
    # An intermediate selection can restore an import on its next reduction.
    for path, rows in (*base.lines_by_path, *base.restorable):
        if path not in lines:
            return False
        if lines[path] is None:
            continue
        if rows is None or not _confirmed_rows(lines[path], restorable.get(path)).issuperset(rows):
            return False
    return True


@dataclass(repr=False)
class Prompt:
    system: str
    sources: SourceContext | None
    messages: list[dict]
    history_bytes: int = field(default=0, init=False)
    excerpts: tuple[str, ...] = field(default=(), init=False, repr=False)

    @cached_property
    def text(self) -> str:
        return self._render(chat_context._json(msg) for msg in self.messages)

    def _render(self, lines) -> str:
        parts = [self.system]
        if self.sources:
            parts.append(self.sources.text)
        return "\n".join([*parts, *lines])

    def size(self) -> int:
        return len(self.text.encode("utf-8"))

    def fit_history(self, history: list[tuple[str, str]], budget: int, *, excerpts: tuple[str, ...] = ()) -> int:
        """Fit the required question and source first, then the newest whole turns."""
        if not history and not self.sources and not excerpts:
            return self.size()
        lines = list(map(chat_context._json, self.messages))
        start = 2 * len(history)
        size = len(self.system.encode("utf-8"))
        for line in lines[start:]:
            size += 1 + len(line.encode("utf-8"))
        if self.sources:
            size += self.sources.size_bytes + 1
            if size > budget and self.sources.fit_factory:
                candidate = self.sources.fit_factory(budget - (size - self.sources.size_bytes))
                if candidate and _within_confirmed(candidate, self.sources):
                    size += candidate.size_bytes - self.sources.size_bytes
                    self.sources = candidate
            while size > budget and (base := self.sources.fallback_context):
                if not _within_confirmed(base, self.sources):
                    break
                size += base.size_bytes - self.sources.size_bytes
                self.sources = base

        # Each JSON message includes a leading newline in the final wire text.
        required = size
        while start and size < budget:
            pair_size = len(lines[start - 2].encode("utf-8")) + len(lines[start - 1].encode("utf-8")) + 2
            if size + pair_size > budget:
                break
            size += pair_size
            start -= 2
        if start:
            del history[:start // 2]
            self.messages = self.messages[start:]
            del lines[:start]
        elif excerpts:
            # Older excerpts are ordinary history data. The current question, sources and full turns go first.
            self.excerpts = chat_history.fit_excerpts(excerpts, budget - size)
            if self.excerpts:
                message = chat_history.excerpt_message(self.excerpts)
                self.messages.insert(0, message)
                lines.insert(0, chat_context._json(message))
                size += 1 + len(lines[0].encode("utf-8"))
        self.history_bytes = size - required
        self.text = self._render(lines)
        return size

    def submit(self, settings: ChatSettings, *, authorized: bool = False, data_dir: Path | None = None) -> tuple[str, dict | None, dict]:
        prompt_privacy.check(self.system)
        prompt_privacy.check_messages(self.messages)
        if self.sources:
            self.sources.check_privacy()
        wire = self._render(chat_context._json(msg) for msg in self.messages)
        if wire != self.text:
            raise prompt_privacy.SensitivePrompt()
        provider = providers.get(settings.provider)
        if provider.needs_consent and not authorized:
            raise ValueError(f"Autorize explicitamente o envio da pergunta ao {provider.label}.")
        revision = self.sources.revision if self.sources else None
        profile = data_dir if data_dir is not None else revision.profile if revision else Path(".anaconda")
        selection_id = self.sources.selection_id if self.sources else None
        with conversation_receipt(profile, provider=provider.client, model=settings.model,
                                  commit=revision.commit if revision else None, selection_id=selection_id) as (receipt_id, execution):
            execution["prompt_bytes"] = len(wire.encode("utf-8"))
            level = f" · {settings.effort}" if settings.effort else ""
            from .motion import HINT
            activity(f"Contacting {provider.destination} · {settings.model}{level} · {HINT}")
            reply = provider.complete(_CheckedPrompt(wire), settings.model, authorized=authorized, blue=settings.blue,
                                      effort=settings.effort)
            execution.update(reply.execution, usage=reply.usage)
            if execution["identity_status"] == "mismatch":
                require_identity(settings.model, execution)
        return reply.text, reply.usage, {"attempt_id": receipt_id, "provider_execution": execution}


def source_budget(settings: ChatSettings, question: str) -> int:
    """Bytes left for source after instructions, the serialized question and one separator."""
    return settings.budget - Prompt(settings.instructions, None, _messages([], question)).size() - 1


@dataclass(frozen=True)
class PromptPreview:
    """Local wire sizes and selected locations, without any message or file contents."""
    prompt_bytes: int
    source_bytes: int
    history_bytes: int
    turns: int
    commit: str | None
    lines_by_path: tuple[tuple[str, tuple[int, ...] | None], ...]
    prompt_tokens: int | None = None
    excerpts: int = 0
    notes: tuple[str, ...] = ()
