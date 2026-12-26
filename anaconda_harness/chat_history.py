"""Bounded chat history. Stored text and serialized messages have separate UTF-8 limits."""
from __future__ import annotations

from dataclasses import dataclass

from . import prompt_privacy
from .chat_context import _json


MAX_HISTORY_BYTES = 1024 * 1024
MAX_EXCERPT_BYTES = 4096


@dataclass(frozen=True)
class Compaction:
    before: int
    after: int
    kept: int
    summarized: int
    dropped: int


def messages(history):
    for user, assistant in history:
        yield {"role": "user", "content": user}
        yield {"role": "assistant", "content": assistant}


def excerpt_message(excerpts: tuple[str, ...]) -> dict[str, str]:
    return {"role": "history_excerpts", "content": "\n".join(excerpts)}


def text_bytes(history, excerpts=()) -> int:
    """Text in memory, including excerpt labels and excluding JSON framing."""
    full = sum(len(text.encode("utf-8")) for pair in history for text in pair)
    return full + sum(len(text.encode("utf-8")) for text in excerpts)


def wire_bytes(history, excerpts: tuple[str, ...]) -> int:
    size = sum(1 + len(_json(msg).encode("utf-8")) for msg in messages(history))
    if excerpts:
        size += 1 + len(_json(excerpt_message(excerpts)).encode("utf-8"))
    return size


def fit_excerpts(excerpts: tuple[str, ...], budget: int = MAX_EXCERPT_BYTES, *,
                 text_budget: int | None = None) -> tuple[str, ...]:
    """Retain a chronological suffix of whole excerpts, including both sides of every exchange."""
    while excerpts and (wire_bytes((), excerpts) > budget or
                        text_budget is not None and text_bytes((), excerpts) > text_budget):
        excerpts = excerpts[1:]
    return excerpts


def fit_storage(history, excerpts, *, max_pairs: int, max_bytes: int):
    """Keep recent whole turns first. Only stored text counts against the space left for excerpts."""
    recent = []
    for pair in reversed(history[-max_pairs:]):
        cost = text_bytes((pair,))
        if cost > max_bytes:
            break
        recent.append(pair)
        max_bytes -= cost
    return recent[::-1], fit_excerpts(excerpts, text_budget=max_bytes)


def _clip(text: str, limit: int) -> str:
    # Preserve the initial request or conclusion and the last instruction or test result.
    raw = text.encode("utf-8")
    if len(raw) > limit:
        tail = limit // 3
        text = raw[:limit - tail].decode("utf-8", "ignore") + " ... " + raw[-tail:].decode("utf-8", "ignore")
    return text


def compact(history, excerpts, *, keep: int, max_pairs: int,
            max_bytes: int = MAX_HISTORY_BYTES) -> tuple[Compaction, tuple[str, ...]]:
    if type(keep) is not int or not 0 <= keep <= max_pairs:
        raise ValueError(f"Use /compact keep N with N from 0 to {max_pairs}.")
    before = wire_bytes(history, excerpts)
    unchanged = Compaction(before, before, len(history), 0, 0)
    count = len(history) - keep
    if count <= 0:
        return unchanged, excerpts

    older = history[:count]
    # Check before clipping so a partial match cannot be carried forward as a seemingly safe fragment.
    warning = "The privacy check blocked compaction. Use /clear to discard the chat."
    if any(prompt_privacy.sensitive(msg["content"]) for msg in messages(older)) or any(map(prompt_privacy.sensitive, excerpts)):
        raise ValueError(warning)
    combined = (*excerpts, *(f"Q: {_clip(q, 144)}\nA: {_clip(a, 288)}" for q, a in older))
    recent = history[count:]
    fitted = fit_excerpts(combined[-max_pairs:], text_budget=max_bytes - text_bytes(recent))
    after = wire_bytes(recent, fitted)
    if not fitted or after >= before:
        return unchanged, excerpts
    if prompt_privacy.sensitive(excerpt_message(fitted)["content"]):
        raise ValueError(warning)
    return Compaction(before, after, keep, count, len(combined) - len(fitted)), fitted
