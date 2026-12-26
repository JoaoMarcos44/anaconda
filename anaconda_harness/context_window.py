"""Local chat occupancy, independent of provider billing or a live account lookup."""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import chat_history
from .conversation import Prompt
from .i18n import word
from .provider_usage import TOTAL_INPUT, token_counts
from .theme import Block, Field, Line, Meter, Note, Title, emit, percent

if TYPE_CHECKING:
    from .terminal import Session


def _limits(session: Session) -> tuple[int | None, int | None]:
    if session.provider != "codex":
        return None, None
    return session.model_windows.get(session.model, (None, None))


def _sizes(session: Session) -> tuple[int, int, int]:
    chat = session.chat
    instructions = len(session.chat_settings().instructions.encode("utf-8"))
    sources = 1 + chat.context.size_bytes if chat.context else 0
    return instructions, sources, chat_history.wire_bytes(chat.history, chat.excerpts)


def _percent(used: int, budget: int) -> str:
    if used > budget:
        return "over budget"
    return f"{percent(used, budget)}%"


def indicator(session: Session) -> str:
    """Fast enough for every prompt. Only the explicit panel loads an optional tokenizer."""
    try:
        used = sum(_sizes(session))
    except ValueError:
        # A retired checkpoint must still let the operator select a supported provider.
        return "Local unavailable"
    window, _ = _limits(session)
    capacity = f"/{window:,}" if window else ""
    return f"Local {_percent(used, session.budget)} | ~{(used + 3) // 4:,}{capacity} tokens"


def _last_input(session: Session) -> int | None:
    chat = session.chat
    provider = chat.last_provider or session.provider
    if provider == "claude-code" and chat.last_usage_source != "result":
        return None
    usage = {key: value for key, value in (chat.last_usage or {}).items() if type(value) is int and value >= 0}
    return token_counts(usage, provider)[TOTAL_INPUT]


def show_window(session: Session) -> None:
    from .experiment_tokens import token_counter

    chat = session.chat
    guide, sources, history = _sizes(session)
    used, budget = guide + sources + history, session.budget
    turns, notes = len(chat.history), len(chat.excerpts)
    count, method = token_counter()
    messages = list(chat_history.messages(chat.history))
    if chat.excerpts:
        messages.insert(0, chat_history.excerpt_message(chat.excerpts))
    tokens = count(Prompt(session.chat_settings().instructions, chat.context, messages).text)
    window, maximum = _limits(session)
    last_input = _last_input(session)
    blocks: list[Block] = [
        Title("Context window"),
        Line("In memory before your next question. The actual request may use fewer turns or different sources."),
        Field("Local budget", f"{used:,} / {budget:,} UTF-8 bytes ({_percent(used, budget)})"),
        Field("Remaining", f"{max(0, budget - used):,} bytes"),
    ]
    if budget:
        blocks.append(Meter(used, budget))
    blocks += [
        Field("Instructions", f"{guide:,} bytes"),
        Field("Active focus", session.skill or "general"),
        Field("Git context", f"{sources:,} bytes"),
        Field("Chat history", f"{history:,} bytes ({turns} full turn{'s' if turns != 1 else ''}, "
              f"{notes} excerpt{'s' if notes != 1 else ''})"),
        Field("Local estimate", f"{tokens:,} tokens ({method})"),
        Title("Model capacity", level=2),
        Field("Selected model", session.model, data=True),
        Field("Model window", f"{window:,} tokens" if window else "unknown"),
    ]
    if maximum:
        blocks.append(Field("Maximum window", f"{maximum:,} tokens"))
    if window:
        blocks.append(Field("Estimated space", f"{max(0, window - tokens):,} tokens before provider overhead and output"))
        blocks.append(Meter(tokens, window, "Estimated token use"))
    if not window and session.provider == "codex":
        blocks.append(Line("Use /models to refresh the catalog. Some entries omit the window size.", "muted"))
    if window or maximum:
        blocks.append(Line("The catalog reports capacity. Actual usage depends on the provider and its tokenizer.", "muted"))
    blocks.append(Field("Last reported input", f"{last_input:,} tokens" if last_input is not None else word("unavailable")))
    if chat.last_provider and chat.last_provider != session.provider:
        blocks.append(Field("Previous provider", chat.last_provider))
    if used > budget:
        blocks.append(Note(f"Stored context is {used - budget:,} bytes over budget. Try /compact or adjust /budget.", "warn"))
    blocks.append(Line("Use /budget tokens TEXT to preview a question or /compact preview to check savings.", "muted"))
    emit(*blocks)
