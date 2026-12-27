"""Local, interactive presentation for the ANACONDA terminal."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import sys
from contextlib import contextmanager
from collections.abc import Iterable, Iterator
from itertools import islice

from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.completion import CompleteEvent, Completer, Completion, ConditionalCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, is_done, to_filter
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import DummyHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.utils import get_cwidth

import time

from . import motion, path_completion, prompt_privacy, theme
from ._version import package_version
from .development_intent import request_intent
from .display import safe_text as _safe
from .engineering_context import is_test_path, valid_test_target
from .commands import (COMMANDS, ENGLISH_COMMANDS, ENGLISH_HELP, ENGLISH_TOPICS, HELP_GROUPS, MAX_QUERY_CHARS,
                       PORTUGUESE_NAMES, SKILL_HINTS,
                       SOURCE_PATH_COMMANDS, command_name, english_alias, explicit_command, parse_command, portuguese_name,
                       english_name, rsi_shell_action, search_selector, shown_description, shown_english_help, shown_param)
from .console_hints import (bar, basename, choice_toolbar, cut_right, development_toolbar, fit_fragments, fit_left,
                            idle_toolbar, picker_lines, question_toolbar, welcome_actions, welcome_path)
from .i18n import CHOICES, language, tr, tr_field, usage as shown_usage, word
from .languages import LANGUAGES, language_for
from .choice_ui import Picker
from .model_ui import EFFORT_HINTS, model_by_number
from .console_history import CommandHistory, MenuGuard, ProtectedSession
from .privacy import display_path
from .review import DEFAULT_MODELS, SKILLS


_SUBTITLE = "software engineering and defensive review"
_PLACEHOLDER = "Ask a question or type /skill"
_PLACEHOLDER_SHORT = "Command or question"
_PATH_COMMANDS = SOURCE_PATH_COMMANDS - {"/repo"}
_DEVELOPMENT_OPTION = re.compile(
    r"""(?:--(?:previa|preview)|--(?:corrigir|repair)(?:=|[ \t]+)(?:patch_[0-9a-f]{32}|[0-9a-f]{8})"""
    r"""|--(?:alvo|target|novo|new-file)(?:=|[ \t]+)(?:"[^"]*"|'[^']*'|[^\s'"]+)|--(?:testes|tests)(?:=|[ \t]+)\S+)\s+"""
)


class _ConsoleCompleter(Completer):
    """Complete command names and only caller-supplied inventory paths."""

    def __init__(self, commands: dict[str, str]):
        self.commands = {"/" + name.lstrip("/"): description
                         for name, description in commands.items()}
        self.paths: tuple[str, ...] = ()
        self.load_paths = None  # reads the committed paths when a Tab needs them
        self.menu: path_completion.Menu | None = None
        self._listed_state: path_completion.Listing | None = None
        self.load_names = None  # and the functions of one of them
        self.model_ids: tuple[str, ...] = ()
        self.model_efforts: dict[str, tuple[str, ...]] = {}
        self.current_model: str = ""
        self.picker: Picker | None = None
        self.scope_root = "."

    def matching_commands(self, token: str) -> list[str]:
        """One spelling per command, in the interface language, until the typed prefix asks for another one."""
        prefix = "/" + token.removeprefix("/").casefold()
        matches = [name for name in self.commands if name.casefold().startswith(prefix)]
        if "/help" in self.commands:
            if language() == "pt":
                return [name for name in matches if portuguese_name(name) == name] or matches
            return [name for name in matches if name in ENGLISH_TOPICS] or matches
        return matches

    def get_completions(self, document, complete_event):
        self._listed_state = None
        if prompt_privacy.sensitive_entry(document.text):
            return
        text = document.text_before_cursor
        if self.picker and not text.lstrip().startswith("/"):
            yield from self._picker_completions(self.picker, text.lstrip())
            return
        if re.fullmatch(r"\s*/?[^\s/]*", text):
            token = text.lstrip()
            slash = token.startswith("/") or not token
            for name in self.matching_commands(token):
                candidate = explicit_command(name if slash else name[1:])
                yield Completion(candidate, start_position=-len(token),
                                 display=_safe(candidate), display_meta=_safe(tr(self.commands[name])))
            return

        codex_match = re.fullmatch(r"\s*/?codex\s+(.*)", text, flags=re.IGNORECASE)
        if codex_match:
            argument = codex_match.group(1).lstrip()
            status_match = re.fullmatch(r"login\s+(\S*)", argument, flags=re.IGNORECASE)
            prefix = status_match.group(1) if status_match else argument
            options = ("status",) if status_match else ("login",)
            for option in options:
                if option.startswith(prefix.casefold()):
                    yield Completion(option, start_position=-len(prefix))
            return

        match = re.fullmatch(r"\s*/?(\w+)\s+(.*)", text)
        if not match or command_name(match.group(1)) not in self.commands:
            if complete_event.completion_requested and not text.lstrip().startswith("/"):
                for path, start in path_completion.in_question(self.known_paths(), text):
                    yield Completion(path, start_position=start, display=_safe(path))
            return
        alias = english_alias(match.group(1))
        if alias and alias not in {"/effort", "/skills"} and not text.lstrip().startswith("/"):
            return
        command = command_name(match.group(1))[1:]
        argument = match.group(2).lstrip()
        if command in {"analisar", "buscar", "indexar"}:
            argument = re.sub(r"^(?:--(?:lote|batch|linguagem|language)(?:=| +)\S+ +)+", "", argument)
            if named := re.fullmatch(r"--(?:linguagem|language)(?:=| +)([^ ]*)", argument):
                prefix = named.group(1).rsplit(",", 1)[-1]
                labels = LANGUAGES
                if self.paths and command != "indexar":
                    labels = {language_for(path) for path in self.known_paths()} - {None}
                for label in sorted(labels):
                    value = label.replace(" ", "_")
                    if value.casefold().startswith(prefix.casefold()):
                        yield Completion(value, start_position=-len(prefix), display=label)
                return
        if command in {"implementar", "criar"}:
            if command == "criar" and not text.lstrip().startswith("/"):
                return
            yield from self._development_completions(argument, english=bool(alias), creating=command == "criar")
            return
        if command == "ajuda":
            english = match.group(1).casefold() == "help"
            for name, description in self.commands.items():
                if english and name not in ENGLISH_TOPICS:
                    continue
                candidate = name if argument.startswith("/") else name[1:]
                if candidate.startswith(argument.casefold()):
                    yield Completion(candidate, start_position=-len(argument), display_meta=_safe(tr(description)))
            whole = "all" if english else "tudo"
            if whole.startswith(argument.casefold()):
                yield Completion(whole, start_position=-len(argument), display_meta=tr("Every command with its description"))
            if "english".startswith(argument.casefold()):
                yield Completion("english", start_position=-len(argument), display_meta=tr("English shortcuts"))
            if english:
                if "keys".startswith(argument.casefold()):
                    yield Completion("keys", start_position=-len(argument), display_meta=tr("Keyboard shortcuts and accessibility"))
                return
            groups = set()
            for topic, group in HELP_GROUPS.items():
                if topic.startswith(argument.casefold()) and group not in groups:
                    yield Completion(topic, start_position=-len(argument), display_meta=_safe(group))
                    groups.add(group)
            return
        if command == "login":
            codex_arg = re.fullmatch(r"codex\s+(\S*)", argument, flags=re.IGNORECASE)
            prefix = codex_arg.group(1) if codex_arg else argument
            options = (("entrar", "dispositivo") if codex_arg else
                       ("sign-in", "device", "entrar", "dispositivo", "codex", "claude-code"))
            for option in options:
                if option.startswith(prefix.casefold()):
                    yield Completion(option, start_position=-len(prefix))
            return
        if command == "investigar" and re.fullmatch(r"\S+\s+\S*", argument):  # after CLASSE
            command, argument = "investigar CLASSE", argument.split(maxsplit=1)[1] if len(argument.split()) > 1 else ""
        if command == "esforco" and not re.search(r"\s", argument):
            for effort in ("auto", *self._model_effort_candidates(self.current_model)):
                if effort.startswith(argument.casefold()):
                    yield Completion(effort, start_position=-len(argument), display_meta=tr(EFFORT_HINTS[effort]))
            if argument:
                for model in self.model_ids:
                    if model.casefold().startswith(argument.casefold()):
                        yield Completion(model, start_position=-len(argument), display_meta=tr("Choose effort"))
            return
        if command in {"modelo", "esforco"} and (model_option := re.fullmatch(r"(\S+)\s+(\S*)", argument)):
            yield from self._paired_efforts(*model_option.groups(), include_auto=command == "esforco")
            return
        if command == "compact" and (count := re.fullmatch(r"(?:(?:preview|pr[eé]via)\s+)?(?:keep|manter)\s+([0-9]*)",
                                                           argument, re.I)):
            from .conversation import MAX_PAIRS

            for n in range(MAX_PAIRS + 1):
                if not str(n).startswith(count[1]):
                    continue
                hint = ("Include the latest turn in compaction." if n == 0 else
                        "Keep the latest turn in full (default)." if n == 1 else
                        f"Keep the latest {n} full turns.")
                yield Completion(str(n), start_position=-len(count[1]), display_meta=tr(hint))
            return
        if command == "compact" and (preview := re.match(r"(?:preview|pr[eé]via)\s+", argument, re.I)):
            argument = argument[preview.end():]
            command = "compact preview"
        choices = {"provedor": DEFAULT_MODELS, "daybreak": ("on", "off", "status"), "skill": (*SKILLS, "off"),
                   "compact": ("preview", "keep"), "compact preview": ("keep",),
                   "modelo": self.model_ids,
                   "contexto": ("on", "off"), "config": ("on", "off"), "lentes": ("auto", "off", "cobertura"),
                   "orcamento": ("prever", "tokens"), "limpar": ("manter",),
                   "checkpoint": ("objective", "clear-objective", "objetivo", "sem-objetivo"),
                   "fatiar": ("off",), "caso": ("off",), "investigar": ("off",),
                   "investigar CLASSE": ("criar", "detalhes"), "idioma": CHOICES}
        if alias:
            choices.update(orcamento=("preview", "tokens"), limpar=("keep",), lentes=("auto", "off", "coverage"))
            choices["investigar CLASSE"] = ("create", "details")
        if language() == "pt":
            choices.update({"compact": ("previa", "manter"), "compact preview": ("manter",)})
        if command in choices:
            for option in choices[command]:
                if option.casefold().startswith(argument.casefold()):
                    hint = SKILL_HINTS.get(option, "Return to general assistance.") if command == "skill" else ""
                    if command in {"compact", "compact preview"}:
                        hint = ("Measure the savings without changing history." if option in {"preview", "previa"}
                                else "Choose how many complete turns to keep.")
                    yield Completion(option, start_position=-len(argument), display=_safe(option), display_meta=tr(hint))
        if command == "buscar" and "@" in argument:
            try:
                direction, _, _, path_prefix = search_selector(argument)
            except ValueError:
                return
            if path_prefix is None:
                return
            prefix = path_prefix.replace("\\", "/").casefold()
            available = MAX_QUERY_CHARS - (len(argument) - len(path_prefix))
            candidates = self._path_candidates(direction if direction in {"defs", "imports"} else command, prefix)
            matches = ((path, kind) for path, kind in candidates if len(path) <= available)
            for path, kind in islice(matches, 100):
                yield Completion(path, start_position=-len(path_prefix), display=_safe(path), display_meta=kind)
            return
        if "/" + command not in _PATH_COMMANDS:
            return
        paths = self.known_paths()
        if ":" in argument and (command == "ler" or command == "fatiar" and ".py" not in argument):
            for name, start in path_completion.of_a_file(paths, argument, self.load_names):
                yield Completion(name, start_position=start, display=_safe(name))
        quote = argument[0] if argument.startswith(('"', "'")) else ""
        argument_path, suffix = argument, ":" if command == "fatiar" else ""
        if command in {"ler", "fatiar"}:
            reference_text = argument[:-1] if quote and argument.endswith(quote) else argument
            if reference := re.fullmatch(r"(.+)(:[0-9]*)", reference_text):
                argument_path, suffix = reference.groups()
        prefix = argument_path[1:] if quote else argument_path
        if quote and prefix.endswith(quote):
            prefix = prefix[:-1]
        prefix = prefix.replace("\\", "/").removeprefix("./").casefold()
        for count, (path, kind) in enumerate(path_completion.candidates(paths, command, prefix, self.scope_root), 1):
            delimiter = quote
            if not delimiter and (path.startswith(("'", '"')) or path != path.strip()):
                delimiter = "'" if path.startswith('"') else '"'
            candidate = f"{delimiter}{path}{delimiter}{suffix}"
            yield Completion(candidate, start_position=-len(argument), display=_safe(candidate),
                             display_meta=kind)
            if count == 100:
                break

    def _model_effort_candidates(self, model: str) -> tuple[str, ...]:
        from .codex_models import selectable_efforts
        return selectable_efforts(model, self.model_efforts.get(model, ()))

    def _paired_efforts(self, model: str, prefix: str, *, include_auto: bool) -> Iterator[Completion]:
        if model.isascii() and model.isdecimal():
            model = model_by_number(self.model_ids, model)
            if model is None:
                return
        choices = self._model_effort_candidates(model)
        if include_auto and model in self.model_ids:
            choices = ("auto", *choices)
        for effort in choices:
            if effort.startswith(prefix.casefold()):
                yield Completion(effort, start_position=-len(prefix), display_meta=tr(EFFORT_HINTS[effort]))

    def _picker_completions(self, picker: Picker, text: str) -> Iterator[Completion]:
        """Unprefixed Tab stays in the current list. A slash still opens command completion."""
        if picker.model_levels and (pair := re.fullmatch(r"(\S+)\s+(\S*)", text)):
            for level in picker.paired_levels(*pair.groups()):
                yield Completion(level, start_position=-len(pair[2]), display_meta=tr(EFFORT_HINTS[level]))
            return
        choices = list(zip(picker.values, picker.hints))
        if action := picker.action:
            choices.append((action[0], tr(action[1])))
        for value, hint in choices:
            if value.casefold().startswith(text.casefold()):
                yield Completion(value, start_position=-len(text), display=_safe(value), display_meta=_safe(hint))

    def _development_completions(self, argument: str, *, english: bool, creating: bool) -> Iterator[Completion]:
        position = 0
        repairing = focused = False
        while match := _DEVELOPMENT_OPTION.match(argument, position):
            option = re.sub(r"^(--[a-z-]+)[ \t]+", r"\1=", match.group().strip())
            if creating and option.startswith(("--alvo=", "--target=", "--testes=", "--tests=")):
                return
            if option.startswith(("--corrigir=", "--repair=")):
                if creating or focused or repairing:
                    return
                repairing = True
            elif "=" in option:
                if repairing:
                    return
                focused = True
            if option.startswith(("--testes=", "--tests=")):
                if not all(option.split("=", 1)[1].split(",")):
                    return
            elif "=" in option:
                value = option.split("=", 1)[1]
                value = value[1:-1] if value.startswith(('"', "'")) else value
                if not value.strip() or not value.isprintable():
                    return
            position = match.end()

        current = argument[position:]
        target = re.match(r"--(?:alvo|target)(?:=|[ \t]+)", current)
        tests = re.match(r"--(?:testes|tests)(?:=|[ \t]+)", current)
        path_option = target or tests
        if creating or repairing or path_option is None:
            flags: tuple[str, ...]
            if repairing:
                flags = ("--preview",) if english else ("--previa",)
            elif creating:
                flags = ("--preview", "--new-file=") if english else ("--previa", "--novo=")
            else:
                flags = (("--preview", "--target=", "--new-file=", "--tests=") if english
                         else ("--previa", "--alvo=", "--novo=", "--testes="))
                if not focused:
                    flags += ("--repair=" if english else "--corrigir=",)
            if not current or (current.startswith("--") and "=" not in current):
                for flag in flags:
                    if flag.startswith(current.casefold()):
                        yield Completion(flag, start_position=-len(current))
            return

        value = current[path_option.end():]
        quote = ""
        if target and value.startswith(('"', "'")):
            quote, prefix = value[0], value[1:]
            if quote in prefix:
                if not prefix.endswith(quote) or prefix.count(quote) != 1:
                    return
                prefix = prefix[:-1]
        elif tests:
            if any(char.isspace() for char in value):
                return
            previous, separator, prefix = value.rpartition(",")
            if separator and (not previous or not all(previous.split(","))):
                return
        else:
            if any(char.isspace() or char in "\"'" for char in value):
                return
            prefix = value
        normalized_prefix = prefix.replace("\\", "/").removeprefix("./")

        count = 0
        for path, _ in self._path_candidates("implementar", normalized_prefix.casefold()):
            if (not path.isprintable() or "\\" in path or path.startswith("/")
                    or any(part in {"", ".", ".."} for part in path.split("/"))):
                continue
            if target and is_test_path(path):
                continue
            if tests:
                if not path.endswith(".py") or not is_test_path(path) or not valid_test_target(path):
                    continue
                candidate, start = path, -len(prefix)
            else:
                delimiter = quote
                if delimiter and delimiter in path:
                    continue
                if not delimiter and any(char.isspace() or char in "\"'" for char in path):
                    delimiter = '"' if '"' not in path else "'" if "'" not in path else ""
                    if not delimiter:
                        continue
                candidate, start = f"{delimiter}{path}{delimiter}", -len(value)
            yield Completion(candidate, start_position=start, display=_safe(candidate))
            count += 1
            if count == 100:
                break

    def _path_candidates(self, command: str, prefix: str) -> Iterator[tuple[str, str]]:
        return path_completion.candidates(self.known_paths(), command, prefix, self.scope_root)

    def known_paths(self) -> tuple[str, ...]:
        """The paths of the last index. The first Tab reads them when no index was made."""
        if self.menu is not None:
            self.paths = self.menu.paths()
            self._listed_state = self.menu.listing
        elif self.load_paths is not None and not self.paths:
            self.paths = self.load_paths()
        return self.paths

    def stale_paths(self) -> bool:
        """An open list is traversed without asking the completer for new suggestions."""
        if self.menu is None or self._listed_state is None:
            return False
        self.menu.paths()
        return self.menu.listing != self._listed_state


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
        menu.watch(self._session)
        # Grow only for wrapped input or a completion menu, even in a tall Windows console.
        self._session.app.layout.current_window.dont_extend_height = to_filter(True)
        self._session.default_buffer.on_text_changed += self._ctrl_c.disarm
        self._session.default_buffer.on_text_changed += self._reset_choice_cycle
        self._session.default_buffer.on_cursor_position_changed += self._reset_choice_cycle
        self._session.app.on_reset += self._watch_first_resize
        self._session.app.before_render += self._finish_choice
        self._session.app.before_render += self._update_snake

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

    def _message(self):
        """One context line above the prompt: ``repo · scope · model`` and the active focus if it fits.

        When it does not fit, the model is cut first, then the scope (from the left); the repository
        name stays whole unless it alone is wider than the line.
        """
        mode = self._mode()
        if is_done():  # Keep only the submitted line in terminal scrollback.
            return self._prompt_fragments(mode)
        if self._picker and not self._session.masked and self._picker.accepts(self._session.default_buffer.text):
            lines = picker_lines(self._picker, self._session.default_buffer.text.strip(), mode,
                                 max(1, min(theme.MAX_WIDTH, self._width() - 4)), self._output.get_size().rows,
                                 model_label=self._context[2])
            return [*lines, *self._prompt_fragments(mode)]
        ellipsis = "…" if mode.unicode else "."
        width = max(1, self._width() - 4)
        repo, scope, model = self._context
        root_scope = scope == "."
        scope, model = tr_field("Scope", "root")[1] if root_scope else _safe(scope), _safe(model)
        separator = ("class:muted", " " + theme.glyph("dot", mode) + " ")
        avail = max(1, width - 2)
        name = _safe(basename(str(repo)))  # before escaping: an escape's ``\`` is not a folder
        room = avail - get_cwidth(name) - 3
        line = [("", name)]
        if room >= 2 and (not root_scope or room >= get_cwidth(scope) + 3 + get_cwidth(model)):
            line += [separator, ("", cut_right(scope, room, left=True, ellipsis=ellipsis))]
            room -= get_cwidth(scope) + 3
        if room >= 2 or room >= get_cwidth(model):
            line += [separator, ("class:muted", cut_right(model, room, ellipsis=ellipsis))]
            if self._skill:
                focus = tr(f"Focus {self._skill}")
                if room >= get_cwidth(model) + 3 + get_cwidth(focus):
                    line += [separator, ("class:accent", focus)]
        mark = [("class:accent", theme.glyph("diamond", mode) + " ")]
        return [*mark, *fit_left(line, max(1, width - 2), ellipsis=ellipsis),
                ("", "\n"), *self._prompt_fragments(mode)]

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
                if width < 64:
                    return bar([(1, [(key, arrows)]), (4, [(key, "N+Enter")]),
                                (3, back), (2, [(key, "Esc")])], width)
                controls.append((1, back))
            return bar(controls, width)
        if (self._repository_choices or self._choosing_model) and (number := text.rstrip()).isdecimal():
            if self._repository_choices or number.isascii():
                return choice_toolbar(width, number, self._repository_choices, self._completer.model_ids)
        choose_provider = None
        if self._destination == "claude":
            # A retired checkpoint has no usable destination until the operator picks one.
            choose_provider = bar([(2, [("", word("Escolha") + " "), ("class:bottom-toolbar.key", shown_usage("/provedor"))]),
                                    (1, [("", tr("codex ou claude-code"))])], width)
        if not text:
            return choose_provider or idle_toolbar(width, self._destination, self._sources, self._context_indicator)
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
            parts = [("", " "), ("class:bottom-toolbar.key", f"anaconda rsi {action}"), sep,
                     ("", tr("execute no terminal") + " ")]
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

    def _print(self, text, end="\n"):
        print_formatted_text(text, end=end, output=self._output, style=self._style,
                             color_depth=self._color_depth,
                             include_default_pygments_style=False)

    def _wordmark(self, width: int) -> list[tuple[str, str]]:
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
            prefix = [("class:accent", crow), ("", "\n")]
        head = [*prefix, *brand]
        title_width = brand_width + get_cwidth(version_label)
        subtitle = tr(_SUBTITLE)
        if title_width + 2 + get_cwidth(subtitle) <= width:
            head += [("class:muted", "  " + subtitle + version_label), ("", "\n")]
        else:
            if version_label and title_width <= width:
                head.append(("class:muted", version_label))
            head.append(("", "\n"))
            tail_mode = theme.Mode(rich=mode.rich, color=mode.color, unicode=mode.unicode, width=width)
            subtitle = next((text for text in (subtitle, tr("defensive code review"))
                             if get_cwidth(text) <= width), tr("code review"))
            head += theme.render([theme.Line(subtitle, "muted")], tail_mode)
        rule = theme.glyph("rule", mode) * min(width - 1, motion.RULE_CELLS)
        return head + [("class:muted", rule), ("", "\n")]

    def welcome(self, repo, scope, model, *, provider: str = "codex", after_command: bool = False,
                effort: str | None = None, skill: str | None = None) -> None:
        mode = self._mode()
        wordmark = self._wordmark(mode.width)
        room_for_intro = self._output.get_size().rows - 6  # gap, frame, context, input and toolbar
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
            room_for_intro = self._output.get_size().rows - 6 - sum(text.count("\n") for _, text in title)
            wordmark = wordmark[-1:]
        label = "Repository" if mode.width >= 30 else "Folder"
        room = mode.width - max(6, get_cwidth(label)) - 4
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
            choices.append(("Effort", effort, tr(EFFORT_HINTS[effort])))
        if skill in SKILL_HINTS:
            choices.append(("Focus", skill, tr(SKILL_HINTS[skill])))
        if choices:
            longest = max(get_cwidth(hint) for _, _, hint in choices)
            column = max(get_cwidth(value) for _, value, _ in choices)
            if value_width + 3 + longest <= room:
                column = max(column, value_width)
            for key, value, hint in choices:
                if column + 3 + get_cwidth(hint) <= room:
                    value = value.ljust(column) + "   " + hint
                elif key == "Effort" and shortcut not in model_label and get_cwidth(value + shortcut) <= room:
                    value += shortcut
                if get_cwidth(value) <= room:
                    blocks.append(theme.Field(key, value, indent="  ", data=True))
        fields = theme.render(blocks, mode)
        actions = theme.render([theme.Title("Get started"), *welcome_actions(provider, mode.width)], mode)
        if motion.reduced_motion():
            label = tr("reduced motion")
            still = motion.crow(None, mode) + " " + label
            if get_cwidth(still) > mode.width:
                still = label
            if get_cwidth(still) <= mode.width and sum(value.count("\n") for _, value in wordmark) < room_for_intro:
                wordmark += theme.render([theme.Line(still, "muted")], mode)
        used = sum(value.count("\n") for _, value in wordmark + fields)
        if used > room_for_intro:
            fields = []
        if used + sum(value.count("\n") for _, value in actions) > room_for_intro:
            actions = []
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
        label = f"{model} · {effort}" if effort else model
        self._context = (display_path(str(repo)), display_path(str(scope)), label)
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
