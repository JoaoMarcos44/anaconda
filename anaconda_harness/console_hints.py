"""Width-aware hints and shortcuts for the interactive console."""
from __future__ import annotations

from prompt_toolkit.utils import get_cwidth

from . import theme
from .commands import first_steps, numbered_choice
from .display import safe_text
from .privacy import display_path


def _fit(text: str, width: int, *, ellipsis: str = "…") -> str:
    """Fit a single, already-safe line to terminal cells."""
    if width <= 0:
        return ""
    if get_cwidth(text) <= width:
        return text
    if width == 1:
        return ellipsis
    result = []
    used = 0
    for char in text:
        cells = get_cwidth(char)
        if used + cells > width - 1:
            break
        result.append(char)
        used += cells
    return "".join(result) + ellipsis


def fit_fragments(fragments: list[tuple[str, str]], width: int, *, ellipsis: str = "…") -> list[tuple[str, str]]:
    """Fit styled, already-safe fragments to ``width`` cells with a one-cell truncation mark."""
    if get_cwidth("".join(text for _, text in fragments)) <= width:
        return list(fragments)
    result, used = [], 0
    for style, text in fragments:
        cells = get_cwidth(text)
        if used + cells <= width - 1:
            result.append((style, text))
            used += cells
            continue
        result.append((style, _fit(text + ellipsis, width - used, ellipsis=ellipsis)))
        break
    return result


def welcome_actions(provider: str, width: int):
    """One row per action. Keep the command intact before adding optional hints."""
    commands, full_hints = zip(*first_steps(provider))
    column = max(map(get_cwidth, commands)) + 4
    claude = provider == "claude-code"
    hints = ("Check Claude Code" if claude else "ChatGPT via Codex",
             "Local analysis", "Skill tutorial", "All commands")
    if width >= column + max(map(get_cwidth, full_hints)):
        hints = full_hints
    show_hints = width >= column + max(map(get_cwidth, hints))
    for usage, hint in zip(commands, hints):
        name, _, args = usage.partition(" ")
        parts = [("", "  "), ("brand", name)]
        if args:
            parts.append(("muted", " " + args))
        if show_hints:
            parts.append(("", " " * (column - 2 - get_cwidth(usage)) + hint))
        yield theme.Spans(tuple(parts))


def bar(segments: list[tuple[int, list[tuple[str, str]]]], width: int) -> list[tuple[str, str]]:
    """Join toolbar segments ``(priority, fragments)``; drop the lowest priorities first to fit."""
    segments = list(segments)

    def join(items):
        parts = [("", " ")]
        for index, (priority, fragments) in enumerate(items):
            if index:
                gap = " · " if items[index - 1][0] == priority else "   "
                parts.append(("class:bottom-toolbar.muted", gap))
            parts += fragments
        return parts + [("", " ")]

    while len({priority for priority, _ in segments}) > 1:
        if get_cwidth("".join(text for _, text in join(segments))) <= width:
            break
        lowest = min(priority for priority, _ in segments)
        segments.pop(next(i for i, (priority, _) in enumerate(segments) if priority == lowest))
    return fit_fragments(join(segments), width)


def choice_toolbar(width: int, number: str, repositories, models) -> list[tuple[str, str]]:
    """Preview the exact numbered entry without accessing the filesystem."""
    choice = numbered_choice(repositories or models, number)
    if choice is None:
        kind = "repository" if repositories else "model"
        hint = f"Invalid {kind} number"
        return bar([(1, [("", hint if len(hint) + 2 <= width else "Invalid number")])], width)
    label = safe_text(display_path(choice.name) if repositories else choice)
    connector = " selects " if get_cwidth(" Enter selects " + label + " ") <= width else ": "
    return bar([(1, [("class:bottom-toolbar.key", "Enter"), ("", connector),
                     ("class:bottom-toolbar.value", label)])], width)


def development_toolbar(width: int, action: str, indicator: str) -> list[tuple[str, str]]:
    """Keep the pending action visible even when the secondary hints do not fit."""
    full, short = {
        "implement": ("Prepare patch", "Patch"),
        "preview": ("Local preview", "Preview"),
        "explore": ("Search files locally", "Files"),
        "read": ("Read file locally", "Read"),
        "repositories": ("Find repositories", "Repos"),
        "rsi": ("Show RSI guidance", "RSI help"),
    }[action]
    hint = full if len(full) + 8 <= width else short
    detail = "Confirm before sending" if action == "implement" else "Local only"
    segments = [(3, [("class:bottom-toolbar.key", "Enter"), ("", " " + hint)]), (2, [("", detail)])]
    if indicator:
        segments.append((1, [("class:bottom-toolbar.value", indicator)]))
    return bar(segments, width)


def idle_toolbar(width: int, destination: str, sources: bool, indicator: str) -> list[tuple[str, str]]:
    """Keep the Git status on the left and complete shortcuts on the right."""
    sep = ("class:bottom-toolbar.muted", " · ")
    key = "class:bottom-toolbar.key"
    shortcuts = [(key, "Tab"), sep, (key, "/ajuda")]
    expanded = [shortcuts[0], ("", " completar"), *shortcuts[1:]]
    provider = [("class:bottom-toolbar.value", destination), sep]
    git = [("", "Git on" if sources else "Git off")]
    if indicator:
        status = [("class:bottom-toolbar.value", indicator)]
        small = [("class:bottom-toolbar.value", indicator.partition(" | ")[0])]
        help_keys = [(key, "/skill"), sep, (key, "/context-window")]
        for left, right in (
            (provider + git + [sep] + status, help_keys),
            (git + [sep] + status, help_keys),
            (git + [sep] + status, help_keys[:1]),
            (git + [sep] + small, help_keys[:1]),
            (small, help_keys[:1]),
            (small, []),
        ):
            room = width - sum(get_cwidth(text) for _, text in left + right)
            if room >= 3:
                return [("", " "), *left, ("", " " * (room - 2)), *right, ("", " ")]
    state = "ativas" if sources else "desativadas"
    for status, keys in (
        ([*provider, ("", "fontes Git " + state)], expanded),
        (provider + git, expanded),
        (provider + git, shortcuts),
        (git, shortcuts),
    ):
        room = width - sum(get_cwidth(text) for _, text in status + keys)
        if room >= 3:
            pad = " " if room > 3 else ""
            return [("", " "), *status, ("", " " * (room - 1 - len(pad))), *keys, ("", pad)]
    return bar([(1, [shortcuts[0]]), (2, [shortcuts[-1]])], width)
