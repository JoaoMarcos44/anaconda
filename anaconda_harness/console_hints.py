"""Width-aware hints and shortcuts for the interactive console."""
from __future__ import annotations

import re
from functools import cached_property
from typing import NamedTuple

from prompt_toolkit.utils import get_cwidth

from . import theme
from .choice_ui import Picker
from .commands import SKILL_TAGS, first_steps, numbered_choice
from .display import safe_text
from .i18n import language, shown_path, tr, tr_field, usage as shown_usage, word


def _prefix(text: str, room: int) -> str:
    """Zero-width marks following the final visible cell are still part of the prefix."""
    for index, char in enumerate(text):
        room -= get_cwidth(char)
        if room < 0:
            return text[:index]
    return text


def _fit(text: str, width: int, *, ellipsis: str = "…") -> str:
    """Fit a single, already-safe line to terminal cells."""
    if width <= 0:
        return ""
    if get_cwidth(text) <= width:
        return text
    if width == 1:
        return ellipsis
    return _prefix(text, width - 1) + ellipsis


def fit_fragments(fragments: list[tuple[str, str]], width: int, *, ellipsis: str = "…") -> list[tuple[str, str]]:
    """Fit styled, already-safe fragments to ``width`` cells with a one-cell truncation mark."""
    if width <= 0:
        return []
    if get_cwidth("".join(text for _, text in fragments)) <= width:
        return list(fragments)
    if width == 1:
        style = next(style for style, text in fragments if get_cwidth(text))
        return [(style, ellipsis)]
    result, used = [], 0
    for style, text in fragments:
        cells = get_cwidth(text)
        if used + cells <= width - 1:
            result.append((style, text))
            used += cells
            continue
        result.append((style, _prefix(text, width - used - 1) + ellipsis))
        break
    return result


def fit_left(fragments: list[tuple[str, str]], width: int, *, ellipsis: str = "…") -> list[tuple[str, str]]:
    """Fit one line of styled, already-safe fragments, cutting from the left behind ``…``."""
    if width <= 0:
        return []
    if get_cwidth("".join(text for _, text in fragments)) <= width:
        return list(fragments)
    result: list[tuple[str, str]] = []
    room = width - 1
    for style, text in reversed(fragments):
        start = len(text)
        while start:
            cells = get_cwidth(text[start - 1])
            if cells > room:
                break
            room -= cells
            start -= 1
        if start < len(text):
            result.append((style, text[start:]))
        if start:
            break
    # The first retained accent may be in a different fragment from the
    # letter that was just removed. Do not apply the accent to the marker.
    while result:
        style, text = result[-1]
        start = 0
        while start < len(text) and not get_cwidth(text[start]):
            start += 1
        if start < len(text):
            result[-1] = (style, text[start:])
            break
        result.pop()
    return [("class:muted", ellipsis), *reversed(result)]


def cut_right(text: str, room: int, *, left: bool = False, ellipsis: str = "…") -> str:
    """``text`` within ``room`` cells, cut at the end (or at the start with ``left``) behind ``…``."""
    if not left:
        return _fit(text, room, ellipsis=ellipsis)
    if room > 0 and get_cwidth(text) <= room:
        return text
    return "".join(part for _, part in fit_left([("", text)], room, ellipsis=ellipsis))


def fit_model_label(label: str, room: int, separator: str, ellipsis: str) -> str:
    """Keep the level intact when shortening the model in the prompt."""
    if get_cwidth(label) <= room:
        return label
    model, _, effort = label.partition(separator)
    suffix = ""
    if effort and room - get_cwidth(effort) - 1 >= min(5, get_cwidth(model)):
        suffix = " " + effort
        room -= get_cwidth(suffix)
    if get_cwidth(model) <= room:
        return model + suffix
    shown = cut_right(model, room, ellipsis=ellipsis)
    return shown.removesuffix(ellipsis).rstrip(".-") + ellipsis + suffix


def _level_row(label: str, width: int) -> str:
    """Give a pending level its own row, dropping parentheses only when space is tight."""
    if get_cwidth(label) <= width:
        return label
    name, _, status = label.partition(" (")
    short = status.removesuffix(")").capitalize() + " " + name
    return short if get_cwidth(short) <= width else name


def basename(path: str) -> str:
    return re.split(r"[\\/]+", path.rstrip("\\/"))[-1] or path


def context_header(mode: theme.Mode, context, skill, *, columns: int, rows: int, inset: str) -> theme.Fragments:
    """Keep the model and level together. Put the focus below them if the line is full."""
    ellipsis = "…" if mode.unicode else "."
    width = max(1, columns - 4 - len(inset))
    repo, scope, model = context
    focus = tr(f"Focus {skill}") if skill else ""
    root_scope = scope == "."
    scope, model = tr_field("Scope", "root")[1] if root_scope else safe_text(scope), safe_text(model)
    separator = ("class:muted", " " + theme.glyph("dot", mode) + " ")
    avail = max(1, width - 2)
    name = safe_text(basename(str(repo)))  # before escaping: an escape's ``\`` is not a folder
    name_cells = get_cwidth(name)
    room = avail - name_cells - 3
    line = [("", name)]
    if room >= 2 and (not root_scope or room >= get_cwidth(scope) + 3 + get_cwidth(model)):
        shown = cut_right(scope, room, left=True, ellipsis=ellipsis)
        line += [separator, ("", shown)]
        room -= get_cwidth(shown) + 3
    mark = theme.glyph("diamond", mode) + " "
    second = []
    third = []
    model_id, _, level = model.partition(separator[1])
    compact = model_id + (" " + level if level else "")
    # A lone model at the root keeps the one-line prompt when there is
    # room for a readable prefix, as in fit_model_label. Keep active pairs intact.
    compact_root = root_scope and not (level or focus) and room >= 5
    # The frame, draft and toolbar need five rows. At seven rows a
    # second model line takes priority over the optional welcome title.
    if model and not compact_root and rows >= 7 and room < get_cwidth(compact):
        second = [("class:muted", fit_model_label(model, avail, separator[1], ellipsis))]
        level_cells = get_cwidth(level)
        if level and (root_scope and room >= level_cells or get_cwidth(compact) > avail):
            # Drop the dot before clipping a folder. Leave at least two
            # cells for a path (a truncation mark and a trailing character).
            joiner = separator if room >= level_cells else ("class:muted", " ")
            place = avail - level_cells - get_cwidth(joiner[1])
            if root_scope and name_cells > place:
                # Give the directory up to two cells from the decorative marker.
                take = min(len(mark), name_cells - place)
                mark = mark[:-take]
                place += take
            spare = width - name_cells - 1 - get_cwidth(model_id)
            if rows >= 9 and place < 2:
                # A long status can leave no cells for the folder beside it.
                second = [("class:muted", fit_model_label(model_id, width, separator[1], ellipsis))]
                third = [("class:muted", _level_row(level, width))]
            elif root_scope and not focus and rows >= 9 and place < name_cells <= width and level_cells <= width:
                # The folder fits on its own. Use spare height for the
                # active pair when there is no competing focus label.
                if get_cwidth(compact) <= width:
                    second = [("class:muted", compact)]
                else:
                    second = [("class:muted", fit_model_label(model_id, width, separator[1], ellipsis))]
                    third = [("class:muted", level)]
            elif not root_scope and room + 2 < level_cells and spare >= 0 and place >= 2:
                # Pair the repository with the model and the scope with the level.
                mark = mark[:spare]
                line = [("", name), ("class:muted", " " + model_id)]
                tail = cut_right(scope, place, left=True, ellipsis=ellipsis)
                second = [("", tail), ("class:muted", " " + level)]
            elif place >= 2:
                line = [*fit_left(line, place, ellipsis=ellipsis), joiner, ("class:muted", level)]
                second = [("class:muted", fit_model_label(model_id, width, separator[1], ellipsis))]
    elif room >= 2 or room >= get_cwidth(model):
        line += [separator, ("class:muted", fit_model_label(model, room, separator[1], ellipsis))]
        if focus and room >= get_cwidth(model) + 3 + get_cwidth(focus):
            line += [separator, ("class:accent", focus)]
            focus = ""
    lines = [fit_left(line, max(1, width - len(mark)), ellipsis=ellipsis)]
    if second:
        lines.append(second)
    if third:
        lines.append(third)
    if focus:
        # Keep the same two-row budget across the 8-to-7 resize. Shrinking
        # the prompt and the viewport together can leave a stale frame in ConPTY.
        header_rows = 2 if rows == 7 else rows - 6
        _fit_focus(lines, avail, header_rows, focus, skill, level, separator)
    header = [("class:accent", inset + mark), *lines[0]]
    for row in lines[1:]:
        # Spend the optional indent on a complete identifier before clipping it.
        padding = min(2, max(0, width - get_cwidth("".join(text for _, text in row))))
        header += [("", "\n" + inset + " " * padding), *row]
    return [*header, ("", "\n" + inset)]


def _fit_focus(lines, avail, header_rows, focus, skill, level, separator):
    """Prefer the full focus, then a complete shortcut, without displacing the draft."""
    free_rows = header_rows - len(lines)
    # At seven or eight rows keep a lone model on its compact row. An active
    # model/effort pair already reserves up to two rows at these heights.
    if free_rows > 0 and (level or header_rows >= 3):
        label = next((text for text in (focus, f"/{skill}", skill) if get_cwidth(text) <= avail), None)
        if label:
            lines.append([("class:accent", label)])
        elif free_rows >= 2:
            start, dash, end = skill.rpartition("-")
            split = [f"/{start}-", f" {end}"]
            if dash and all(get_cwidth(text) <= avail for text in split):
                lines.extend([("class:accent", part)] for part in split)
    elif free_rows >= 0:
        # Share spare cells without taking space from the active model or path.
        for row in reversed(lines):
            space = avail - get_cwidth("".join(text for _, text in row)) - get_cwidth(separator[1])
            label = next((text for text in (focus, f"/{skill}") if get_cwidth(text) <= space), None)
            if label:
                row.extend([separator, ("class:accent", label)])
                break


def welcome_path(path, room: int, mode: theme.Mode) -> str:
    """Keep the end of a long path, starting at a directory boundary when possible."""
    value = safe_text(shown_path(str(path)))
    mark = "…" if mode.unicode else "."
    if get_cwidth(value) <= room:
        return value
    tail = cut_right(value, max(1, room), left=True, ellipsis=mark)
    boundary = re.search(r"[\\/]", tail)
    return mark + tail[boundary.start():] if boundary else tail


def welcome_links(provider: str, width: int, *, effort: bool) -> theme.Fragments:
    """Keep complete shortcuts on one row when the full introduction is too tall."""
    names = [shown_usage(command) for command, _ in first_steps(provider, effort=effort)]
    while names and get_cwidth("  " + "   ".join(names)) > width:
        names.pop(0)
    return [("", "  "), ("class:brand", "   ".join(names)), ("", "\n")] if names else []


def welcome_actions(provider: str, width: int, *, effort: bool = False):
    """One row per action. Keep the command intact before adding optional hints."""
    steps = first_steps(provider, effort=effort)
    commands, full_hints = zip(*((shown_usage(command), tr(hint)) for command, hint in steps))
    column = max(map(get_cwidth, commands)) + 4
    short = {"/login claude-code": "Check Claude Code", "/login sign-in": "ChatGPT via Codex",
             "/analyze": "Local analysis", "/skill": "Review skills",
             "/effort": "Model and reasoning", "/help": "All commands"}
    if effort and column + get_cwidth(tr(short["/effort"])) > width:
        short["/effort"] = "Model and effort"
    hints = tuple(tr(short[name]) for name, _ in steps)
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


def _model_rows(picker: Picker, room: int) -> tuple[list[str], int]:
    """Align the capacities once for a catalog and a column width."""
    default = word("default")
    hints = [f"{default} {safe_text(level)}" if level else "" for level in picker.defaults]
    offset = max(map(get_cwidth, hints)) + 3
    for i, (size, maximum) in enumerate(picker.windows):
        if not size:
            continue
        full = f"{size} ({maximum})" if maximum else size
        if offset + get_cwidth(size) <= room:
            padding = " " * (offset - get_cwidth(hints[i]))
            hints[i] += padding + (full if offset + get_cwidth(full) <= room else size)
    return hints, room - offset


def _model_detail(layout: PickerLayout, index: int, width: int) -> list[str]:
    """Recompute only the selected row's description and any capacity that did not fit."""
    picker = layout.picker
    detail = layout.hints[index]
    if picker.defaults[index] and get_cwidth(layout.rows[index]) <= layout.room:
        detail = detail.replace(f" ({word('default')})", "")
    if detail != tr("No levels reported"):
        detail = tr("Levels") + "  " + detail
    description = theme.wrap(detail, width)
    if index < len(picker.windows):
        size, maximum = picker.windows[index]
        full = f"{size} ({maximum})" if maximum else size
        if size and get_cwidth(full) > layout.window_room:
            if get_cwidth(size) <= layout.window_room:
                description.append(maximum + " tokens")
            elif get_cwidth(full) <= width:
                description.append(full)
            else:
                description.extend(part for part in (size, maximum) if part and get_cwidth(part) <= width)
    return description


def _model_labels(names, width: int, mark: str, *, tail_only: bool = False) -> list[str]:
    """Keep the family and variant. If both coincide, show the part where the IDs differ."""
    from os.path import commonprefix

    labels = list(names)
    if width < 5:
        return labels
    groups: dict[str, list[int]] = {}
    for index, name in enumerate(names):
        if len(name) > width:  # Catalog IDs are ASCII.
            if tail_only:
                labels[index] = mark + name[1 - width:]
            else:
                head = (width - 1) // 2
                tail = name[head + 1 - width:]
                boundary = tail.find("-")
                if 0 < boundary < len(tail) // 2:
                    tail = tail[boundary:]
                labels[index] = name[:head].rstrip("-") + mark + tail
        groups.setdefault(labels[index], []).append(index)
    # In sorted order, the first difference of each adjacent pair separates the
    # catalog. Use the same positions across groups, even when two groups share a prefix.
    variants = sorted((names[i], i) for group in groups.values() if len(group) > 1 for i in group)
    if not variants:
        return labels
    differences = [len(commonprefix((left[0], right[0]))) for left, right in zip(variants, variants[1:])]
    positions = sorted(set(differences))
    for number, (name, i) in enumerate(variants):
        if len(name) <= width:
            continue
        focus = positions
        if 2 * len(focus) + 1 > width:
            focus = sorted(set(differences[max(0, number - 1):number + 1]))
        take = max(1, (width - 1) // len(focus) - 1)
        end = 0
        parts = []
        for index in focus:
            start = max(0, index - (take - 1) // 2)
            if start >= len(name):
                break
            if start > end:
                parts.append(mark)
            parts.append(name[max(start, end):start + take])
            end = start + take
        if end < len(name):
            parts.append(mark)
        labels[i] = "".join(parts)
    return labels


def _preview_gap_fits(picker: Picker, width: int, rows: int) -> bool:
    """Only pad above the list if every preview leaves room for the gap."""
    limits = max((bool(size) + bool(maximum) for size, maximum in picker.windows), default=0)
    label = tr("Levels") + "  " if picker.model_levels else ""
    return all(len(theme.wrap(label + hint, width)) + limits < rows for hint in set(picker.hints))


def frame_inset(width: int) -> str:
    """Use the same left inset for the prompt and its menus when the frame has room."""
    return " " if width >= 36 else ""


class PickerPage(NamedTuple):
    lines: theme.Fragments
    index: int
    size: int


class PickerLayout:
    """Prepare the columns for one immutable menu. Never cache typed text or a selected page."""

    def __init__(self, picker: Picker, mode: theme.Mode, width: int, *, framed: bool):
        self.picker = picker
        self.mode = mode
        self.framed = framed
        self.language = language()
        self.inset = frame_inset(width) if framed else ""
        self.width = width - len(self.inset)
        self.ellipsis = "…" if mode.unicode else "."
        prefix = "/" if picker.kind == "skill" else ""
        self.labels = [prefix + safe_text(value) for value in picker.values]
        self.hints = [safe_text(hint) for hint in picker.hints]
        self.column = max(map(get_cwidth, self.labels))
        self.digits = len(str(len(picker.values)))
        self.room = self.width - self.column - self.digits - 5
        self.longest_hint = max(map(get_cwidth, self.hints))
        self.compact = self.longest_hint > self.room or any(size for size, _ in picker.windows)
        self.summarize = (self.compact and bool(picker.summaries)
                          and max(map(get_cwidth, picker.summaries)) <= self.room)
        self.rows = self.hints
        self.window_room = 0
        if self.compact and picker.defaults:
            self.rows, self.window_room = _model_rows(picker, self.room)
        elif self.compact:
            self.rows = list(picker.summaries) if self.summarize else [""] * len(self.labels)
        self.spacing = 1 if any(get_cwidth(hint) == self.room for hint in self.rows) else 2
        label_space = self.width - self.digits - 4
        self.fitted = (_model_labels(self.labels, label_space, self.ellipsis)
                       if picker.model_levels and label_space < self.column else self.labels)

    @cached_property
    def pending_label(self) -> str:
        """Keep just the provisional model's label while the user navigates its levels."""
        try:
            index = self.picker.model_ids.index(self.picker.model)
        except ValueError:
            return ""
        return _model_labels(self.picker.model_ids, self.width, self.ellipsis, tail_only=True)[index]

    def matches(self, picker: Picker, mode: theme.Mode, width: int) -> bool:
        return (self.picker is picker and self.mode == mode and self.width + len(self.inset) == width
                and self.language == language())


def picker_lines(picker: Picker, text: str, mode: theme.Mode, width: int, rows: int, *,
                 model_label: str = "", framed: bool = False) -> theme.Fragments:
    layout = PickerLayout(picker, mode, width, framed=framed)
    return picker_page(layout, text, rows, model_label=model_label).lines


def picker_page(layout: PickerLayout, text: str, rows: int, *, model_label: str = "") -> PickerPage:
    """Keep the current row, its purpose and the keyboard prompt in view as the terminal resizes."""
    picker, mode = layout.picker, layout.mode
    inset, width, ellipsis = layout.inset, layout.width, layout.ellipsis
    fragments = [("", inset)] if inset else []
    dot = " " + theme.glyph("dot", mode) + " "

    def line(*parts):
        fragments.extend(fit_fragments(list(parts), width, ellipsis=ellipsis))
        fragments.append(("", "\n" + inset))

    values = picker.values
    matches, levels = picker.preview(text)
    unlisted_auto = not matches and levels == ("auto",)
    choice = next(iter(matches), None if text else picker.pending_model)
    index = picker.position(choice or picker.current) or 0
    focus = values[index]
    step = {"effort-model": "1/2  ", "effort": "2/2  "}.get(picker.kind, "")
    title = tr(picker.title)
    detail = safe_text(picker.model if picker.kind == "effort" else picker.current or word("geral"))
    if picker.effort:
        detail += dot + safe_text(picker.effort)
    labels, hints = layout.labels, layout.hints
    digits, room = layout.digits, layout.room
    longest_hint, compact, summarize = layout.longest_hint, layout.compact, layout.summarize
    # Below 48 columns, use each skill's own width instead of reserving the longest ID.
    narrow_skills = (layout.framed and picker.kind == "skill" and bool(picker.summaries) and compact
                     and not summarize and width >= 34)
    below_list = summarize or narrow_skills or bool(picker.model_levels)
    available = max(1, rows - 5)
    model_line = ""
    if picker.effort and " (" in picker.effort and available >= 4:
        # Keep the sign-in status visible even with a page range in the title.
        page_width = 3 * digits + 4
        if get_cwidth(step + title + dot + picker.effort) + page_width > width:
            model_line = _level_row(safe_text(picker.effort), width)
            detail = ""
            available -= 1
    if narrow_skills and model_label and available >= 10:
        model_line = fit_model_label(safe_text(model_label), width, dot, ellipsis)
        label = tr("Model") + "  "
        if get_cwidth(label + model_line) <= width:
            model_line = label + model_line
        available -= 1
    if picker.kind == "effort" and get_cwidth(step + title + dot + detail) > width:
        title = tr("Effort")
        if available >= 3 and get_cwidth(step + title + dot + detail) > width:
            # Keep the pending model in view until the level is confirmed.
            model_line = layout.pending_label if len(detail) > width else ""
            if not model_line:
                model_line = cut_right(detail, width, left=True, ellipsis=ellipsis)
            detail = ""
            available -= 1
    elif unlisted_auto:
        # Enter applies this shortcut directly to the current model, without a second step.
        step, title = "", tr("Effort")
        page_width = 3 * digits + 4  # Allow for "  N-N/N" before deciding where the model fits.
        if available >= 3 and get_cwidth(title + dot + detail) + page_width > width:
            model_line = fit_model_label(detail, width, dot, ellipsis)
            detail = ""
            available -= 1
    missing_level = ""
    if picker.kind == "effort" and picker.current and picker.current not in values and available >= 3:
        # The first row is a fallback for navigation, not a change to the requested level.
        level = safe_text(picker.current)
        labels_for_level = (tr("Unlisted effort") + "  ", tr("Unlisted") + " ", "! ")
        missing_level = next((label + level for label in labels_for_level if get_cwidth(label + level) <= width), level)
        available -= 1
    # On a very narrow screen keep the full explanation beside its own option.
    indent = " " * (digits + 4 if width >= 32 else 2 if width >= 20 else 0)
    if below_list and width >= 20:
        # Keep a space after #N. Shorten the margin if a full sentence can then fit.
        tight = digits + 2
        if width < 32 or narrow_skills or summarize and width - len(indent) < get_cwidth(hints[index]) <= width - tight:
            indent = " " * tight
    detail_width = width - len(indent)
    description = []
    if compact and (not text or matches):
        description = (_model_detail(layout, index, detail_width) if picker.defaults
                       else theme.wrap(hints[index], detail_width))
    if levels:
        from .model_ui import EFFORT_HINTS

        if unlisted_auto:
            description = theme.wrap("auto  " + tr("Follow Codex settings for the current model."), detail_width)
        elif len(levels) == 1:
            description = theme.wrap(f"{levels[0]}  {tr(EFFORT_HINTS[levels[0]])}", detail_width)
        else:
            description = theme.wrap(tr("Levels") + "  " + ", ".join(levels), detail_width)
    guide = theme.wrap(tr(picker.guide), width) if available >= 8 else []
    if len(guide) > 2:
        guide = []
    if unlisted_auto:
        footer = tr("Changing effort keeps this chat.")
    elif text and (not matches or levels == ()):
        footer = ""
    elif levels or picker.kind == "effort-model":
        footer = tr("Changing effort keeps this chat." if focus == picker.current else
                    "Changing models starts a new chat.")
        if not levels:
            pair = f"{index + 1} {picker.defaults[index] or 'auto'}"
            example = tr(f"Type {pair} to set both.")
            footer = example + "  " + footer
            if get_cwidth(footer) > width:
                footer = shown_usage(f"/effort {pair}")
    else:
        footer = tr({
            "skill": "/skill off  |  /help NAME  |  /help skills",
            "model": "Use /effort to choose a model and reasoning level together.",
            "effort": "Changing models starts a new chat." if picker.current is None else "Changing effort keeps this chat.",
        }[picker.kind])
        if get_cwidth(footer) > width:
            footer = {"skill": "/skill off  |  " + shown_usage("/help skills"),
                      "model": shown_usage("/effort"), "effort": shown_usage("/help effort")}[picker.kind]
    show_footer = bool(footer) and available >= 8 and get_cwidth(footer) <= width
    limit = max(0, available - 2 - len(guide) - int(show_footer))
    if len(description) > limit and picker.kind in {"effort", "skill"}:
        # Reclaim the indent for short windows before cutting off an explanation.
        indent = ""
        description = theme.wrap(safe_text(picker.hints[index]), width)
        if len(description) > limit and picker.kind == "effort" and focus == "auto":
            from .model_ui import EFFORT_HINTS

            description = theme.wrap(tr(EFFORT_HINTS["auto"]), width)
        if len(description) > limit and picker.summaries and limit:
            # A complete short purpose is more useful than a fragment of the full explanation.
            summary = theme.wrap(picker.summaries[index], width)
            if len(summary) <= limit:
                description = [] if summarize or narrow_skills else summary
    if len(description) > limit:
        description = description[:limit]
        if description:
            description[-1] = _fit(description[-1] + ellipsis, width - len(indent), ellipsis=ellipsis)
    # Keep the page size stable when the focused skill's explanation wraps.
    detail_rows = len(description)
    if narrow_skills and detail_rows == 1 and longest_hint > detail_width and limit >= 2:
        detail_rows = 2
    count = max(1, available - 1 - len(guide) - detail_rows - int(show_footer))
    start = max(0, min(index - count // 2, len(values) - count))
    end = min(len(values), start + count)
    visible = str(end) if count == 1 else f"{start + 1}-{end}"
    if count < len(values):
        # Reserve the widest page range before fitting the title and current settings.
        last = str(len(values)) if count == 1 else f"{len(values) - count + 1}-{len(values)}"
        visible = visible.rjust(len(last))
    page = f"  {visible}/{len(values)}" if count < len(values) else ""
    pending = dot + detail if picker.kind == "effort" and detail else ""
    if page and get_cwidth(step + title + page + pending) > width:
        title = tr({"skill": "Skills", "effort": "Effort"}.get(picker.kind, "Model"))
        if get_cwidth(step + title + page + pending) > width:
            step, page = step[:-1], page[1:]
    if detail and get_cwidth(step + title + page + dot + detail) > width:
        if picker.effort:
            detail = tr("Effort") + " " + safe_text(picker.effort)
            if get_cwidth(step + title + page + dot + detail) > width:
                detail = safe_text(picker.effort)
        if picker.kind == "effort" and get_cwidth(step + title + dot + detail) <= width:
            page = ""  # The pending model must stay visible until confirmation.
        elif get_cwidth(step + title + page + dot + detail) > width:
            detail = f"#{values.index(picker.current) + 1}" if narrow_skills and picker.current in values else ""
    if get_cwidth(step + title + page) > width:
        page = ""
    if available > 1:
        suffix = dot + detail if detail else ""
        context = safe_text(model_label) if picker.kind == "skill" and not model_line else ""
        if detail and picker.kind != "skill":
            right = (tr("Model") + "  " if picker.kind == "effort" else "* ") + detail
            space = width - get_cwidth(step + title + page + right)
            if space >= 6:
                suffix = " " * space + right
        gap = width - get_cwidth(step + title + page + suffix + context)
        line(("class:brand", step + title), ("class:muted", page), ("class:accent", suffix),
             ("class:muted", " " * gap + context if context and gap >= 3 else ""))
    if model_line:
        line(("class:accent", model_line))
    if missing_level:
        line(("class:warn", missing_level))
    for part in guide:
        line(("class:muted", part))
    spare = count - len(values)
    preview_rows = available - len(guide) - len(values) - 2  # title and footer
    if guide and spare >= 1 and (not below_list or _preview_gap_fits(picker, detail_width, preview_rows)):
        line()
    for i in range(start, end):
        active = values[i] == picker.current
        selected = values[i] == choice
        marker = theme.glyph("marker", mode) if selected else "*" if active else " "
        style = "class:completion-menu.completion.current" if selected else "class:brand" if active else "class:title"
        if narrow_skills:
            item = f"{marker}{i + 1:>{digits}}. {labels[i]}"
            space = width - get_cwidth(item)
            summary = picker.summaries[i]
            if get_cwidth(summary) >= space:
                summary = tr(SKILL_TAGS.get(values[i], ""))
            line((style, item), ("class:muted", " " * (space - get_cwidth(summary)) + summary))
            continue
        padding = " " * (layout.column - get_cwidth(labels[i]) + layout.spacing)
        row = layout.rows[i]
        hint = padding + row if row and get_cwidth(row) <= room else ""
        label = layout.fitted[i]
        line((style, f"{marker} {i + 1:>{digits}}. {label}"), ("class:muted", hint))
        if i == index and not below_list:
            for part in description:
                line(("class:info", indent + part))
    if below_list and description:
        # Keep the numbered rows in place as the focused explanation changes.
        tag = "" if unlisted_auto else f"#{index + 1}"
        prefix = tag.ljust(len(indent)) if len(tag) < len(indent) else indent
        for part in description:
            line(("class:info", prefix + part))
            prefix = indent
    if show_footer:
        if spare >= 2:
            line()
        line(("class:muted", footer))
    return PickerPage(fragments, index, end - start)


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


def shell_toolbar(width: int, action: str) -> list[tuple[str, str]]:
    """Show only complete RSI commands. Arguments can contain private paths."""
    key = "class:bottom-toolbar.key"
    command = f"anaconda rsi {action}"
    if get_cwidth(command) > width:
        if width >= len("RSI · terminal"):
            return [(key, "RSI"), ("", " · terminal")]
        return [(key, "terminal" if width >= 8 else _fit("RSI", width))]
    parts = [(key, command)]
    space = width - get_cwidth(command)
    for hint in (tr("execute no terminal"), "terminal"):
        needed = get_cwidth(" · " + hint)
        if needed <= space:
            parts.extend([("class:bottom-toolbar.muted", " · "), ("", hint)])
            space -= needed
            break
    return [("", " "), *parts, ("", " ")] if space >= 2 else parts


def choice_toolbar(width: int, number: str, repositories, models) -> list[tuple[str, str]]:
    """Preview the exact numbered entry without accessing the filesystem."""
    choice = numbered_choice(repositories or models, number)
    if choice is None:
        hint = tr("Invalid repository number" if repositories else "Invalid model number")
        return bar([(1, [("", hint if get_cwidth(hint) + 2 <= width else tr("Invalid number"))])], width)
    label = safe_text(shown_path(choice.name) if repositories else choice)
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


def _compact_destination(destination: str) -> str:
    return destination.replace(" · Daybreak Blue", " · Blue")


def _meter_labels(indicator: str) -> tuple[str, ...]:
    """Keep a complete local limit warning even when the token estimate has to go."""
    label = indicator.partition(" | ")[0]
    if not label.endswith("%") and label.endswith(" " + tr("over budget")):
        return label, "Local >100%"
    return (label,)


def question_toolbar(width: int, destination: str, sources: bool, indicator: str) -> list[tuple[str, str]]:
    """Keep the destination and Git state together when a question replaces the idle hints."""
    value = "class:bottom-toolbar.value"
    sep = ("class:bottom-toolbar.muted", " · ")
    git = word("Git on" if sources else "Git off")
    if indicator:
        # Keep the destination and source state together while typing. Reclaim
        # padding, then the token estimate, before dropping the local meter.
        compact = _compact_destination(destination)
        for meter in (indicator, *_meter_labels(indicator)):
            for target in (destination, compact):
                spare = width - get_cwidth(f"{target} {git} {meter}")
                if spare < 0:
                    continue
                gap = sep if spare >= 2 else ("", " ")
                space = "   " if spare >= 4 else " "
                pad = " " if spare >= 6 else ""
                return [("", pad), (value, target), gap, ("", git), ("", space), (value, meter), ("", pad)]
    full = [("", f" {word('Pergunta para')} "), (value, destination), sep, ("", f"{_git_status(sources)} ")]
    if sum(get_cwidth(text) for _, text in full) <= width:
        return full
    status = tr("com fontes Git" if sources else "sem fontes Git")
    if get_cwidth(destination + sep[1] + status) > width:
        status = git
    if get_cwidth(destination + sep[1] + status) > width:
        destination = _compact_destination(destination)
    if get_cwidth(destination + sep[1] + status) > width:
        sep = ("", " ")
    parts = [(value, destination), sep, ("", status)]
    spare = width - sum(get_cwidth(text) for _, text in parts)
    if spare >= 1:
        parts.insert(0, ("", " "))
    if spare >= 2:
        parts.append(("", " "))
    return fit_fragments(parts, width)


def quick_help_lines(width: int, rows: int, *, unicode: bool) -> theme.Fragments:
    """Keep shortcuts above the draft. Never truncate a command or a key's explanation."""
    inset = frame_inset(width)
    room = width - len(inset)
    topic = shown_usage("/help keys")
    title = tr("Quick help")
    parts: theme.Fragments = [("", inset)]
    if get_cwidth(title + "  " + topic) <= room:
        parts.extend([("class:title", title), ("", "  "), ("class:accent", topic)])
    elif get_cwidth(topic) <= room:
        parts.append(("class:accent", topic))
    elif room >= 2:
        parts.append(("class:accent", "F1"))
    parts.append(("", "\n" + inset))
    keys = (
        ("Tab", tr("Complete or cycle matches"), tr("Complete")),
        ("\u2191\u2193" if unicode else "Up/Down", tr("History"), ""),
        ("Ctrl+C", tr("Clear the line or cancel"), tr("Clear line")),
        ("Ctrl+L", tr("Clear screen, keep chat"), tr("Clear screen")),
        ("Ctrl+D", tr("Exit on an empty line"), ""),
        # Keep the menu keys together, below the five shortcuts for the current prompt.
        ("PgUp/PgDn", tr("Page through choices") + "   Ctrl+P/Ctrl+N " + tr("Move one row"), ""),
    )
    # Pick complete labels first. A fixed indent can hide even "Tab Complete".
    visible = []
    column = 8 if unicode else 9
    for key, hint, short in keys:
        if len(visible) >= rows - 6:
            break
        space = room - get_cwidth(key) - 1
        if get_cwidth(hint) > space:
            hint = short
        if hint and get_cwidth(hint) <= space:
            visible.append((key, hint))
            column = min(column, room - get_cwidth(hint))
    for key, hint in visible:
        padding = " " * max(1, column - get_cwidth(key))
        parts.extend([("class:info", key), ("", padding + hint), ("", "\n" + inset)])
    return parts


def idle_toolbar(width: int, destination: str, sources: bool, indicator: str, *, quick_help: bool = False) -> list[tuple[str, str]]:
    """Keep the Git status on the left and complete shortcuts on the right."""
    sep = ("class:bottom-toolbar.muted", " · ")
    key = "class:bottom-toolbar.key"
    shortcuts = [(key, "Tab"), sep, (key, shown_usage("/ajuda"))]
    expanded = [shortcuts[0], ("", " " + word("completar")), *shortcuts[1:]]
    value = "class:bottom-toolbar.value"
    provider = [(value, destination), sep]
    git = [("", word("Git on" if sources else "Git off"))]
    layouts = []
    if indicator:
        status = [(value, indicator)]
        labels = _meter_labels(indicator)
        small = [(value, labels[0])]
        choices = [(key, "/skill")]
        if destination.startswith("codex"):
            choices += [sep, (key, shown_usage("/effort"))]
        help_keys = choices + [sep, (key, shown_usage("/context-window"))]
        compact_provider = [(value, _compact_destination(destination)), sep]
        layouts = [
            (provider + git + [sep] + status, help_keys),
            (git + [sep] + status, help_keys),
            (provider + git + [sep] + status, choices),
            (git + [sep] + status, choices),
            (provider + git + [sep] + small, choices),
            (compact_provider + git + [sep] + small, choices),
            (git + [sep] + small, choices),
            (git + [("", " ")] + small, choices),
        ]
        if len(labels) > 1:
            # An over-budget warning and Git status take precedence over shortcuts.
            warning = git + [("", " "), (value, labels[-1])]
            layouts += [(warning, choices), (warning, choices[:1]), (warning, [])]
        layouts += [(small, choices), (small, choices[:1]), (small, [])]
    layouts += [
        ([*provider, ("", _git_status(sources))], expanded),
        (provider + git, expanded),
        (provider + git, shortcuts),
        (git, shortcuts),
    ]
    for status, keys in layouts:
        room = width - sum(get_cwidth(text) for _, text in status + keys)
        if quick_help and keys and room >= 9:
            keys = [(key, "F1"), sep, *keys]
            room -= 5
        if room == 2 and indicator and keys:
            return [*status, ("", "  "), *keys]
        if room >= 3:
            # Keep two cells between the groups, even if the right margin has to go.
            pad = " " if room > 3 else ""
            return [("", " "), *status, ("", " " * (room - 1 - len(pad))), *keys, ("", pad)]
    return bar([(1, [shortcuts[0]]), (2, [shortcuts[-1]])], width)
