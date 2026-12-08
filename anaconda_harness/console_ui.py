"""Local, interactive presentation for the ANACONDA terminal."""
from __future__ import annotations

import os
import re
import sys
from collections import deque
from collections.abc import Iterable

from prompt_toolkit import PromptSession
from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import History
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from .display import safe_text as _safe
from .commands import COMMANDS, HELP_GROUPS, command_name, start_actions
from .privacy import display_path
from .review import DEFAULT_MODELS, SKILLS


_STYLE = Style.from_dict({
    "brand": "bold #d7ffe2",
    "context": "#a6b9aa",
    "prompt": "bold #8de5a6",
    "hint": "#7f9785",
    "frame.border": "#48855d",
    "bottom-toolbar": "#b4cdb9 bg:#1b2b20",
    "completion-menu.completion": "#d8e9db bg:#1b2b20",
    "completion-menu.completion.current": "#ffffff bg:#377a50",
    "completion-menu.meta.completion": "#a5bdaa bg:#263b2b",
    "completion-menu.meta.completion.current": "#ffffff bg:#377a50",
})


def _fit(text: str, width: int) -> str:
    """Fit a single, already-safe line to terminal cells."""
    if width <= 0:
        return ""
    if get_cwidth(text) <= width:
        return text
    if width == 1:
        return "…"
    result = []
    used = 0
    for char in text:
        cells = get_cwidth(char)
        if used + cells > width - 1:
            break
        result.append(char)
        used += cells
    return "".join(result) + "…"


class _ConsoleCompleter(Completer):
    """Complete command names and only caller-supplied inventory paths."""

    def __init__(self, commands: dict[str, str]):
        self.commands = {"/" + name.lstrip("/"): description
                         for name, description in commands.items()}
        self.paths: tuple[str, ...] = ()

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if re.fullmatch(r"\s*/?[^\s/]*", text):
            token = text.lstrip()
            slash = token.startswith("/") or not token
            for name, description in self.commands.items():
                candidate = name if slash else name[1:]
                if candidate.casefold().startswith(token.casefold()):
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
        command = command_name(match.group(1))[1:]
        argument = match.group(2).lstrip()
        if command == "ajuda":
            for name, description in self.commands.items():
                candidate = name if argument.startswith("/") else name[1:]
                if candidate.startswith(argument.casefold()):
                    yield Completion(candidate, start_position=-len(argument), display_meta=_safe(description))
            groups = set()
            for topic, group in HELP_GROUPS.items():
                if topic.startswith(argument.casefold()) and group not in groups:
                    yield Completion(topic, start_position=-len(argument), display_meta=_safe(group))
                    groups.add(group)
            return
        if command == "login":
            codex_arg = re.fullmatch(r"codex\s+(\S*)", argument, flags=re.IGNORECASE)
            prefix = codex_arg.group(1) if codex_arg else argument
            options = ("entrar",) if codex_arg else ("entrar", "codex", "claude-code")
            for option in options:
                if option.startswith(prefix.casefold()):
                    yield Completion(option, start_position=-len(prefix))
            return
        choices = {"provedor": DEFAULT_MODELS, "daybreak": ("on", "off", "status"), "skill": (*SKILLS, "off"),
                   "contexto": ("on", "off")}
        if command in choices:
            for option in choices[command]:
                if option.startswith(argument.casefold()):
                    yield Completion(option, start_position=-len(argument))
            return
        if command not in {"analisar", "escopo", "ler"}:
            return
        quote = argument[0] if argument.startswith(('"', "'")) else ""
        prefix = argument[1:] if quote else argument
        if quote and prefix.endswith(quote):
            prefix = prefix[:-1]
        prefix = prefix.replace("\\", "/").casefold()
        count = 0
        for path in self.paths:
            if display_path(path) != path or _safe(path) != path or not path.replace("\\", "/").casefold().startswith(prefix):
                continue
            candidate = f"{quote}{path}{quote}"
            yield Completion(candidate, start_position=-len(argument), display=_safe(candidate))
            count += 1
            if count == 100:
                break


class _CommandHistory(History):
    """One bounded navigation buffer. Questions and command arguments stay out of arrow history."""

    def __init__(self):
        super().__init__()
        self._commands = deque(maxlen=64)

    def store_string(self, string):
        if len(string) > 40:
            return
        word = string.strip()
        if command_name(word) in COMMANDS and (not self._commands or self._commands[-1] != word):
            self._commands.append(word)

    def append_string(self, string):
        self.store_string(string)

    def get_strings(self):
        return list(self._commands)

    def load_history_strings(self):
        return reversed(tuple(self._commands))

    async def load(self):
        for command in self.load_history_strings():
            yield command


class _ConsoleUI:
    def __init__(self, commands: dict[str, str], *, input=None, output=None):
        self._output = output if output is not None else get_app_session().output
        self._color_depth = ColorDepth.DEPTH_1_BIT if os.environ.get("NO_COLOR") else None
        self._completer = _ConsoleCompleter(commands)
        self._context: tuple[object, object, object] = ("", "", "")
        self._destination = "codex"
        self._sources = False
        self._session = PromptSession(
            message=self._message,
            completer=self._completer,
            complete_while_typing=False,
            history=_CommandHistory(),
            style=_STYLE,
            color_depth=self._color_depth,
            show_frame=True,
            placeholder=[("class:hint", "Digite um comando ou uma pergunta")],
            bottom_toolbar=self._toolbar,
            reserve_space_for_menu=4,
            input=input,
            output=self._output,
        )

    def _width(self) -> int:
        return max(1, self._output.get_size().columns)

    def _message(self):
        width = max(1, self._width() - 4)
        repo, scope, model = self._context
        lines = (f"Repositório: {_safe(repo)}", f"Escopo: {_safe(scope)}",
                 f"Modelo: {_safe(model)}")
        combined = "  |  ".join(lines)
        if get_cwidth(combined) <= width:
            lines = (combined,)
        return [("class:context", _fit(line, width) + "\n") for line in lines] + [
            ("class:prompt", "› ")
        ]

    def _toolbar(self):
        hint = f" Fontes Git {'on' if self._sources else 'off'} · {self._destination}  |  Tab completar  ·  /ajuda "
        text = self._session.default_buffer.text[:128].lstrip()
        if text:
            name = command_name(text.split(maxsplit=1)[0])
            if name in COMMANDS:
                param, description = COMMANDS[name]
                hint = f" {name} {param}".rstrip() + f"  ·  {description}"
            elif text.casefold().lstrip("/").split()[:2] == ["codex", "login"]:
                hint = " codex login [status] · iniciar login ou consultar autenticação"
            elif text.startswith(("/", "-")):
                matches = [cmd for cmd in self._completer.commands if cmd.startswith(name)]
                hint = (" Tab completar  ·  " + "  ".join(matches[:4]) if matches
                        else " Comando local desconhecido · /ajuda")
            else:
                hint = f" Pergunta para {self._destination} · Fontes Git {'on' if self._sources else 'off'}"
        return [("class:hint", _fit(hint, self._width()))]

    def _print(self, text):
        print_formatted_text(text, output=self._output, style=_STYLE,
                             color_depth=self._color_depth,
                             include_default_pygments_style=False)

    def welcome(self, repo, scope, model, *, provider: str = "codex") -> None:
        width = self._width()
        actions = start_actions(provider)
        column = max(18, max(get_cwidth(command) + 2 for command, _ in actions))
        banner = [("class:brand", _fit("ANACONDA · Revisão defensiva", width) + "\n")]
        for label, value in (("Repositório", display_path(str(repo))), ("Escopo", display_path(str(scope))), ("Modelo", model)):
            banner.append(("class:context", _fit(f"{label}: {_safe(value)}", width) + "\n"))
        for command, purpose in actions:
            if width >= 54:
                label = command + " " * (column - get_cwidth(command))
                banner.extend([("class:prompt", label), ("class:hint", _fit(purpose, width - column) + "\n")])
            else:
                banner.append(("class:prompt", _fit(command, width) + "\n"))
        self._print(FormattedText(banner))

    def read(self, repo, scope, model, paths: Iterable[str] = (), *, provider: str = "codex",
             sources: bool = False, blue: bool = False) -> str:
        self._context = (display_path(str(repo)), display_path(str(scope)), model)
        self._destination = _safe(provider) + (" · Daybreak Blue" if blue else "")
        self._sources = sources
        self._completer.paths = tuple(paths)
        return self._session.prompt()

    def clear_history(self) -> None:
        self._session.history = _CommandHistory()
        self._session.default_buffer.history = self._session.history
        self._session.default_buffer.reset()

    def write(self, text: object) -> None:
        self._print(_safe(text, keep_newlines=True))


def interactive_console(commands: dict[str, str]) -> _ConsoleUI | None:
    """Create a visual prompt only when both streams support interaction."""
    try:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, OSError, ValueError):
        return None
    if not interactive or os.environ.get("TERM", "").strip().casefold() == "dumb":
        return None
    return _ConsoleUI(commands)
