"""Width-aware hints and shortcuts for the interactive console."""
from __future__ import annotations

import re

from prompt_toolkit.utils import get_cwidth

from . import theme
from .commands import first_steps, numbered_choice
from .display import safe_text
from .i18n import tr, usage as shown_usage, word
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


def fit_left(fragments: list[tuple[str, str]], width: int, *, ellipsis: str = "…") -> list[tuple[str, str]]:
    """Fit one line of styled, already-safe fragments, cutting from the left behind ``…``."""
    if get_cwidth("".join(text for _, text in fragments)) <= width:
        return list(fragments)
    result: list[tuple[str, str]] = []
    used = 1
    for style, text in reversed(fragments):
        kept = ""
        for char in reversed(text):
            if used + get_cwidth(char) > width:
                break
            kept, used = char + kept, used + get_cwidth(char)
        if kept:
            result.insert(0, (style, kept))
        if kept != text:
            break
    return [("class:muted", ellipsis), *result]


def cut_right(text: str, room: int, *, left: bool = False, ellipsis: str = "…") -> str:
    """``text`` within ``room`` cells, cut at the end (or at the start with ``left``) behind ``…``."""
    if get_cwidth(text) <= room:
        return text
    chars = reversed(text) if left else iter(text)
    kept = ""
    for char in chars:
        if get_cwidth(kept + char) > room - 1:
            break
        kept = char + kept if left else kept + char
    return ellipsis + kept if left else kept + ellipsis


def basename(path: str) -> str:
    return re.split(r"[\\/]+", path.rstrip("\\/"))[-1] or path


def welcome_path(path, room: int, mode: theme.Mode) -> str:
    """Keep the end of a long path, starting at a directory boundary when possible."""
    value = safe_text(display_path(str(path)))
    mark = "…" if mode.unicode else "."
    if get_cwidth(value) <= room:
        return value
    tail = cut_right(value, max(1, room), left=True, ellipsis=mark)
    boundary = re.search(r"[\\/]", tail)
    return mark + tail[boundary.start():] if boundary else tail


def welcome_actions(provider: str, width: int):
    """One row per action. Keep the command intact before adding optional hints."""
    commands, full_hints = zip(*((shown_usage(command), tr(hint)) for command, hint in first_steps(provider)))
    column = max(map(get_cwidth, commands)) + 4
    claude = provider == "claude-code"
    hints = tuple(map(tr, ("Check Claude Code" if claude else "ChatGPT via Codex",
                           "Local analysis", "Skill tutorial", "All commands")))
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
        hint = tr("Invalid repository number" if repositories else "Invalid model number")
        return bar([(1, [("", hint if get_cwidth(hint) + 2 <= width else tr("Invalid number"))])], width)
    label = safe_text(display_path(choice.name) if repositories else choice)
    connector = f" {word('selects')} "
    if get_cwidth(f" Enter{connector}{label} ") > width:
        connector = ": "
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
    full = tr(full)
    hint = full if get_cwidth(full) + 8 <= width else word(short)
    detail = tr("Confirm before sending" if action == "implement" else "Local only")
    segments = [(3, [("class:bottom-toolbar.key", "Enter"), ("", " " + hint)]), (2, [("", detail)])]
    if indicator:
        segments.append((1, [("class:bottom-toolbar.value", indicator)]))
    return bar(segments, width)


def _git_status(sources: bool) -> str:
    return tr("fontes Git ativas" if sources else "fontes Git desativadas")


def question_toolbar(width: int, destination: str, sources: bool, indicator: str) -> list[tuple[str, str]]:
    """Keep the destination and Git state together when a question replaces the idle hints."""
    value = "class:bottom-toolbar.value"
    sep = ("class:bottom-toolbar.muted", " · ")
    git = word("Git on" if sources else "Git off")
    if indicator:
        return bar([(1, [(value, destination)]), (1, [("", git)]), (2, [(value, indicator)])], width)
    full = [("", f" {word('Pergunta para')} "), (value, destination), sep, ("", f"{_git_status(sources)} ")]
    if sum(get_cwidth(text) for _, text in full) <= width:
        return full
    status = tr("com fontes Git" if sources else "sem fontes Git")
    if get_cwidth(destination + sep[1] + status) > width:
        status = git
    if get_cwidth(destination + sep[1] + status) > width:
        destination = destination.replace(" · Daybreak Blue", " · Blue")
    parts = [(value, destination), sep, ("", status)]
    spare = width - sum(get_cwidth(text) for _, text in parts)
    if spare >= 1:
        parts.insert(0, ("", " "))
    if spare >= 2:
        parts.append(("", " "))
    return fit_fragments(parts, width)


def idle_toolbar(width: int, destination: str, sources: bool, indicator: str) -> list[tuple[str, str]]:
    """Keep the Git status on the left and complete shortcuts on the right."""
    sep = ("class:bottom-toolbar.muted", " · ")
    key = "class:bottom-toolbar.key"
    shortcuts = [(key, "Tab"), sep, (key, shown_usage("/ajuda"))]
    expanded = [shortcuts[0], ("", " " + word("completar")), *shortcuts[1:]]
    provider = [("class:bottom-toolbar.value", destination), sep]
    git = [("", word("Git on" if sources else "Git off"))]
    if indicator:
        status = [("class:bottom-toolbar.value", indicator)]
        small = [("class:bottom-toolbar.value", indicator.partition(" | ")[0])]
        help_keys = [(key, "/skill"), sep, (key, shown_usage("/context-window"))]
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
    for status, keys in (
        ([*provider, ("", _git_status(sources))], expanded),
        (provider + git, expanded),
        (provider + git, shortcuts),
        (git, shortcuts),
    ):
        room = width - sum(get_cwidth(text) for _, text in status + keys)
        if room >= 3:
            pad = " " if room > 3 else ""
            return [("", " "), *status, ("", " " * (room - 1 - len(pad))), *keys, ("", pad)]
    return bar([(1, [shortcuts[0]]), (2, [shortcuts[-1]])], width)
