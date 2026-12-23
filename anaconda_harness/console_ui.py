"""Local, interactive presentation for the ANACONDA terminal."""
from __future__ import annotations

import asyncio
import os
from pathlib import PurePosixPath
import re
import sys
from collections import deque
from contextlib import contextmanager
from collections.abc import Iterable, Iterator
from itertools import islice

from prompt_toolkit import PromptSession
from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.enums import DEFAULT_BUFFER
from prompt_toolkit.filters import has_focus, is_done, to_filter
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import History
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.utils import get_cwidth

import time

from . import motion, theme
from ._version import package_version
from .display import safe_text as _safe
from .commands import (COMMANDS, ENGLISH_COMMANDS, HELP_GROUPS, PORTUGUESE_NAMES, SOURCE_PATH_COMMANDS, command_name,
                       english_alias, explicit_command, first_steps, parse_command, rsi_shell_action, shown_description,
                       shown_param)
from .privacy import display_path
from .review import DEFAULT_MODELS, SKILLS


_SUBTITLE = "revisão defensiva de código"
_PLACEHOLDER = "Digite um comando ou uma pergunta"
_PLACEHOLDER_SHORT = "Comando ou pergunta"
_PATH_COMMANDS = SOURCE_PATH_COMMANDS - {"/repo"}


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


def _fit_fragments(fragments: list[tuple[str, str]], width: int, *, ellipsis: str = "…") -> list[tuple[str, str]]:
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


def _fit_left(fragments: list[tuple[str, str]], width: int, *, ellipsis: str = "…") -> list[tuple[str, str]]:
    """Fit one line of styled, already-safe fragments, cutting from the left behind ``…``."""
    if get_cwidth("".join(text for _, text in fragments)) <= width:
        return list(fragments)
    result, used = [], 1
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


def _cut_right(text: str, room: int, *, left: bool = False, ellipsis: str = "…") -> str:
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


def _basename(path: str) -> str:
    return re.split(r"[\\/]+", path.rstrip("\\/"))[-1] or path


def _welcome_path(path, room: int, mode: theme.Mode) -> str:
    """Keep the end of a long path, starting at a directory boundary when possible."""
    value = _safe(display_path(str(path)))
    mark = "…" if mode.unicode else "."
    if get_cwidth(value) <= room:
        return value
    tail = _cut_right(value, max(1, room), left=True, ellipsis=mark)
    boundary = re.search(r"[\\/]", tail)
    return mark + tail[boundary.start():] if boundary else tail


def _welcome_actions(provider: str, width: int):
    """One row per action. Keep the command intact before adding optional hints."""
    commands = [usage for usage, _ in first_steps(provider)]
    column = max(map(get_cwidth, commands)) + 4
    claude = provider == "claude-code"
    hints = ("Conferir sessão" if claude else "Entrar no ChatGPT",
             "Análise local", "Enviar pergunta", "Ver exemplos")
    if width >= column + 32:
        hints = ("Conferir acesso ao Claude Code" if claude else "Entrar no ChatGPT pelo Codex",
                 "Revisar Python sem enviar código", "Perguntar ao modelo", "Ver comandos e exemplos")
    show_hints = width >= column + max(map(get_cwidth, hints))
    for usage, hint in zip(commands, hints):
        name, _, args = usage.partition(" ")
        parts = [("", "  "), ("accent", name)]
        if args:
            parts.append(("muted", " " + args))
        if show_hints:
            parts.append(("", " " * (column - 2 - get_cwidth(usage)) + hint))
        yield theme.Spans(tuple(parts))


def _bar(segments: list[tuple[int, list[tuple[str, str]]]], width: int) -> list[tuple[str, str]]:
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
    return _fit_fragments(join(segments), width)


class _ConsoleCompleter(Completer):
    """Complete command names and only caller-supplied inventory paths."""

    def __init__(self, commands: dict[str, str]):
        self.commands = {"/" + name.lstrip("/"): description
                         for name, description in commands.items()}
        self.paths: tuple[str, ...] = ()
        self.scope_root = "."

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if re.fullmatch(r"\s*/?[^\s/]*", text):
            token = text.lstrip()
            slash = token.startswith("/") or not token
            for name, description in self.commands.items():
                candidate = name if slash else name[1:]
                if candidate.casefold().startswith(token.casefold()):
                    candidate = explicit_command(candidate)
                    yield Completion(candidate, start_position=-len(token),
                                     display=_safe(candidate), display_meta=_safe(description))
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
            return
        alias = english_alias(match.group(1))
        if alias and not text.lstrip().startswith("/"):
            return
        command = command_name(match.group(1))[1:]
        argument = match.group(2).lstrip()
        if command == "ajuda":
            for name, description in self.commands.items():
                candidate = name if argument.startswith("/") else name[1:]
                if candidate.startswith(argument.casefold()):
                    yield Completion(candidate, start_position=-len(argument), display_meta=_safe(description))
            if "english".startswith(argument.casefold()):
                yield Completion("english", start_position=-len(argument), display_meta="English shortcuts")
            groups = set()
            for topic, group in HELP_GROUPS.items():
                if topic.startswith(argument.casefold()) and group not in groups:
                    yield Completion(topic, start_position=-len(argument), display_meta=_safe(group))
                    groups.add(group)
            return
        if command == "login":
            codex_arg = re.fullmatch(r"codex\s+(\S*)", argument, flags=re.IGNORECASE)
            prefix = codex_arg.group(1) if codex_arg else argument
            options = ("entrar", "dispositivo") if codex_arg else ("entrar", "dispositivo", "codex", "claude-code")
            for option in options:
                if option.startswith(prefix.casefold()):
                    yield Completion(option, start_position=-len(prefix))
            return
        if command == "investigar" and re.fullmatch(r"\S+\s+\S*", argument):  # after CLASSE
            command, argument = "investigar CLASSE", argument.split(maxsplit=1)[1] if len(argument.split()) > 1 else ""
        choices = {"provedor": DEFAULT_MODELS, "daybreak": ("on", "off", "status"), "skill": (*SKILLS, "off"),
                   "contexto": ("on", "off"), "config": ("on", "off"), "lentes": ("auto", "off", "cobertura"),
                   "orcamento": ("prever", "tokens"), "limpar": ("manter",), "checkpoint": ("objetivo", "sem-objetivo"),
                   "fatiar": ("off",), "caso": ("off",), "investigar": ("off",),
                   "investigar CLASSE": ("criar", "detalhes")}
        if alias:
            choices.update(orcamento=("preview", "tokens"), limpar=("keep",), lentes=("auto", "off", "coverage"))
            choices["investigar CLASSE"] = ("create", "details")
        if command in choices:
            for option in choices[command]:
                if option.startswith(argument.casefold()):
                    yield Completion(option, start_position=-len(argument))
        if "/" + command not in _PATH_COMMANDS:
            return
        quote = argument[0] if argument.startswith(('"', "'")) else ""
        argument_path, suffix = argument, ":" if command == "fatiar" else ""
        if command in {"ler", "fatiar"}:
            reference_text = argument[:-1] if quote and argument.endswith(quote) else argument
            if reference := re.fullmatch(r"(.+)(:[0-9]*)", reference_text):
                argument_path, suffix = reference.groups()
        prefix = argument_path[1:] if quote else argument_path
        if quote and prefix.endswith(quote):
            prefix = prefix[:-1]
        prefix = prefix.replace("\\", "/").casefold()
        for count, (path, kind) in enumerate(self._path_candidates(command, prefix), 1):
            delimiter = quote
            if not delimiter and (path.startswith(("'", '"')) or path != path.strip()):
                delimiter = "'" if path.startswith('"') else '"'
            candidate = f"{delimiter}{path}{delimiter}{suffix}"
            yield Completion(candidate, start_position=-len(argument), display=_safe(candidate),
                             display_meta=kind)
            if count == 100:
                break

    def _path_candidates(self, command: str, prefix: str) -> Iterator[tuple[str, str]]:
        seen_folders = set()
        for path in self.paths:
            if not path.replace("\\", "/").casefold().startswith(prefix):
                continue
            if command == "fatiar" and not path.casefold().endswith((".py", ".java")):
                continue
            if display_path(path) != path or _safe(path) != path:
                continue
            if command == "escopo":
                for parent in reversed(PurePosixPath(path).parents[:-1]):
                    if not parent.is_relative_to(self.scope_root):
                        continue
                    folder = str(parent)
                    if not folder.casefold().startswith(prefix) or folder in seen_folders:
                        continue
                    if display_path(folder) == folder and _safe(folder) == folder:
                        seen_folders.add(folder)
                        yield folder, "pasta"
            yield path, ""


# Commands whose arguments are paths, IDs or class names: their whole line returns with the arrows.
# Never questions, searches, patches, decisions, login or anything else that may carry text or a secret.
_HISTORY_WITH_ARGUMENTS = frozenset({
    "/analisar", "/escopo", "/ler", "/lentes", "/investigar", "/ajuda", "/repo", "/relatorio", "/findings",
    "/fatiar", "/indexar", "/plano", "/privacidade", "/arquitetura", "/historico"})
_HISTORY_MAX_CHARS = 120


def _history_line(string: str) -> str | None:
    """The line kept in arrow history, or None: a command alone, or a safe command with its arguments."""
    line = string.strip()
    if not line or len(line) > _HISTORY_MAX_CHARS or "\n" in line or "\r" in line:
        return None
    words = line.split(maxsplit=1)
    if len(words) == 1:
        return explicit_command(line) if len(line) <= 40 and command_name(line) in COMMANDS else None
    try:
        parsed = parse_command(line)
    except ValueError:
        return None
    return line if parsed is not None and parsed[0] in _HISTORY_WITH_ARGUMENTS else None


class _CommandHistory(History):
    """One bounded navigation buffer. Questions and arguments of other commands stay out of arrow history."""

    def __init__(self):
        super().__init__()
        self._commands = deque(maxlen=64)

    def store_string(self, string):
        line = _history_line(string)
        if line is not None and (not self._commands or self._commands[-1] != line):
            self._commands.append(line)

    def append_string(self, string):
        self.store_string(string)

    def get_strings(self):
        return list(self._commands)

    def load_history_strings(self):
        return reversed(tuple(self._commands))

    async def load(self):
        for command in self.load_history_strings():
            yield command


CTRL_C_WINDOW = 2.0  # seconds between two Ctrl+C on an empty prompt that end the session
_CTRL_C_HINT = "Ctrl+C de novo em seguida, ou Ctrl+D, encerra a sessão."  # no deadline promised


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


def _console_bindings(ctrl_c: _CtrlC) -> KeyBindings:
    bindings = KeyBindings()

    @bindings.add("tab", filter=has_focus(DEFAULT_BUFFER))
    def _(event):
        buffer = event.current_buffer
        if buffer.complete_state:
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
            buffer.reset()
        elif action == "exit":
            event.app.exit(exception=KeyboardInterrupt())
        else:
            event.app.invalidate()  # the empty prompt shows the hint

    return bindings


class _ConsoleUI:
    def __init__(self, commands: dict[str, str], *, input=None, output=None, clock=time.monotonic):
        self._output = output if output is not None else get_app_session().output
        self._color_depth = ColorDepth.DEPTH_1_BIT if os.environ.get("NO_COLOR") else None
        self._style = theme.style_for(self._color_depth is not None)
        self._completer = _ConsoleCompleter(commands)
        self._context: tuple[object, object, object] = ("", "", "")
        self._destination = "codex"
        self._sources = False
        self._failed = False
        self._intro_played = False
        self._animation: asyncio.Task[None] | None = None
        self._frame = 0
        self._ctrl_c = _CtrlC(clock)
        self._session = PromptSession(
            message=self._message,
            completer=self._completer,
            complete_while_typing=False,
            history=_CommandHistory(),
            style=self._style,
            color_depth=self._color_depth,
            show_frame=~is_done,
            placeholder=self._placeholder,
            bottom_toolbar=self._toolbar,
            reserve_space_for_menu=4,
            key_bindings=_console_bindings(self._ctrl_c),
            input=input,
            output=self._output,
        )
        # Grow only for wrapped input or a completion menu, even in a tall Windows console.
        self._session.app.layout.current_window.dont_extend_height = to_filter(True)
        self._session.default_buffer.on_text_changed += self._ctrl_c.disarm
        self._session.app.before_render += self._update_snake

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
        """One context line above the prompt: ``repo · escopo · modelo``.

        When it does not fit, the model is cut first, then the scope (from the left); the repository
        name stays whole unless it alone is wider than the line.
        """
        mode = self._mode()
        if is_done():  # Keep only the submitted line in terminal scrollback.
            return self._prompt_fragments(mode)
        ellipsis = "…" if mode.unicode else "."
        width = max(1, self._width() - 4)
        repo, scope, model = self._context
        root_scope = scope == "."
        scope, model = "raiz" if root_scope else _safe(scope), _safe(model)
        separator = ("class:muted", " " + theme.glyph("dot", mode) + " ")
        avail = max(1, width - 2)
        name = _safe(_basename(str(repo)))  # before escaping: an escape's ``\`` is not a folder
        room = avail - get_cwidth(name) - 3
        line = [("", name)]
        if room >= 2 and (not root_scope or room >= get_cwidth(scope) + 3 + get_cwidth(model)):
            line += [separator, ("", _cut_right(scope, room, left=True, ellipsis=ellipsis))]
            room -= get_cwidth(scope) + 3
        if room >= 2 or room >= get_cwidth(model):
            line += [separator, ("class:muted", _cut_right(model, room, ellipsis=ellipsis))]
        mark = [("class:accent", theme.glyph("diamond", mode) + " ")]
        return [*mark, *_fit_left(line, max(1, width - 2), ellipsis=ellipsis),
                ("", "\n"), *self._prompt_fragments(mode)]

    def _placeholder(self):
        """Fit the hint after the prompt, keeping the frame within the terminal width."""
        if is_done():
            return []
        mode = self._mode()
        prompt_width = sum(get_cwidth(text) for _, text in self._prompt_fragments(mode))
        available = max(0, self._width() - 4 - prompt_width)
        if self._ctrl_c.armed_at is not None:
            hints = (_CTRL_C_HINT, "Ctrl+C de novo para sair", "Ctrl+D sai", "^D")
        else:
            hints = (_PLACEHOLDER, _PLACEHOLDER_SHORT, "Pergunte")
        return [("class:muted", next((hint for hint in hints if get_cwidth(hint) <= available), ""))]

    def mark_error(self, failed: bool = True) -> None:
        """The next prompt arrow turns ``warn`` after a failed command and back after a good one."""
        self._failed = failed

    def _idle_toolbar(self, width: int, state: str):
        """Keep the Git status on the left and complete shortcuts on the right."""
        sep = ("class:bottom-toolbar.muted", " · ")
        key = "class:bottom-toolbar.key"
        shortcuts = [(key, "Tab"), sep, (key, "/ajuda")]
        expanded = [shortcuts[0], ("", " completar"), *shortcuts[1:]]
        provider = [("class:bottom-toolbar.value", self._destination), sep]
        git = [("", "Git on" if self._sources else "Git off")]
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
        return _bar([(1, [shortcuts[0]]), (2, [shortcuts[-1]])], width)

    def _toolbar(self):
        width = self._width()
        sep = ("class:bottom-toolbar.muted", " · ")
        state = "ativas" if self._sources else "desativadas"
        text = self._session.default_buffer.text.lstrip()
        choose_provider = None
        if self._destination == "claude":
            # A retired checkpoint has no usable destination until the operator picks one.
            choose_provider = _bar([(2, [("", "Escolha "), ("class:bottom-toolbar.key", "/provedor")]),
                                    (1, [("", "codex ou claude-code")])], width)
        if not text:
            return choose_provider or self._idle_toolbar(width, state)
        words = text.split(maxsplit=2)
        name = command_name(words[0])
        alias = english_alias(words[0])
        codex_action = words[1].casefold() if name == "/codex" and len(words) > 1 else None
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
        if choose_provider and name in {"/perguntar", "/implementar", "/plano", "/privacidade", "/auditar"}:
            return choose_provider
        if name in _PATH_COMMANDS and not self._completer.paths and " " in text:
            key = alias or name
            param = ENGLISH_COMMANDS[alias][1] if alias else shown_param(name)
            hint = ("Run /indexar to complete paths with Tab" if alias
                    else "Tab completa caminhos depois de /indexar")
            if get_cwidth(f" {key} {param} · {hint} ") > width:
                hint = "Tab after /indexar" if alias else "Tab após /indexar"
            return _bar([(1, [("class:bottom-toolbar.key", key), ("", " " + param)]),
                         (2, [("", hint)])], width)
        if alias or name in COMMANDS:
            key = alias or PORTUGUESE_NAMES.get(name, name)
            if alias:
                _, param, description = ENGLISH_COMMANDS[alias]
            else:
                param, description = shown_param(name), shown_description(name)
            parts = [("", " "), ("class:bottom-toolbar.key", _safe(key))]
            if param:
                parts.append(("", " " + _safe(param)))
            used = sum(get_cwidth(value) for _, value in parts)
            if used > width:
                # A complete help command is more useful than half an argument list.
                topic = ("/help " if alias else "/ajuda ") + key
                if get_cwidth(topic) + 2 > width:
                    return _fit_fragments(parts[:2], width)
                return _bar([(1, [("", "Usage" if alias else "Uso")]),
                             (2, [("class:bottom-toolbar.key", topic)])], width)
            hints = [("", _safe(description))]
            if name == "/orcamento":
                unit = "UTF-8 bytes" if alias else "bytes UTF-8"
                preview = "preview TEXT" if alias else "prever TEXTO"
                hints += [("", f"{unit} · {preview}"), ("", unit)]
            elif name in _PATH_COMMANDS and self._completer.paths:
                hints.append(("class:bottom-toolbar.key", "Tab"))
            room = width - used - get_cwidth(sep[1]) - 1
            for style, hint in hints:
                if get_cwidth(hint) <= room:
                    parts += [sep, (style, hint + " ")]
                    break
        elif codex_action == "logout":
            parts = [("", " Comando indisponível"), sep, ("class:bottom-toolbar.key", "codex login"),
                     ("", " [status] ")]
        elif codex_action == "login":
            parts = [("", " "), ("class:bottom-toolbar.key", "codex login"), ("", " [status]"), sep,
                     ("", "iniciar login ou consultar autenticação ")]
        elif name in {"/rsi", "/anaconda"} and (action := rsi_shell_action(name, text[len(words[0]):])):
            parts = [("", " "), ("class:bottom-toolbar.key", f"anaconda rsi {action}"), sep,
                     ("", "execute no terminal ")]
        elif name and text.startswith(("/", "-")):
            matches = [cmd for cmd in self._completer.commands if cmd.startswith(name)]
            if matches:
                parts = [("", " "), ("class:bottom-toolbar.key", "Tab"), ("", " completar"), sep,
                         ("", _safe("  ".join(matches[:4])) + " ")]
            else:
                parts = [("", " Comando local desconhecido"), sep,
                         ("class:bottom-toolbar.key", "/ajuda"), ("", " ")]
        elif choose_provider:
            return choose_provider
        else:
            parts = [("", " Pergunta para "), ("class:bottom-toolbar.value", self._destination), sep,
                     ("", "fontes Git " + state + " ")]
            if get_cwidth("".join(text for _, text in parts)) > width:
                destination = self._destination
                sources = "com fontes Git" if self._sources else "sem fontes Git"
                if get_cwidth(destination + sep[1] + sources) > width:
                    sources = "Git on" if self._sources else "Git off"
                if get_cwidth(destination + sep[1] + sources) > width:
                    destination = destination.replace(" · Daybreak Blue", " · Blue")
                parts = [("class:bottom-toolbar.value", destination), sep, ("", sources)]
                spare = width - get_cwidth("".join(text for _, text in parts))
                if spare >= 1:
                    parts.insert(0, ("", " "))
                if spare >= 2:
                    parts.append(("", " "))
        return _fit_fragments(parts, width)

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
        if title_width + 2 + get_cwidth(_SUBTITLE) <= width:
            head += [("class:muted", "  " + _SUBTITLE + version_label), ("", "\n")]
        else:
            if version_label and title_width <= width:
                head.append(("class:muted", version_label))
            head.append(("", "\n"))
            tail_mode = theme.Mode(rich=mode.rich, color=mode.color, unicode=mode.unicode, width=width)
            subtitle = _SUBTITLE if get_cwidth(_SUBTITLE) <= width else "revisão de código"
            head += theme.render([theme.Line(subtitle, "muted")], tail_mode)
        rule = theme.glyph("rule", mode) * min(width - 1, motion.RULE_CELLS)
        return head + [("class:muted", rule), ("", "\n")]

    def welcome(self, repo, scope, model, *, provider: str = "codex", after_command: bool = False) -> None:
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
        label = "Repositório" if mode.width >= 30 else "Pasta"
        room = mode.width - max(6, get_cwidth(label)) - 4
        blocks = [
            theme.Field(label, _welcome_path(repo, room, mode), indent="  "),
            theme.Field("Escopo", "raiz" if scope == "." else _welcome_path(scope, room, mode), indent="  "),
        ]
        model_label = f"{_safe(model)} {theme.glyph('dot', mode)} {_safe(provider)}"
        if get_cwidth(model_label) <= room:
            blocks.append(theme.Field("Modelo", model_label, indent="  "))
        else:
            blocks += [theme.Spans((("label", "  Modelo"), ("muted", f" {theme.glyph('dot', mode)} "),
                                    ("", provider))), theme.Line("    " + _safe(model))]
        fields = theme.render(blocks, mode)
        actions = theme.render([theme.Title("Para começar"), *_welcome_actions(provider, mode.width)], mode)
        if motion.reduced_motion():
            still = motion.crow(None, mode) + " sem animação"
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
             sources: bool = False, blue: bool = False, scope_root: str = ".") -> str:
        self._context = (display_path(str(repo)), display_path(str(scope)), model)
        self._destination = _safe(provider) + (" · Daybreak Blue" if blue else "")
        self._sources = sources
        self._completer.paths = tuple(paths)
        self._completer.scope_root = scope_root
        self._ctrl_c.disarm()
        return self._session.prompt()

    def confirm(self, prompt: str) -> str:
        """A one-line answer read like the command prompt (native keys); Ctrl+C cancels with ``""``.

        ``input()`` after a prompt_toolkit session could leave Ctrl+C as a literal ``^C`` in the
        Windows console and keep collecting lines; this reader never does.
        """
        bindings = KeyBindings()

        @bindings.add("c-c")
        def _(event):
            event.app.exit(exception=KeyboardInterrupt())

        session = PromptSession(key_bindings=bindings, input=self._session.input, output=self._output,
                                style=self._style, color_depth=self._color_depth)
        try:
            lines = theme.wrap(_safe(prompt), max(theme.MIN_WIDTH, self._width() - 5))
            return session.prompt("\n".join(lines))
        except KeyboardInterrupt:
            self._print(FormattedText([("class:muted", "^C")]))
            return ""

    def clear_history(self) -> None:
        self._session.history = _CommandHistory()
        self._session.default_buffer.history = self._session.history
        self._session.default_buffer.reset()

    def write(self, text: object) -> None:
        self._print(_safe(text, keep_newlines=True))


def _console_input():
    """On Windows, read decoded key records (``ReadConsoleInputW``), never VT text.

    Windows Terminal/ConPTY may encode keys in win32-input-mode
    (``CSI Vk;Sc;Uc;Kd;Cs;Rc _``). prompt_toolkit's VT reader does not decode that,
    so typed text and Enter reached the prompt as ``[65;30;97;1;32;1_``. The native
    reader gets the console's own key records in every mode. Elsewhere: the default.
    """
    if sys.platform != "win32":
        return None
    from prompt_toolkit.input.win32 import ConsoleInputReader, Win32Input, _Win32InputBase

    class _NativeWin32Input(Win32Input):
        def __init__(self) -> None:
            _Win32InputBase.__init__(self)  # skip Win32Input's VT probe and VT reader
            self._use_virtual_terminal_input = False  # raw_mode must not enable VT input
            self.console_input_reader = ConsoleInputReader()

    return _NativeWin32Input()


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


def ask(prompt: str) -> str:
    """Read a confirmation: through the running console, else ``input()`` (scripts, pipes, tests)."""
    if _ACTIVE is not None:
        return _ACTIVE.confirm(prompt)
    return input(prompt)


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
