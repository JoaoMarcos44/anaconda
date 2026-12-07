"""Local, interactive presentation for the ANACONDA terminal."""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable

from prompt_toolkit import PromptSession
from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from .display import safe_text as _safe
from .commands import COMMANDS, command_name
from .privacy import display_path
from .review import DEFAULT_MODELS, SKILLS


_STYLE = Style.from_dict({
    "brand": "bold #d7ffe2",
    "snake": "#63d58a",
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
            return
        choices = {"provedor": DEFAULT_MODELS, "daybreak": ("on", "off", "status"), "skill": (*SKILLS, "off"),
                   "contexto": ("on", "off")}
        if command in choices:
            for option in choices[command]:
                if option.startswith(argument.casefold()):
                    yield Completion(option, start_position=-len(argument))
            return
        if command not in {"escopo", "ler"}:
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
            history=InMemoryHistory(),
            style=_STYLE,
            color_depth=self._color_depth,
            show_frame=True,
            placeholder=[("class:hint", "Faça uma pergunta ou digite /ajuda")],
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
        text = self._session.default_buffer.text.lstrip()
        if text.startswith("/"):
            name = command_name(text.split(maxsplit=1)[0])
            if name in COMMANDS:
                param, description = COMMANDS[name]
                hint = f" {name} {param}".rstrip() + f"  ·  {description}"
            elif name != "/":
                matches = [cmd for cmd in self._completer.commands if cmd.startswith(name)]
                if matches:
                    hint = " Tab completar  ·  " + "  ".join(matches[:4])
        return [("class:hint", _fit(hint, self._width()))]

    def _print(self, text):
        print_formatted_text(text, output=self._output, style=_STYLE,
                             color_depth=self._color_depth,
                             include_default_pygments_style=False)

    def welcome(self, repo, scope, model) -> None:
        width = self._width()
        banner = []
        if width < 25:
            banner.append(("class:brand", _fit("ANACONDA", width) + "\n"))
        banner.append(("class:snake", _fit("    /^\\/^\\", width) + "\n"))
        banner.append(("class:snake", _fit("  _|  o  |__<", width)))
        if width >= 25:
            banner.append(("class:brand", "   ANACONDA"))
        banner.extend([
            ("class:snake", "\n" + _fit(" /  \\___/   \\", width) + "\n"),
            ("class:snake", _fit(" \\__________/~~~~", width) + "\n\n"),
        ])
        for label, value in (("Repositório", display_path(str(repo))), ("Escopo", display_path(str(scope))), ("Modelo", model)):
            banner.append(("class:context", _fit(f"{label}: {_safe(value)}", width) + "\n"))
        banner.append(("class:hint", _fit("Faça uma pergunta ou use /ajuda para ver os comandos.", width)))
        self._print(FormattedText(banner))

    def read(self, repo, scope, model, paths: Iterable[str] = (), *, provider: str = "codex",
             sources: bool = False, blue: bool = False) -> str:
        self._context = (display_path(str(repo)), display_path(str(scope)), model)
        self._destination = _safe(provider) + (" · Daybreak Blue" if blue else "")
        self._sources = sources
        self._completer.paths = tuple(paths)
        return self._session.prompt()

    def clear_history(self) -> None:
        self._session.history = InMemoryHistory()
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
