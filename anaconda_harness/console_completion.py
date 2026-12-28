"""Tab completion for the interactive console."""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from itertools import islice

from prompt_toolkit.completion import Completer, Completion

from . import path_completion, prompt_privacy
from .choice_ui import Picker
from .commands import (ENGLISH_TOPICS, HELP_GROUPS, MAX_QUERY_CHARS, SKILL_HINTS,
                       SOURCE_PATH_COMMANDS, command_name, effort_model_ref, english_alias, explicit_command,
                       full_help_topic, portuguese_name, search_selector)
from .display import safe_text as _safe
from .engineering_context import is_test_path, valid_test_target
from .i18n import CHOICES, language, tr, word
from .languages import LANGUAGES, filter_argument, language_for, language_selection, split_completed_filters
from .model_ui import EFFORT_HINTS, model_by_number
from .review import DEFAULT_MODELS, SKILLS

_PATH_COMMANDS = SOURCE_PATH_COMMANDS - {"/repo"}
_DEVELOPMENT_OPTION = re.compile(
    r"""(?:--(?:previa|preview)|--(?:corrigir|repair)(?:=|[ \t]+)(?:patch_[0-9a-f]{32}|[0-9a-f]{8})"""
    r"""|--(?:alvo|target|novo|new-file)(?:=|[ \t]+)(?:"[^"]*"|'[^']*'|[^\s'"]+)|--(?:testes|tests)(?:=|[ \t]+)\S+)\s+"""
)


class _CursorCompletion(Completion):
    """Only the text before the cursor can change while cycling a menu."""

    def __init__(self, option: Completion, left: str, kept: int):
        super().__init__(left, start_position=option.start_position, display=option.display,
                         display_meta=option.display_meta, style=option.style, selected_style=option.selected_style)
        self.whole = option.text
        self.kept = kept


def _path_ending(right: str, quote: str = "") -> str:
    """An exact filename suffix, before any closing quote, line number or next argument."""
    if not right:
        return ""
    if quote and (end := right.find(quote)) >= 0:
        return right[:end]
    return re.match(r"[^\s:]*", right)[0]


def _at_cursor(options: Iterator[Completion], before: str, right: str) -> Iterator[Completion]:
    """Match only a non-overlapping suffix. Cycling cannot delete the rest of the token."""
    token = _path_ending(right)
    whole = re.match(r"\S*", right)[0]
    for option in options:
        value, suffix = option.text, token
        # Quotes may span spaces. A colon can also be part of a literal file name.
        if value.startswith(('"', "'")) and value.rstrip(":").endswith(value[0]):
            end = right.find(value[0])
            if end != -1:
                suffix = right[:end + 1]
        elif whole != token and value.endswith(whole):
            suffix = whole
        if value.endswith(suffix + ":") and right.startswith(":", len(suffix)):
            suffix += ":"
        if not suffix:
            yield option
            continue

        if value.endswith(suffix):
            left = value[:-len(suffix)]
        elif value.endswith(suffix + ":"):  # /slice inserts a colon after the completed path.
            left = value[:-len(suffix) - 1]
        else:
            continue
        typed = before[len(before) + option.start_position:].removeprefix("@").removeprefix("./")
        if len(left) >= len(typed):
            yield _CursorCompletion(option, left, len(suffix))


class _ConsoleCompleter(Completer):
    """Complete command names and only caller-supplied inventory paths."""

    def __init__(self, commands: dict[str, str]):
        self.commands = {"/" + name.lstrip("/"): description
                         for name, description in commands.items()}
        self._path_index = path_completion.PathIndex(())
        self._path_languages: frozenset[str] | None = None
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
        before, right = document.text_before_cursor, document.text_after_cursor
        if right:
            if right[0].isspace() and before.endswith(('"', "'")) and before.count(before[-1]) % 2 == 0:
                right = ""  # Quotes farther right belong to later arguments.
            elif "," in right and re.search(r"(?:^|\s)--(?:linguagem|language|testes|tests)(?:=|\s+)\S*$", before):
                right = right.partition(",")[0]
        options = self._options(document, complete_event, before, right)
        yield from _at_cursor(options, before, right) if right else options

    def _options(self, document, complete_event, text: str, right: str):
        stripped = text.lstrip()
        bare_model = re.match(r"(?:model|effort)\s", stripped, re.I)
        if self.picker and not bare_model and self.picker.accepts(document.text):
            yield from self._picker_completions(self.picker, stripped)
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
                for path, start in path_completion.in_question(self._indexed_paths, text, ending=_path_ending(right)):
                    yield Completion(path, start_position=start, display=_safe(path))
            return
        alias = english_alias(match.group(1))
        if alias and alias != "/skills" and not (stripped.startswith("/") or bare_model):
            return
        command = command_name(match.group(1))[1:]
        argument = match.group(2).lstrip()
        languages: tuple[str, ...] = ()
        if command in {"analisar", "buscar", "indexar"}:
            filters, argument = split_completed_filters(argument)
            if filters:
                try:
                    languages = filter_argument(filters)[0].get("languages", ())
                except ValueError:
                    return
            if named := re.fullmatch(r"--(?:linguagem|language)(?:=|\s+)(\S*)", argument):
                previous, comma, prefix = named.group(1).rpartition(",")
                try:
                    selected = set(languages)
                    if comma:
                        selected.update(language_selection([previous]))
                except ValueError:
                    return
                indexed = self.paths or (self.menu is not None and self.menu.listing is not None)
                labels = self._indexed_languages() if command != "indexar" and indexed else LANGUAGES
                for label in sorted(labels - selected):
                    value = label.replace(" ", "_")
                    if value.casefold().startswith(prefix.casefold()):
                        yield Completion(value, start_position=-len(prefix), display=label)
                return
        if command in {"implementar", "criar"}:
            if command == "criar" and not text.lstrip().startswith("/"):
                return
            yield from self._development_completions(argument, right, english=bool(alias), creating=command == "criar")
            return
        if command == "ajuda":
            topic, space, suffix = argument.rpartition(" ")
            if space and full_help_topic(topic + " all") and "all".startswith(suffix.casefold()):
                yield Completion("all", start_position=-len(suffix), display_meta=tr("Read the full instructions."))
                return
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
        # A custom ID needs the slash or a list number to distinguish it from a question.
        models = tuple(filter(effort_model_ref, self.model_ids)) if bare_model else self.model_ids
        if command == "esforco" and not re.search(r"\s", argument):
            for effort in ("auto", *self._model_effort_candidates(self.current_model)):
                if effort.startswith(argument.casefold()):
                    yield Completion(effort, start_position=-len(argument), display_meta=tr(EFFORT_HINTS[effort]))
            if argument:
                for model in models:
                    if model.casefold().startswith(argument.casefold()):
                        yield Completion(model, start_position=-len(argument), display_meta=tr("Choose effort"))
            return
        if command in {"modelo", "esforco"} and (model_option := re.fullmatch(r"(\S+)\s+(\S*)", argument)):
            if not bare_model or effort_model_ref(model_option[1]):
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
                   "modelo": models,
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
            if direction in {"calls", "callers"} and languages and "Python" not in languages:
                return  # Call selectors only accept Python files.
            prefix = path_prefix.replace("\\", "/").casefold()
            available = MAX_QUERY_CHARS - (len(argument) - len(path_prefix))
            selector = direction if direction in {"defs", "imports"} else command
            candidates = self._path_candidates(selector, prefix, languages, ending=_path_ending(right))
            matches = ((path, kind) for path, kind in candidates if len(path) <= available)
            for path, kind in islice(matches, 100):
                yield Completion(path, start_position=-len(path_prefix), display=_safe(path), display_meta=kind)
            return
        if "/" + command not in _PATH_COMMANDS:
            return
        paths = self._indexed_paths()
        if ":" in argument and command in {"ler", "fatiar"}:
            suggestions = path_completion.of_a_file(paths, argument, self.load_names, slicing=command == "fatiar")
            for name, start in suggestions:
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
        candidates = path_completion.candidates(paths, command, prefix, self.scope_root, languages=languages,
                                                ending=_path_ending(right, quote))
        for count, (path, kind) in enumerate(candidates, 1):
            delimiter = quote
            if not delimiter and (path.startswith(("'", '"')) or path != path.strip()):
                delimiter = "'" if path.startswith('"') else '"'
            candidate = f"{delimiter}{path}{delimiter}{suffix}"
            yield Completion(candidate, start_position=-len(argument), display=_safe(candidate),
                             display_meta=word(kind) if kind else "")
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
                yield Completion(picker.completion_text(value), start_position=-len(text),
                                 display=_safe(value), display_meta=_safe(hint))

    def _development_completions(self, argument: str, right: str = "", *, english: bool,
                                 creating: bool) -> Iterator[Completion]:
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
        for path, _ in self._path_candidates("implementar", normalized_prefix.casefold(),
                                             ending=_path_ending(right, quote)):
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

    def _path_candidates(self, command: str, prefix: str, languages: tuple[str, ...] = (), *,
                         ending: str = "") -> Iterator[tuple[str, str]]:
        return path_completion.candidates(self._indexed_paths(), command, prefix, self.scope_root, languages=languages,
                                          ending=ending)

    def _indexed_paths(self) -> path_completion.PathIndex:
        self.known_paths()  # Revalidate HEAD and policy before consulting a previous file-name order.
        return self._path_index

    @property
    def paths(self) -> tuple[str, ...]:
        return self._path_index.paths

    @paths.setter
    def paths(self, paths: Iterable[str]) -> None:
        if paths is not self.paths:
            self._path_index = path_completion.PathIndex(paths)
            self._path_languages = None

    def _indexed_languages(self) -> frozenset[str]:
        # Revalidate the menu on every Tab, but classify each immutable inventory only once.
        paths = self.known_paths()
        if self._path_languages is None:
            self._path_languages = frozenset(label for path in paths if (label := language_for(path)))
        return self._path_languages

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
