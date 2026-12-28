"""Local, interactive presentation for the ANACONDA terminal."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import sys
from contextlib import contextmanager
from collections.abc import Iterable
from itertools import islice

from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.completion import CompleteEvent, Completion, ConditionalCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, is_done, renderer_height_is_known, to_filter
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import DummyHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import ConditionalContainer, FormattedTextControl, HSplit, Window
from prompt_toolkit.layout.margins import Margin
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.utils import get_cwidth

import time

from . import motion, prompt_privacy, theme
from ._version import package_version
from .development_intent import request_intent
from .display import safe_text as _safe
from .commands import (COMMANDS, ENGLISH_COMMANDS, ENGLISH_HELP, ENGLISH_TOPICS, PORTUGUESE_NAMES, SKILL_HINTS,
                       command_name, english_alias, parse_command, english_name, rsi_shell_action,
                       shown_description, shown_english_help, shown_param)
from .console_completion import _ConsoleCompleter, _DEVELOPMENT_OPTION as _DEVELOPMENT_OPTION, _PATH_COMMANDS
from .console_hints import (bar, basename, choice_toolbar, cut_right, development_toolbar, fit_fragments, fit_left,
                            fit_model_label, frame_inset, idle_toolbar, picker_lines, question_toolbar, quick_help_lines,
                            shell_toolbar, welcome_actions, welcome_links, welcome_path)
from .i18n import language, shown_path, tr, tr_field, usage as shown_usage, word
from .choice_ui import Picker
from .model_ui import EFFORT_HINTS, model_by_number
from .console_history import CommandHistory, MenuGuard, ProtectedSession
from .review import SKILLS


_SUBTITLE = "software engineering and defensive review"
_PLACEHOLDER = "Ask a question or type /skill"
_PLACEHOLDER_SHORT = "Command or question"


CTRL_C_WINDOW = 2.0  # seconds between two Ctrl+C on an empty prompt that end the session
_CTRL_C_HINT = "Press Ctrl+C again or Ctrl+D to exit."


class _CtrlC:
    """Ctrl+C clears typed text; on an empty prompt the first touch warns and a second one in time exits."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.armed_at: float | None = None

    def press(self, *, has_text: bool) -> str:
        if has_text:
            self.armed_at = None
            return "clear"
        now = self._clock()
        if self.armed_at is not None and now - self.armed_at <= CTRL_C_WINDOW:
            self.armed_at = None
            return "exit"
        self.armed_at = now
        return "warn"

    def disarm(self, *_):
        self.armed_at = None


def _field_separator(event) -> bool:
    # A console can deliver a pasted Tab before its value. Keep a separator after a
    # sensitive label so the privacy check still sees two fields on the next edit.
    buffer = event.current_buffer
    if prompt_privacy.ends_in_field(buffer.document.text_before_cursor):
        buffer.insert_text("\t")
        return True
    return False


def _console_bindings(ctrl_c: _CtrlC, menu: MenuGuard | None = None) -> KeyBindings:
    bindings = KeyBindings()

    @bindings.add("tab")
    def _(event):
        # A path like token_parser.py must never turn "token<Tab>value" into a single word.
        if _field_separator(event) or menu is not None and menu.cancelled:
            return
        buffer = event.current_buffer
        if buffer.complete_state:
            if menu is not None and menu.stale_paths():
                buffer.cancel_completion()
            else:
                buffer.complete_next()
            return
        # These candidates are local. Resolve an unambiguous Tab before a queued Enter
        # or argument can turn the unfinished command into a provider question.
        matches = buffer.completer.get_completions(buffer.document, CompleteEvent(completion_requested=True))
        first = list(islice(matches, 2))
        if len(first) == 1:
            buffer.apply_completion(first[0])
        elif first:
            buffer.start_completion(insert_common_part=True)

    @bindings.add("c-c")
    def _(event):
        buffer = event.app.current_buffer
        action = ctrl_c.press(has_text=bool(buffer.text))
        if action == "clear":
            buffer.text = ""  # notify the privacy guard, including when another paste is already queued
            buffer.reset()
        elif action == "exit":
            event.app.exit(exception=KeyboardInterrupt())
        else:
            event.app.invalidate()  # the empty prompt shows the hint

    return bindings


class _InputMargin(Margin):
    """Reserve the space between a wrapped question and the right edge of its frame."""

    def __init__(self, inset):
        self.inset = inset

    def get_width(self, get_ui_content):
        return len(self.inset())

    def create_margin(self, window_render_info, width, height):
        return []


class _ConsoleUI:
    inline_choices = True

    def __init__(self, commands: dict[str, str], *, input=None, output=None, clock=time.monotonic):
        self._output = output if output is not None else get_app_session().output
        self._color_depth = ColorDepth.DEPTH_1_BIT if os.environ.get("NO_COLOR") else None
        self._style = theme.style_for(self._color_depth is not None)
        self._completer = _ConsoleCompleter(commands)
        self._context: tuple[object, object, object] = ("", "", "")
        self._skill: str | None = None
        self._destination = "codex"
        self._sources = False
        self._context_indicator = ""
        self._choosing_model = False
        self._picker: Picker | None = None
        self._choice_cycle: tuple[tuple[str, ...], int] | None = None
        self._repository_choices: tuple[Path, ...] = ()
        self._failed = False
        self._intro_played = False
        self._animation: asyncio.Task[None] | None = None
        self._frame = 0
        self._ctrl_c = _CtrlC(clock)
        self._start_editor(input, CommandHistory())

    def _start_editor(self, source, history) -> None:
        menu = MenuGuard(self._completer.stale_paths)
        bindings = _console_bindings(self._ctrl_c, menu)
        self._choice_bindings(bindings)
        self._session = ProtectedSession(
            message=self._message,
            prompt_continuation=lambda width, line, wrap: " " * width if self._inset() else "",
            completer=ConditionalCompleter(self._completer, Condition(lambda: not self._session.masked)),
            complete_while_typing=False,
            history=history,
            style=self._style,
            color_depth=self._color_depth,
            show_frame=~is_done,
            placeholder=self._placeholder,
            bottom_toolbar=self._toolbar,
            reserve_space_for_menu=4,
            key_bindings=bindings,
            input=source,
            output=self._output,
        )
        # Show the same keys until PromptSession knows the cursor position and draws its toolbar.
        layout = self._session.app.layout
        shortcuts = Window(FormattedTextControl(self._toolbar, style="class:bottom-toolbar.text"),
                           style="class:bottom-toolbar", height=1)
        fallback = ~is_done & ~renderer_height_is_known & Condition(self._picker_visible)
        layout.container = HSplit([layout.container, ConditionalContainer(shortcuts, filter=fallback)])
        menu.watch(self._session)
        self._quick_help = False
        self._help_bindings(bindings, menu)
        # Grow only for wrapped input or a completion menu, even in a tall Windows console.
        editor = self._session.app.layout.current_window
        editor.dont_extend_height = to_filter(True)
        editor.right_margins = [_InputMargin(self._inset)]
        self._session.default_buffer.on_text_changed += self._ctrl_c.disarm
        self._session.default_buffer.on_text_changed += self._reset_choice_cycle
        self._session.default_buffer.on_cursor_position_changed += self._reset_choice_cycle
        self._session.app.on_reset += self._watch_first_resize
        self._session.app.before_render += self._finish_choice
        self._session.app.before_render += self._update_snake

    def _can_show_help(self) -> bool:
        buffer = self._session.default_buffer
        return (not self._session.masked and self._picker is None and not self._choosing_model
                and not self._repository_choices and self._session.app.current_buffer is buffer
                and buffer.complete_state is None)

    def _hide_help(self, _) -> None:
        self._quick_help = False

    def _help_bindings(self, bindings: KeyBindings, menu: MenuGuard) -> None:
        @bindings.add("f1", filter=Condition(self._can_show_help))
        def toggle(event):
            if not menu.cancelled:
                self._ctrl_c.disarm()
                self._quick_help = not self._quick_help

        # A queued Enter must never submit the draft when the guide is open.
        active = Condition(lambda: self._quick_help and self._can_show_help())
        for key in ("escape", "enter", "c-j"):
            bindings.add(key, filter=active, eager=key == "escape")(self._hide_help)

        def after_key(_):
            if self._quick_help and (self._ctrl_c.armed_at is not None or not self._can_show_help()):
                self._quick_help = False

        session = self._session
        session.app.key_processor.after_key_press += after_key
        session.default_buffer.on_text_changed += self._hide_help
        session.default_buffer.on_cursor_position_changed += self._hide_help
        session.app.on_reset += self._hide_help

    def _watch_first_resize(self, app) -> None:
        """Catch an idle resize before prompt_toolkit establishes its polling baseline."""
        interval = app.terminal_size_polling_interval
        if interval is None or not app.is_running:
            return
        initial = app.output.get_size()

        async def check_first_size():
            await asyncio.sleep(interval)
            if app.output.get_size() != initial:
                app.invalidate()

        app.create_background_task(check_first_size())

    def _finish_choice(self, app) -> None:
        """Keep commands and their named results in scrollback, without the menu keystrokes."""
        if app.is_done:
            entry = self._session.default_buffer.text.strip()
            first = entry.partition(" ")[0]
            picker = self._picker
            action = picker.action if picker else None
            app.erase_when_done = picker is not None and picker.accepts(entry) and (
                not entry or first.isdecimal() or bool(picker.matches(first))
                or (picker.kind == "effort-model" and bool(picker.preview(entry)[1]))
                or (action is not None and entry.casefold() == action[0]))

    def _choosing(self) -> bool:
        buffer = self._session.default_buffer
        return (self._picker is not None and not self._session.masked and not buffer.complete_state
                and self._session.app.current_buffer is buffer and not buffer.text.lstrip().startswith("/"))

    def _reset_choice_cycle(self, _):
        self._choice_cycle = None

    def _choice_bindings(self, bindings: KeyBindings) -> None:
        active = Condition(self._choosing)

        @bindings.add("tab", filter=active)
        @bindings.add("s-tab", filter=active)
        def cycle(event):
            """Keep local completions in the picker so its explanations stay visible."""
            buffer = event.current_buffer
            # A completed built-in skill such as redirect-credentials can end in a field name.
            # Only a Tab-inserted, unedited option belongs to this cycle.
            if not self._choice_cycle and _field_separator(event):
                return
            if buffer.document.text_after_cursor:
                return
            back = event.key_sequence[-1].key == "s-tab"
            if self._choice_cycle:
                options, previous = self._choice_cycle
                index = (previous + (-1 if back else 1)) % len(options)
                completion = Completion(options[index], start_position=-len(options[previous]))
            else:
                matches = list(buffer.completer.get_completions(buffer.document, CompleteEvent(completion_requested=True)))
                if not matches:
                    return
                options = tuple(item.text for item in matches)
                index = len(options) - 1 if back else 0
                completion = matches[index]
            buffer.apply_completion(completion)
            self._choice_cycle = (options, index) if len(options) > 1 else None

        @bindings.add("up", filter=active)
        @bindings.add("down", filter=active)
        def move(event):
            buffer = event.current_buffer
            items = self._picker.values
            step = 1 if event.key_sequence[-1].key == "down" else -1
            if self._picker.model_levels and (pair := re.fullmatch(r"(\S+)\s+(\S*)", buffer.text.lstrip())):
                model, prefix = pair.groups()
                levels = self._picker.paired_levels(model)
                if prefix.casefold() in levels:
                    value = levels[(levels.index(prefix.casefold()) + step) % len(levels)]
                elif matches := self._picker.paired_levels(model, prefix):
                    value = matches[0 if step == 1 else -1]
                else:
                    return
                buffer.document = Document(f"{model} {value}")
                return
            text = buffer.text.strip()
            if text and not text.isdecimal() and text not in items:
                matches = self._picker.matches(text)
                if matches:
                    value = matches[0 if step == 1 else -1]
                    buffer.document = Document(str(items.index(value) + 1))
                return
            value = (model_by_number(items, text) or text) if text else self._picker.pending_model or self._picker.current
            index = items.index(value) if value in items else (-1 if step == 1 else 0)
            buffer.document = Document(str((index + step) % len(items) + 1))

        @bindings.add("escape", filter=active)
        @bindings.add("c-c", filter=active)
        def cancel(event):
            event.current_buffer.reset()
            event.app.exit(result="")

        @bindings.add("backspace", filter=Condition(
            lambda: self._choosing() and self._picker.kind == "effort" and not self._session.default_buffer.text))
        def back(event):
            event.app.exit(result="back")

    def _update_snake(self, app) -> None:
        """Check the rendered buffer because Ctrl+C resets it without a text change event."""
        if app.is_done or not self._session.default_buffer.text:
            if self._animation is not None:
                self._animation.cancel()
                self._animation = None
        elif self._animation is None or self._animation.done():
            if not motion.reduced_motion() and not motion.in_ci():
                self._frame = 0
                self._animation = app.create_background_task(self._animate_prompt())

    async def _animate_prompt(self) -> None:
        while True:
            await asyncio.sleep(motion.INTERVAL)
            self._frame += 1
            self._session.app.invalidate()

    def _width(self) -> int:
        return max(1, self._output.get_size().columns)

    def _mode(self) -> theme.Mode:
        try:
            encoding = self._output.encoding()
        except (AttributeError, OSError, ValueError):
            encoding = None
        return theme.Mode(rich=True, unicode=theme.supports_glyphs(encoding),
                          width=max(theme.MIN_WIDTH, min(self._width(), theme.MAX_WIDTH)))

    def _prompt_fragments(self, mode: theme.Mode) -> list[tuple[str, str]]:
        arrow = theme.glyph("prompt", mode)
        prompt = ("class:warn", "! " + arrow + " ") if self._failed else ("class:prompt", arrow + " ")
        # Reserve the same cells for the resting bird and the moving snake.
        bird = motion.crow(None, mode)
        width = self._width()
        compact = width < 4 + get_cwidth(bird + " " + prompt[1] + _PLACEHOLDER_SHORT)
        if compact:
            bird = bird[::2]
        if get_cwidth(bird + " " + prompt[1]) + 1 > width - 2:
            return [prompt]
        if not is_done() and self._session.default_buffer.text:
            frame = self._frame if self._animation is not None else 0
            return [*motion.snake_frame(frame, mode, compact=compact), ("", " "), prompt]
        return [("class:accent", bird + " "), prompt]

    def _inset(self) -> str:
        return "" if is_done() else frame_inset(self._width() - 4)

    def _picker_visible(self) -> bool:
        return (self._picker is not None and not self._session.masked
                and self._picker.accepts(self._session.default_buffer.text))

    def _message(self):
        """Keep the active context above the editor, or replace it with the open picker."""
        mode = self._mode()
        if is_done():  # Keep only the submitted line in terminal scrollback.
            return self._prompt_fragments(mode)
        if self._quick_help and self._can_show_help():
            lines = quick_help_lines(max(1, self._width() - 4), self._output.get_size().rows, unicode=mode.unicode)
            return [*lines, *self._prompt_fragments(mode)]
        if self._picker_visible():
            lines = picker_lines(self._picker, self._session.default_buffer.text.strip(), mode,
                                 max(1, min(theme.MAX_WIDTH, self._width() - 4)), self._output.get_size().rows,
                                 model_label=self._context[2], framed=True)
            return [*lines, *self._prompt_fragments(mode)]
        return [*self._context_header(mode, self._context, self._skill), *self._prompt_fragments(mode)]

    def _context_values(self, repo, scope, model, effort):
        label = f"{model} {theme.glyph('dot', self._mode())} {effort}" if effort else model
        return shown_path(str(repo)), shown_path(str(scope)), label

    def _context_header(self, mode, context, skill):
        """Keep the model and level together. Put the focus below them if the line is full."""
        ellipsis = "…" if mode.unicode else "."
        inset = self._inset()
        width = max(1, self._width() - 4 - len(inset))
        repo, scope, model = context
        focus = tr(f"Focus {skill}") if skill else ""
        root_scope = scope == "."
        scope, model = tr_field("Scope", "root")[1] if root_scope else _safe(scope), _safe(model)
        separator = ("class:muted", " " + theme.glyph("dot", mode) + " ")
        avail = max(1, width - 2)
        name = _safe(basename(str(repo)))  # before escaping: an escape's ``\`` is not a folder
        room = avail - get_cwidth(name) - 3
        line = [("", name)]
        if room >= 2 and (not root_scope or room >= get_cwidth(scope) + 3 + get_cwidth(model)):
            shown = cut_right(scope, room, left=True, ellipsis=ellipsis)
            line += [separator, ("", shown)]
            room -= get_cwidth(shown) + 3
        rows = self._output.get_size().rows
        second = ""
        model_id, _, level = model.partition(separator[1])
        compact = model_id + (" " + level if level else "")
        # A lone model at the root keeps the one-line prompt when there is
        # room for a readable prefix, as in fit_model_label. Keep active pairs intact.
        compact_root = root_scope and not (level or focus) and room >= 5
        # Reserve the compact title and five rows for the frame, draft and toolbar.
        header_rows = rows - 6
        if model and not compact_root and header_rows >= 2 and room < get_cwidth(compact):
            # Keep a long path above the pair. In a narrower frame put the level
            # beside the folder and give the model ID a line of its own.
            second = model
            if level and (root_scope and room >= get_cwidth(level) or get_cwidth(compact) > avail):
                place = avail - get_cwidth(level) - 3
                if place >= 4:
                    line = [*fit_left(line, place, ellipsis=ellipsis), separator, ("class:muted", level)]
                    second = model_id
        elif room >= 2 or room >= get_cwidth(model):
            line += [separator, ("class:muted", fit_model_label(model, room, separator[1], ellipsis))]
            if focus and room >= get_cwidth(model) + 3 + get_cwidth(focus):
                line += [separator, ("class:accent", focus)]
                focus = ""
        mark = ("class:accent", inset + theme.glyph("diamond", mode) + " ")
        lines = [fit_left(line, avail, ellipsis=ellipsis)]
        if second:
            lines.append([("class:muted", fit_model_label(second, avail, separator[1], ellipsis))])
        free_rows = header_rows - len(lines)
        # At eight rows keep a lone model on its compact row. An active
        # model/effort pair already reserves up to two rows at this height.
        if focus and free_rows > 0 and (level or header_rows >= 3):
            label = next((text for text in (focus, f"/{skill}", skill) if get_cwidth(text) <= avail), None)
            if label:
                lines.append([("class:accent", label)])
            elif free_rows >= 2:
                start, dash, end = skill.rpartition("-")
                split = [f"/{start}-", f" {end}"]
                if dash and all(get_cwidth(text) <= avail for text in split):
                    lines.extend([("class:accent", part)] for part in split)
        elif focus and free_rows >= 0:
            # Share spare cells without taking space from the active model or path.
            for row in reversed(lines):
                space = avail - get_cwidth("".join(text for _, text in row)) - get_cwidth(separator[1])
                label = next((text for text in (focus, f"/{skill}") if get_cwidth(text) <= space), None)
                if label:
                    row.extend([separator, ("class:accent", label)])
                    break
        header = [mark, *lines[0]]
        for row in lines[1:]:
            header += [("", "\n" + inset + "  "), *row]
        return [*header, ("", "\n" + inset)]

    def _placeholder(self):
        """Fit the hint after the prompt, keeping the frame within the terminal width."""
        if is_done():
            return []
        mode = self._mode()
        prompt_width = sum(get_cwidth(text) for _, text in self._prompt_fragments(mode))
        available = max(0, self._width() - 4 - prompt_width)
        if self._ctrl_c.armed_at is not None:
            hints = (_CTRL_C_HINT, "Press Ctrl+D to exit", "Ctrl+D", "^D")
        elif self._picker:
            hints = ("Type a number or name", "Name or number", "N+Enter")
        elif self._choosing_model or self._repository_choices:
            kind = "repository" if self._repository_choices else "model"
            hints = (f"Type a {kind} number and press Enter", "Number + Enter", "N+Enter")
        else:
            hints = (_PLACEHOLDER, _PLACEHOLDER_SHORT, "Ask")
        return [("class:muted", next((hint for hint in map(tr, hints) if get_cwidth(hint) <= available), ""))]

    def mark_error(self, failed: bool = True) -> None:
        """The next prompt arrow turns ``warn`` after a failed command and back after a good one."""
        self._failed = failed

    def _toolbar(self):
        width = self._width()
        if self._session.masked:
            return bar([(1, [("class:warn", tr("Possible sensitive data. Press Ctrl+C to clear this line."))])], width)
        sep = ("class:bottom-toolbar.muted", " · ")
        if self._quick_help and self._can_show_help():
            close = "Esc / Enter" if width >= 20 else "Esc"
            return bar([(2, [("class:bottom-toolbar.key", close)]), (1, [("", tr("Back"))])], width)
        text = self._session.default_buffer.text.lstrip()
        if self._picker and self._picker.accepts(text):
            paired = bool(self._picker.model_levels) and " " in text
            text = text.rstrip()
            if text.isdecimal() and model_by_number(self._picker.values, text) is None:
                return bar([(1, [("class:warn", tr("Invalid number"))])], width)
            key = "class:bottom-toolbar.key"
            arrows = "↑↓" if self._mode().unicode else "Up/Down"
            matches, levels = self._picker.preview(text)
            cancel = (3, [(key, "Esc"), ("", " " + tr("Cancel") if width >= 48 else "")])
            if levels is not None:
                if not levels:
                    hint = "No matching level" if len(matches) == 1 else "Choose a model"
                    return bar([(4, [("class:warn", tr(hint))]), cancel], width)
                matches = levels
            if text and not matches and self._picker.model_levels and command_name(text.split()[0]) not in COMMANDS:
                return bar([(4, [("class:warn", tr("No matching model"))]), cancel], width)
            if text and not matches and (action := self._picker.action):
                name, purpose = action
                if name.startswith(text.casefold()):
                    button, label = ("Enter", tr(purpose)) if name == text.casefold() else ("Tab", name)
                    return bar([(4, [(key, button), ("", " " + label)]), cancel], width)
                if command_name(text.split()[0]) not in COMMANDS:
                    hint = "No matching skill" if self._picker.kind == "skill" else "No matching level"
                    return bar([(4, [("class:warn", tr(hint))]), cancel], width)
            if len(matches) > 1:
                return bar([(2, [(key, arrows), ("", " " + tr("Move"))]),
                            (4, [(key, "Tab"), ("", " " + tr("Next match"))]),
                            cancel], width)
            move = ("Tab", tr("Next")) if self._choice_cycle else (arrows, tr("Levels" if paired else "Move"))
            select = "Select"
            if self._picker.kind == "effort-model" and levels is None:
                select = "Choose effort" if width >= 32 else "Next"
            controls = [(2, [(key, move[0]), ("", " " + move[1])]),
                        (4, [(key, "Enter" if text else "N+Enter"), ("", " " + tr(select))]),
                        cancel]
            if not text:
                controls.insert(1, (1, [(key, "Tab"), ("", " " + tr("Complete"))]))
            if self._picker.kind == "effort" and not text:
                back = [(key, "Backspace"), ("", " " + tr("Back"))]
                if width < 34:
                    keys = [(key, "N+Enter"), ("", " ")]
                    if width >= 23:
                        keys.extend([(key, "Backspace"), ("", " ")])
                    return bar([(1, [(key, arrows)]), (2, [*keys, (key, "Esc")])], width)
                full = bar([*controls, (1, back)], width)
                if (key, "Backspace") in full:
                    return full
                return bar([(1, [(key, arrows)]), (4, [(key, "N+Enter")]),
                            (3, back), (2, [(key, "Esc")])], width)
            shortcuts = bar(controls, width)
            if (key, move[0]) not in shortcuts:
                # On narrow terminals keep the keys together before dropping navigation.
                return bar([(priority, parts[:1]) for priority, parts in controls], width)
            return shortcuts
        if (self._repository_choices or self._choosing_model) and (number := text.rstrip()).isdecimal():
            if self._repository_choices or number.isascii():
                return choice_toolbar(width, number, self._repository_choices, self._completer.model_ids)
        choose_provider = None
        if self._destination == "claude":
            # A retired checkpoint has no usable destination until the operator picks one.
            choose_provider = bar([(2, [("", word("Escolha") + " "), ("class:bottom-toolbar.key", shown_usage("/provedor"))]),
                                    (1, [("", tr("codex ou claude-code"))])], width)
        if not text:
            return choose_provider or idle_toolbar(width, self._destination, self._sources, self._context_indicator,
                                                   quick_help=self._can_show_help())
        words = text.split(maxsplit=2)
        name = command_name(words[0])
        alias = english_alias(words[0])
        codex_action = words[1].casefold() if name == "/codex" and len(words) > 1 else None
        parsed = None
        if name in COMMANDS or name == "/anaconda":
            # The first word alone cannot distinguish "achados" from "achados importantes?".
            try:
                parsed = parse_command(text)
            except ValueError:
                pass  # Incomplete or shell-only command: keep the local hints below.
            else:
                if parsed is None or (parsed[0] == "/perguntar" and parsed[1]):
                    name = alias = None
                else:
                    name = parsed[0]
        if len(text) <= 4096 and not text.startswith(("/", "-")) and (intent := request_intent(text, parsed)):
            return development_toolbar(width, intent.action, self._context_indicator)
        if choose_provider and name in {"/perguntar", "/implementar", "/plano", "/privacidade", "/auditar"}:
            return choose_provider
        if name in _PATH_COMMANDS and not self._completer.paths and self._completer.load_paths is None and " " in text:
            key = alias or name
            param = ENGLISH_COMMANDS[alias][1] if alias else shown_param(name)
            hint = tr("Run /index to complete paths with Tab" if alias else "Tab completa caminhos depois de /indexar")
            if get_cwidth(f" {key} {param} · {hint} ") > width:
                hint = tr("Tab after /index" if alias else "Tab após /indexar")
            return bar([(1, [("class:bottom-toolbar.key", key), ("", " " + param)]),
                         (2, [("", hint)])], width)
        if alias or name in COMMANDS:
            typed = "/" + words[0].removeprefix("/").casefold()
            key = alias or (typed if typed in ENGLISH_HELP else PORTUGUESE_NAMES.get(name, name))
            if alias or key in ENGLISH_HELP:
                param, description = shown_english_help(key)
            else:
                param, description = shown_param(name), shown_description(name)
                if language() == "en":
                    param, description = shown_english_help(english_name(name))
            parts = [("", " "), ("class:bottom-toolbar.key", _safe(key))]
            if param:
                parts.append(("", " " + _safe(param)))
            used = sum(get_cwidth(value) for _, value in parts)
            if used > width:
                # A complete help command is more useful than half an argument list.
                english = alias or key in ENGLISH_HELP
                topic = ("/help " if english else "/ajuda ") + key
                if get_cwidth(topic) + 2 > width:
                    if get_cwidth(key) + 1 > width:
                        return fit_fragments([("class:bottom-toolbar.key", "/skill" if name == "/skill" else "/help")], width)
                    return fit_fragments(parts[:2], width)
                return bar([(1, [("", tr("Usage" if english else "Uso"))]),
                             (2, [("class:bottom-toolbar.key", topic)])], width)
            hints = [("", _safe(tr(description)))]
            if name == "/orcamento":
                unit = tr("UTF-8 bytes" if alias else "bytes UTF-8")
                preview = "preview TEXT" if alias else "prever TEXTO"
                hints += [("", f"{unit} · {preview}"), ("", unit)]
            elif name in _PATH_COMMANDS and (self._completer.paths or self._completer.load_paths):
                hints.append(("class:bottom-toolbar.key", "Tab"))
            room = width - used - get_cwidth(sep[1]) - 1
            for style, hint in hints:
                if get_cwidth(hint) <= room:
                    parts += [sep, (style, hint + " ")]
                    break
        elif codex_action == "logout":
            parts = [("", " " + tr("Command unavailable")), sep, ("class:bottom-toolbar.key", "codex login"),
                     ("", " [status] ")]
        elif codex_action == "login":
            parts = [("", " "), ("class:bottom-toolbar.key", "codex login"), ("", " [status]"), sep,
                     ("", tr("sign in or check login status") + " ")]
        elif name and (action := rsi_shell_action(name, text[len(words[0]):])):
            return shell_toolbar(width, action)
        elif name and text.startswith(("/", "-")):
            matches = self._completer.matching_commands(name)
            if matches:
                action = " " + word("complete" if matches[0] in ENGLISH_TOPICS else "completar")
                parts = [("", " "), ("class:bottom-toolbar.key", "Tab"), ("", action), sep,
                         ("", _safe("  ".join(matches[:4])) + " ")]
            else:
                parts = [("", " " + tr("Unknown command")), sep,
                         ("class:bottom-toolbar.key", shown_usage("/help")), ("", " ")]
        elif choose_provider:
            return choose_provider
        else:
            return question_toolbar(width, self._destination, self._sources, self._context_indicator)
        return fit_fragments(parts, width)

    def _claim_terminal(self) -> None:
        motion.finish_pending(getattr(self._output, "stdout", None))

    def _print(self, text, end="\n"):
        self._claim_terminal()
        print_formatted_text(text, end=end, output=self._output, style=self._style,
                             color_depth=self._color_depth,
                             include_default_pygments_style=False)

    def _wordmark(self, width: int, *, compact: bool = False) -> list[tuple[str, str]]:
        mode = self._mode()
        version = package_version()
        version_label = f"  v{_safe(version)}" if version else ""
        brand = [(f"class:scale.{index * 4 // 7} bold", letter) for index, letter in enumerate("ANACONDA")]
        crow = theme.glyph("crow", mode)
        # Older Windows consoles can spend a cell on the emoji's joiner.
        brand_width = max(5, get_cwidth(crow)) + len(" ANACONDA")
        if brand_width <= width:
            prefix = [("class:accent", crow + " ")]
        else:
            prefix = [] if compact else [("class:accent", crow), ("", "\n")]
        head = [*prefix, *brand]
        title_width = brand_width + get_cwidth(version_label)
        subtitle = tr(_SUBTITLE)
        if title_width + 2 + get_cwidth(subtitle) <= width:
            head += [("class:muted", "  " + subtitle + version_label), ("", "\n")]
        else:
            if version_label and title_width <= width:
                head.append(("class:muted", version_label))
            head.append(("", "\n"))
            if not compact:
                tail_mode = theme.Mode(rich=mode.rich, color=mode.color, unicode=mode.unicode, width=width)
                subtitle = next((text for text in (subtitle, tr("defensive code review"))
                                 if get_cwidth(text) <= width), tr("code review"))
                head += theme.render([theme.Line(subtitle, "muted")], tail_mode)
        rule = theme.glyph("rule", mode) * min(width - 1, motion.RULE_CELLS)
        return head + [("class:muted", rule), ("", "\n")]

    def welcome(self, repo, scope, model, *, provider: str = "codex", after_command: bool = False,
                effort: str | None = None, skill: str | None = None, notices=()) -> None:
        def intro_room():
            # The session prints these localized notices immediately above the prompt.
            notice_lines = theme.render_text(notices, theme.mode()).count("\n") if notices else 0
            context = self._context_values(repo, scope, model, effort)
            header = self._context_header(self._mode(), context, skill if skill in SKILLS else None)
            header_rows = sum(text.count("\n") for _, text in header)
            return self._output.get_size().rows - 5 - header_rows - notice_lines  # gap, frame, input and toolbar

        mode = self._mode()
        room_for_intro = intro_room()
        # Prefer the model, active choices and a shortcut row over a second title line.
        context_rows = 3 + bool(effort) + bool(skill)
        wordmark = self._wordmark(mode.width, compact=room_for_intro < context_rows + 4)
        if after_command or room_for_intro < 4:
            # Keep the command result in view. The prompt already carries the current context.
            self._print(FormattedText(wordmark[:-2]))
            return
        live = theme.mode()
        live = theme.Mode(rich=live.rich, color=live.color, unicode=mode.unicode, width=mode.width)
        if not self._intro_played and motion.intro_allowed(live):
            self._intro_played = True
            title = wordmark[:-2]
            self._print(FormattedText(title), end="")
            self._play_intro(live)
            # The terminal may have resized during the animation. Lay out the remaining content now.
            mode = self._mode()
            room_for_intro = intro_room() - sum(text.count("\n") for _, text in title)
            wordmark = wordmark[-1:]
        label = "Repository" if mode.width >= 30 else "Folder"
        room = mode.width - max(6, get_cwidth(tr(label))) - 4
        blocks = [
            theme.Field(label, welcome_path(repo, room, mode), indent="  ", data=True),
            theme.Field("Scope", "root" if scope == "." else welcome_path(scope, room, mode), indent="  ", data=scope != "."),
        ]
        model_label = f"{_safe(model)} {theme.glyph('dot', mode)} {_safe(provider)}"
        value_width = get_cwidth(model_label)
        shortcut = "   " + shown_usage("/effort")
        if provider == "codex" and get_cwidth(model_label + shortcut) <= room:
            model_label += shortcut
            purpose = "  " + tr("Change model and reasoning")
            if get_cwidth(model_label + purpose) <= room:
                model_label += purpose
        if get_cwidth(model_label) <= room:
            blocks.append(theme.Field("Model", model_label, indent="  ", data=True))
        else:
            blocks += [theme.Spans((("label", "  " + tr("Model")), ("muted", f" {theme.glyph('dot', mode)} "),
                                    ("", provider))), theme.Line("    " + _safe(model))]
        choices = []
        if provider == "codex" and effort in EFFORT_HINTS:
            # Persistent already has a full cost, duration and cancellation notice.
            hint = "" if effort == "persistent" and notices else tr(EFFORT_HINTS[effort])
            choices.append(("Effort", effort, hint))
        if skill in SKILL_HINTS:
            choices.append(("Focus", skill, tr(SKILL_HINTS[skill])))
        if choices:
            longest = max(get_cwidth(hint) for _, _, hint in choices)
            column = max(get_cwidth(value) for _, value, _ in choices)
            if value_width + 3 + longest <= room:
                column = max(column, value_width)
            for key, value, hint in choices:
                if hint and column + 3 + get_cwidth(hint) <= room:
                    value = value.ljust(column) + "   " + hint
                elif key == "Effort" and shortcut not in model_label and get_cwidth(value + shortcut) <= room:
                    value += shortcut
                if get_cwidth(value) <= room:
                    blocks.append(theme.Field(key, value, indent="  ", data=True))
        fields = theme.render(blocks, mode)
        used = sum(value.count("\n") for _, value in wordmark)
        field_rows = sum(value.count("\n") for _, value in fields)
        if len(wordmark) > 2 and used + field_rows == room_for_intro:
            # Give the last row to the shortcuts instead of the decorative rule.
            wordmark = wordmark[:-2]
            used -= 1
        if used + field_rows > room_for_intro:
            fields = []
        else:
            used += field_rows
        if motion.reduced_motion() and used + 1 < room_for_intro:
            label = tr("reduced motion")
            still = motion.crow(None, mode) + " " + label
            if get_cwidth(still) > mode.width:
                still = label
            if get_cwidth(still) <= mode.width:
                wordmark += theme.render([theme.Line(still, "muted")], mode)
                used += 1
        actions = theme.render([theme.Title("Get started"), *welcome_actions(provider, mode.width)], mode)
        if used + sum(value.count("\n") for _, value in actions) > room_for_intro:
            actions = []
            if used < room_for_intro:
                show_effort = provider == "codex" and not any(shortcut in text for _, text in fields)
                actions = welcome_links(provider, mode.width - 1, effort=show_effort)
                if actions and used + 1 < room_for_intro:
                    actions.insert(0, ("", "\n"))
        self._print(FormattedText(wordmark + fields + actions))

    def _play_intro(self, m: theme.Mode) -> None:
        """Draw the opening rule. Ctrl+C skips to the static line at the current width."""
        width = m.width
        frames = motion.intro_frames(width, m)

        def draw(index: int) -> None:
            nonlocal width, frames
            columns = self._width()
            if columns != width:
                width = columns
                frames = motion.intro_frames(width, m)
            self._output.write_raw("\r")
            self._output.erase_end_of_line()
            self._print(FormattedText(frames[index]), end="")

        try:
            for index in range(len(frames) - 1):
                draw(index)
                time.sleep(motion.INTRO_INTERVAL)
        except KeyboardInterrupt:
            pass
        finally:
            draw(-1)

    def read(self, repo, scope, model, paths: Iterable[str] = (), *, provider: str = "codex",
             sources: bool = False, blue: bool = False, scope_root: str = ".", model_ids: Iterable[str] = (),
             model_efforts: dict[str, tuple[str, ...]] | None = None, effort: str | None = None,
             context_indicator: str = "", skill: str | None = None, choosing_model: bool = False,
             repository_choices: tuple[Path, ...] = (), load_paths=None, load_names=None, menu=None,
             picker: Picker | None = None) -> str:
        self._claim_terminal()
        self._context = self._context_values(repo, scope, model, effort)
        self._destination = _safe(provider) + (" · Daybreak Blue" if blue else "")
        self._sources = sources
        self._context_indicator = tr(context_indicator)
        self._skill = skill if skill in SKILLS else None
        self._completer.menu = menu
        if menu is not None:
            load_paths, load_names = menu.paths, menu.names
        self._completer.paths, self._completer.load_paths, self._completer.load_names = tuple(paths), load_paths, load_names
        self._completer.model_ids = tuple(model_ids)
        self._choosing_model = choosing_model and bool(self._completer.model_ids)
        self._picker = self._completer.picker = picker
        self._choice_cycle = None
        self._repository_choices = repository_choices
        self._completer.model_efforts = dict(model_efforts or {})
        self._completer.current_model = model
        self._completer.scope_root = scope_root
        self._ctrl_c.disarm()
        accepted = False
        try:
            # On Windows the first Up key may arrive before the initial render loads history.
            line = self._session.prompt(pre_run=self._session.default_buffer.load_history_if_not_yet_loaded)
            if self._session.rejects(line):
                del line
                raise prompt_privacy.SensitivePrompt()
            accepted = True
            return line
        finally:
            self._quick_help = False
            self._session.history.again = ""
            if self._session.forget_sensitive_input():
                # Typeahead belongs to the terminal. Drop a rejected or interrupted
                # paste, but keep commands queued after a successful correction.
                if not accepted:
                    _drop_typed_ahead(self._session.input)
                self._start_editor(self._session.input, self._session.history)

    def bring_back(self, line: str) -> bool:
        """Offer a line that did not run to the up arrow of the next prompt, and say whether it needed that."""
        return self._session.history.bring_back(line)

    def confirm(self, prompt: str) -> str:
        """A one-line answer read like the command prompt (native keys); Ctrl+C cancels with ``""``.

        ``input()`` after a prompt_toolkit session could leave Ctrl+C as a literal ``^C`` in the
        Windows console and keep collecting lines; this reader never does.
        """
        bindings = KeyBindings()

        @bindings.add("tab")
        def _(event):
            _field_separator(event)

        @bindings.add("c-c")
        def _(event):
            event.app.exit(exception=KeyboardInterrupt())

        self._claim_terminal()
        session = ProtectedSession(key_bindings=bindings, history=DummyHistory(), input=self._session.input,
                                   output=self._output, style=self._style, color_depth=self._color_depth)
        _drop_typed_ahead(self._session.input)
        try:
            lines = theme.wrap(_safe(prompt), max(theme.MIN_WIDTH, self._width() - 5))
            answer = session.prompt("\n".join(lines))
            return "" if session.discard or session.rejects(answer) else answer
        except KeyboardInterrupt:
            self._print(FormattedText([("class:muted", "^C")]))
            return ""
        finally:
            if session.forget_sensitive_input():
                _drop_typed_ahead(session.input)

    def clear_history(self) -> None:
        self._start_editor(self._session.input, CommandHistory())

    def write(self, text: object) -> None:
        self._print(_safe(text, keep_newlines=True))


def _drop_typed_ahead(source) -> None:
    """Discard keys pending in either the editor or the terminal before changing input modes."""
    if source is not None:
        from prompt_toolkit.input.typeahead import clear_typeahead
        clear_typeahead(source)
    if not interactive_terminal():
        return
    try:
        if os.name == "nt":
            import msvcrt
            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except Exception:  # noqa: BLE001 - termios.error is not an OSError; the prompt still asks for the exact words
        pass


def _console_input():
    """On Windows, read decoded key records (``ReadConsoleInputW``), never VT text.

    Windows Terminal/ConPTY may encode keys in win32-input-mode
    (``CSI Vk;Sc;Uc;Kd;Cs;Rc _``). prompt_toolkit's VT reader does not decode that,
    so typed text and Enter reached the prompt as ``[65;30;97;1;32;1_``. The native
    reader gets the console's own key records in every mode. Elsewhere: the default.
    """
    if sys.platform != "win32":
        return None
    from .windows_input import native_input
    return native_input()


_ACTIVE: _ConsoleUI | None = None


@contextmanager
def active(console: _ConsoleUI | None):
    """Route consent prompts (``ask``) through ``console`` while it runs the session."""
    global _ACTIVE
    previous, _ACTIVE = _ACTIVE, console
    try:
        yield console
    finally:
        _ACTIVE = previous


def discard_pending_input() -> None:
    """Keep queued lines out of a private question and the next ordinary prompt."""
    _drop_typed_ahead(_ACTIVE._session.input if _ACTIVE is not None else None)


def ask(prompt: str) -> str:
    """Read a confirmation: through the running console, else ``input()`` (scripts, pipes, tests)."""
    prompt = tr(prompt)
    if _ACTIVE is not None:
        return _ACTIVE.confirm(prompt)
    return prompt_privacy.read_line(prompt)


_SHORT_YES = frozenset({"s", "y", "ok", "si", "sí", "ss", "sin", "oui", "ja"})


def agreed(prompt: str, *also: str) -> bool:
    """Whether the person typed the word that the prompt asks for, in either language. A letter asks once more, instead of losing the request."""
    answer = ask(prompt).strip().casefold()
    if _ACTIVE is not None and answer in _SHORT_YES:
        answer = ask("Type the whole word yes (Enter cancels): ").strip().casefold()
    return answer in {"yes", "sim", *also}


def interactive_terminal() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def interactive_console(commands: dict[str, str]) -> _ConsoleUI | None:
    """Create a visual prompt only when both streams support interaction."""
    if not interactive_terminal() or os.environ.get("TERM", "").strip().casefold() == "dumb":
        return None
    return _ConsoleUI(commands, input=_console_input())
