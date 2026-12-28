"""A local guide to the built-in review focuses and the actions users can run immediately."""
from __future__ import annotations

from . import theme
from .commands import (COMMANDS, COMMAND_GROUPS, ENGLISH_HELP, FOCUS_COMMANDS, SKILL_HINTS, SKILL_SUMMARIES,
                       command_name, full_help_topic, shown_description, shown_english_help, shown_param)
from .i18n import language, tr, tr_field, usage as tr_usage
from .review import SKILLS
from .theme import Block, Commands, Field, Line, Spans, Title, emit


_EXAMPLES = {
    "context-builder": "Which files and tests explain how the order total is calculated?",
    "threat-modeling": "Which parts of checkout handle customer data?",
    "security-invariants": "Which checks keep the invoice total nonnegative?",
    "code-review": "Which tests should cover the empty input case?",
    "permission-audit": "Who can approve a refund under the documented rules?",
    "data-isolation": "How does the report keep each customer's orders separate?",
    "path-validation": "How does the exporter choose the approved output folder?",
    "redirect-credentials": "Do the redacted logs match our redirect policy?",
    "evidence-review": "Which lines support the conclusion in this report?",
    "paired-evidence": "How do these two test results compare with the expected outcomes?",
    "false-positive-check": "Does an earlier validation already handle empty orders?",
    "regression-review": "Which rounding cases should stay unchanged after this patch?",
    "responsible-disclosure": "Draft a maintainer note about the rounding error and its fix.",
}


def _entry(command: str, purpose: str) -> Spans:
    if not command.startswith(("/", "anaconda ")):
        command = tr(command)  # a request in plain words, to type in the language of the interface
    return Spans((("", "  "), ("brand", command), ("muted", " --- "), ("", tr(purpose))), hang=4)


def show_catalog(active: str | None = None) -> None:
    emit(
        Title("Review skills"),
        Field("Active focus", active or "general"),
        Line("Choose a focus for questions and reviews."),
        *(Spans((("muted", f"  {number:>2}. "), ("brand", f"/{name}"),
                 ("", " " * (23 - len(name))), ("muted", SKILL_HINTS[name])), hang=6)
          for number, name in enumerate(SKILLS, 1)),
        Line("Type a number and press Enter. Press Enter alone to cancel."),
        Line("Or use /skill N or a shortcut. Use /help NAME for details."),
        Line("/skill off returns to general. /help skills all opens the full guide."),
        Line("Changing focus starts a new chat.", "muted"),
    )


def _skill_guide(active: str | None) -> None:
    """Keep every focus and the next actions above the prompt on a 24-row screen."""
    note = "  ".join(tr_field("Active focus", active or "general"))
    example = f"/help {active or 'code-review'}"
    column = max(len(tr_usage(example)), max(map(len, FOCUS_COMMANDS)))
    if theme.mode().width < column + 4 + max(theme.cells(tr(text)) for text in SKILL_HINTS.values()):
        actions = (("Example", example), ("Off", "/skill off"), ("Guide", "/help skills all"))
        # Continue at the left edge so long focus names still fit on a narrow screen.
        emit(Title("Review skills", lead=False), Line(note, "muted"),
             Commands(tuple((command, SKILL_SUMMARIES[name]) for command, name in FOCUS_COMMANDS.items()),
                      indent="", compact=True),
             Line("Changing focus starts a new chat.", "muted"),
             *(Spans((("label", f"{tr(label):<9}"), ("brand", command))) for label, command in actions))
        return
    emit(Title("Review skills", note=note, lead=False),
         Line("Choose a focus with /skill. Changing it starts a new chat."),
         Commands(tuple((command, SKILL_HINTS[name]) for command, name in FOCUS_COMMANDS.items()),
                  column=column, fixed=True),
         Line(""),
         Commands(((example, "See an example without switching."),
                   ("/skill off", "Return to general assistance."),
                   ("/help skills all", "Open the full tutorial.")), column=column, fixed=True))


def _guide_rows(rows: tuple[tuple[str, str], ...], *, compact: bool = False) -> tuple[Block, ...]:
    if theme.mode().rich:
        return (Commands(rows, indent="" if compact else "  ", compact=compact),)
    return tuple(_entry(command, hint) for command, hint in rows)


def show_tutorial(active: str | None = None) -> None:
    emit(
        Title("Skill tutorial"),
        Field("Active focus", active or "general"),
        *_guide_rows((
            ("anaconda --console", "Run this in your shell to use the commands below."),
            ("/skill", "List skills and choose a review focus."),
            ("/skill code-review", "Select code review. You can also type /code-review."),
            ("/skill off", "Return to general assistance."),
            ("/help code-review", "Read an example without changing the focus."),
            ("/ask TEXT", "Send a question to the selected provider."),
        )),
        Line("Changing the focus starts a new chat. Selecting a focus sends nothing.", "muted"),
        Line(f"Try /code-review, then ask “{_EXAMPLES['code-review']}”"),
        Line("Replace TEXT with your request and PATCH_ID with a proposal ID.", "muted"),
        Title("Review focuses", level=2),
        Line("Use one shortcut or /skill NAME for your next questions and reviews."),
        *_guide_rows(tuple((command, SKILL_HINTS[name]) for command, name in FOCUS_COMMANDS.items())),
        Title("Manage context", level=2),
        *_guide_rows((
            ("/context-window", "Show local usage, estimated tokens and model limits."),
            ("/budget tokens TEXT", "Preview your question and token estimate locally."),
            ("/compact preview", "Check the savings without changing the chat."),
            ("/compact", "Shorten older turns locally. Keep the latest in full."),
            ("/compact keep 2", "Keep two full turns. Older excerpts may omit details."),
            ("/clear keep 0", "Clear all turns and excerpts. Keep the Git context."),
            ("/clear", "Clear the chat and cached context."),
        )),
        Title("Choose a Codex model", level=2),
        *_guide_rows((
            ("/provider", "Check the current client's chat and formal review support."),
            ("/login sign-in", "Sign in to ChatGPT with the Codex CLI."),
            ("/models", "List models. Type a number and press Enter to select."),
            ("/model 1", "Select the first model. Switching models starts a new chat."),
            ("/effort", "Choose a model and its reasoning level together."),
            ("/effort 2 high", "Use high on model 2 when supported."),
            ("/help effort", "Compare levels and learn when to use them."),
        )),
        Title("Work with a repository", level=2),
        *_guide_rows((
            ("List local repositories", "Type a project number and press Enter."),
            ("/repo PATH", "Select a Git checkout by path."),
            ("Find files related to cart", "Search committed files locally."),
            ("Read src/cart.py", "Read the committed file. Use /more to continue."),
            ("Fix src/cart.py", "Review a patch request before sending it."),
            ("/analyze", "Inspect committed source files locally."),
            ("/forensics --language=Rust", "Limit local source analysis to Rust."),
            ("/search defs:total", "Find declarations of total in this scope."),
            ("/help history", "Learn to reopen and verify a saved analysis."),
            ("/create --preview shop", "Preview a Python project without writing files."),
            ("/implement --preview TEXT", "Preview a patch request for your task locally."),
            ("/patches PATCH_ID", "Inspect a patch and its recorded test results."),
            ("/test PATCH_ID", "Run a reviewed patch in a disposable copy."),
            ("/apply PATCH_ID", "Rerun tests. Apply the patch only if they pass."),
        )),
        Title("Get help", level=2),
        *_guide_rows((
            ("/help", "Browse the full command list."),
            ("/help keys", "Learn keyboard shortcuts and accessibility settings."),
        )),
        Line("Type / and press Tab to see commands and their descriptions.", "muted"),
    )


def show_focus(name: str, active: str | None = None, *, full: bool = False) -> None:
    mode = theme.mode()
    compact = False
    if mode.rich:
        actions = [("Use", f"/skill {name}", "Keep using this focus." if active == name else "Use this focus."),
                   ("Off", "/skill off", "Return to general assistance.")]
        if not full:
            actions.append(("More", f"/help {name} all", "Read the full instructions."))
        column = max(len(tr_usage(command)) for _, command, _ in actions)
        compact = mode.width < column + 4 + theme.MIN_DESCRIPTION
        if compact:
            controls = [Field(label, tr_usage(command), data=True) for label, command, _ in actions]
        else:
            controls = [Line(""), Commands(tuple((command, hint) for _, command, hint in actions), column=column)]
        emit(Title(f"/{name}", note="Active focus" if active == name else "Review focus", lead=False),
             Line(SKILLS[name] if full else SKILL_HINTS[name]), *controls,
             Line("Changing the focus starts a new chat. Selecting a focus sends nothing.", "muted"))
    else:
        emit(Title("Review focus"), _entry(f"/{name}", SKILLS[name]),
             Line(f"Activate with /{name} or /skill {name}. Use /skill off to return to general assistance."))
    sources = "Use /context on for Git sources." if name == "context-builder" else ""
    emit(Title("Example question", note=sources, level=2, lead=not compact),
         Spans((("brand", "/ask"), ("", " " + tr(_EXAMPLES[name]))), hang=2),
         Line("Help stays local. /ask sends your question to the selected provider.", "muted"))


_HEADINGS = {
    "/ajuda": "Chat and context",
    "/repo": "Repository and local analysis",
    "/plano": "Reviews and models",
    "/lentes": "Review categories",
    "/criar": "Software development",
    "/casos": "Investigations",
    "/tentativas": "Evidence and session history",
}


def _usage(key: str) -> Spans:
    syntax, purpose = shown_english_help(key)
    if language() == "pt":  # /ajuda already has the Portuguese text
        name = command_name(key)
        syntax, purpose = shown_param(name), shown_description(name)
    return _entry(f"{key} {syntax}".rstrip(), purpose)


def _provider_guide(mode: theme.Mode) -> None:
    compact = mode.rich and mode.width < 64
    emit(Title("Providers", note="Both support chat and patches.", lead=False),
         *_guide_rows((
             ("/provider", "Check locally" if compact else "Check support locally."),
             ("/provider codex", "Use /effort" if compact else "Set the model and level with /effort."),
             ("/provider claude-code", "Formal review" if compact else "Select Claude Code for formal reviews."),
         ), compact=compact),
         Line("Switching providers starts a new chat."),
         Line("The console first loads saved choices or defaults for each provider."),
         Line("Switching back restores the last choices used in this session."))
    if compact:
        emit(Line("Formal reviews require verified model identity. Claude Code reports it. Codex omits it.", "muted"))
    else:
        emit(Line("This includes any startup options still in effect.", "muted"),
             Title("Formal review", note="Requires verified model identity.", level=2),
             Commands((("Codex", "Unavailable. The client omits the model ID."),
                       ("Claude Code", "The reply must confirm the requested model.")), data=True))


def show_keys() -> None:
    mode = theme.mode()
    compact = mode.rich and mode.width < 68
    keys = (
        ("Tab", "Complete or cycle matches" if compact else "Complete a command or cycle through matching choices."),
        ("Shift+Tab", "Previous menu match" if compact else "Go to the previous match in a menu."),
        ("Up / Down", "Move or recall commands" if compact else "Move through choices or recall recent commands."),
        ("Enter", "Confirm. Empty cancels." if compact else "Confirm a choice. An empty line cancels the selection."),
        ("Backspace", "Models if effort is empty" if compact else "Return to the model list from an empty effort prompt."),
        ("Esc", "Cancel without changes" if compact else "Cancel a selection without changing settings."),
        ("Ctrl+C", "Clear the line or cancel" if compact else "Clear the current line or cancel the operation."),
        ("Ctrl+D", "Exit on an empty line" if compact else "Exit on an empty line. You can also press Ctrl+C twice."),
        ("Ctrl+L", "Clear screen, keep chat" if compact else "Clear the screen without clearing the chat."),
    )
    settings = (("NO_COLOR=1", "No colors" if compact else "Disable colors."),
                ("ANACONDA_REDUCED_MOTION=1", "No motion" if compact else "Disable animations."))
    if not mode.rich:
        emit(Title("Keyboard shortcuts and accessibility"), *(_entry(k, hint) for k, hint in keys + settings))
        return
    indent = "" if compact else "  "
    emit(Title("Keyboard shortcuts", note="F1 Quick help", lead=False),
         Commands(keys, indent=indent, compact=compact),
         Title("Accessibility", note="Environment variables", level=2, lead=not compact),
         Commands(settings, indent=indent, compact=compact))


def _code_guide(key: str, mode: theme.Mode) -> None:
    """Fit common actions above the prompt, keeping the full guide one command away."""
    full = tr_usage(f"/help {key[1:]} all")
    if mode.width < 37:
        preview = tr_usage("/implement --preview").split()[-1]
        heading, actions = {
            "/copy": ("Copy", (("/copy", "Answer"), ("/copy 1", "Code"),
                               ("/copy patch", "Diff"), ("/copy chat", "Chat"))),
            "/patches": ("Patches", (("/patches", "List"), ("/patches ID", "View diff"),
                                     ("/copy patch ID", "Diff"))),
            "/implement": ("/implement TEXT", ((preview, "Local only"), ("/patches ID", "Review"),
                                               ("/test ID", "In a copy"), ("/apply ID", "Confirm"))),
        }[key]
        title = Line(tr_usage(heading), "brand", data=True) if key == "/implement" else Title(heading, lead=False)
        rows = [(tr_usage(command), tr(hint)) for command, hint in actions]
        column = max(theme.cells(command) for command, _ in rows) + 2
        blocks = []
        for command, hint in rows:
            gap = max(1, min(column, mode.width - theme.cells(hint)) - theme.cells(command))
            blocks.append(Spans((("brand", command), ("", " " * gap + hint)), data=True))
        emit(title, *blocks, Line(full, "brand", data=True))
        return
    compact = mode.width < 50
    guides = {
        "/copy": ("Copy", (
            ("/copy", "Last answer"),
            ("/copy 1", "Code block 1"),
            ("/copy patch", "Latest patch"),
            ("/copy chat", "Whole chat"),
        ), ("Add FILE to save to a new file.",)),
        "/patches": ("Patches", (
            ("/patches", "List" if compact else "List proposals"),
            ("/patches PATCH_ID", "Inspect diff"),
            ("/copy patch PATCH_ID", "Copy diff"),
        ), ("Shows the diff and recorded tests.", "Viewing never runs code.")),
        "/implement": ("Patch workflow", (
            ("/implement --preview TEXT", "Offline" if compact else "Preview without sending"),
            ("/implement TEXT", "Get a diff" if compact else "Request patch"),
            ("/patches PATCH_ID", "Review" if compact else "Review diff"),
            ("/test PATCH_ID", "In a copy" if compact else "Run in a copy"),
            ("/apply PATCH_ID", "Edit files" if compact else "Apply after review"),
        ), ("Confirm with yes and the patch ID.", "Only run code you trust.")),
    }
    title, actions, notes = guides[key]
    emit(Title(title, lead=False), Commands(actions, indent="", compact=True),
         *(Line(note, "muted") for note in notes), Field("More", full, data=True))


def _patch_guide() -> None:
    emit(_entry("Current code", "The original lines from the selected file."),
         _entry("Draft", "A live preview of the proposed diff. While you review it, no files change."),
         _entry("VALIDATED", "The patch passed static checks. Tests run only after confirmation."),
         _entry("/test PATCH_ID", "Run reviewed tests in a disposable copy. Only run code you trust."),
         _entry("/apply PATCH_ID", "Repeat the planned tests and apply the patch if they pass."),
         Line("Patches that only change documents skip tests. Older patches without a test plan show a warning before you apply them.", "muted"))


def show_help(topic: str, active: str | None, *, short: bool = False) -> None:
    full = full_help_topic(topic)
    key = full or "/" + topic.strip().removeprefix("/").casefold()
    if key == "/all":
        key, short = "/", False
    if key in FOCUS_COMMANDS:
        show_focus(FOCUS_COMMANDS[key], active, full=bool(full))
    elif key in {"/skill", "/skills"}:
        if short and not full and theme.mode().rich:
            _skill_guide(active)
        else:
            show_tutorial(active)
    elif key == "/keys":
        show_keys()
    elif key in {"/", "/english"}:
        if short and theme.mode().rich:
            from .terminal_views import command_index
            blocks: list[Block] = [Title("Session commands"),
                                   Line("Open /skill to choose a focus. In the shell, omit the slash.")]
            for group in COMMAND_GROUPS.values():
                names = [alias for name in group for alias in ENGLISH_HELP if command_name(alias) == name]
                blocks += [Title(_HEADINGS[group[0]], level=2), command_index(names)]
            emit(*blocks, Line(""), Line("Use /help COMMAND for details, /help all for every description or /help keys "
                                         "for shortcuts.", "muted"))
            return
        blocks = [
            Title("Session commands"),
            Line("Open /skill to choose a focus. Use /help COMMAND for details or /help keys for keyboard shortcuts."),
            Line("In the shell, omit the slash. Try anaconda read src/shop.py."),
        ]
        for group in COMMAND_GROUPS.values():
            blocks.append(Title(_HEADINGS[group[0]], level=2))
            for name in group:
                blocks.extend(_usage(alias) for alias in ENGLISH_HELP if command_name(alias) == name)
        emit(*blocks)
    else:
        original = key
        if key not in ENGLISH_HELP:
            key = next((alias for alias in ENGLISH_HELP if command_name(alias) == command_name(key)), "")
        if not key:
            raise ValueError("Unknown help topic. Use /help for commands or /skill for review focuses.")
        mode = theme.mode()
        code_guide = mode.rich and short and not full and key in {"/copy", "/patches", "/implement"}
        rich_guide = mode.rich and key in {"/model", "/models", "/effort", "/provider"} or code_guide
        show_alias = original != key and (not code_guide or language() == "en")
        if not rich_guide or show_alias and (not code_guide or mode.width >= 100):
            emit(_usage(key))
        if original in COMMANDS and show_alias:
            alias = original if language() == "en" else f"{original} {shown_param(original)}".rstrip()
            emit(Line(f"Also accepted as {alias}", "muted"))
        if code_guide:
            _code_guide(key, mode)
            return
        if key in {"/provider", "/audit"}:
            _provider_guide(mode)
            return
        if rich_guide:
            from .model_ui import interactive_effort_guide, interactive_model_guide
            if key == "/effort":
                emit(*interactive_effort_guide(mode, short=short and not full))
            else:
                emit(*interactive_model_guide(mode.width))
            return
        if key == "/compact":
            emit(_entry("/compact preview keep 2", "Check the savings without changing the chat."),
                 _entry("/compact keep 2", "Keep two recent turns in full. Older excerpts can omit details."),
                 Line("The default is one full turn. Choose 0 to 8. Git sources stay unchanged."))
        if key in {"/window", "/context-window"}:
            emit(Line("The local limit uses UTF-8 bytes. Use /models to load advertised token limits."),
                 _entry("/budget tokens TEXT", "Estimate your next request before sending it."),
                 _entry("/compact preview", "See how many bytes you could save in chat history."))
        if key == "/budget":
            emit(_entry("/budget tokens Which tests cover empty orders?", "Preview token use locally."),
                 Line("Changing the byte limit starts a new chat. A preview keeps your current chat.", "muted"))
        if key == "/context":
            emit(_entry("/context off", "Stop including Git sources in your questions."),
                 Line("Changing this setting starts a new chat. Use /context-window to check space.", "muted"))
        if key == "/clear":
            emit(_entry("/clear keep 2", "Keep the two latest full turns and the Git context."),
                 _entry("/clear keep 0", "Remove all turns and excerpts but keep the Git context."),
                 Line("Use keep in the interactive console. It always discards compacted excerpts.", "muted"))
        if key in {"/model", "/models"}:
            emit(Line("After /models, type a number and press Enter. Press Enter alone to cancel."),
                 _entry("/effort 2 high", "Set the second listed model and its level in one step."),
                 _entry("/help effort", "Compare levels and learn when to use them."),
                 _entry("/model 1", "Select the first model from the latest list. Changing models starts a new chat."),
                 _entry("/context-window", "See the selected model's window when the catalog reports it."),
                 Line("The catalog can be cached. Listing a model does not verify account access.", "muted"))
        if key == "/effort":
            from .model_ui import AUTO_GUIDE, PERSISTENT_NOTE, effort_guide
            emit(*effort_guide(),
                 Line("The terminal remembers your confirmed model, effort and skill for this profile.", "muted"),
                 _entry("/effort gpt-6.3-astra", "Go straight to this model's reasoning levels."),
                 _entry("/effort 2 high", "Set the second listed model and its level in one step."),
                 _entry("/effort high", "Change just the level and keep your chat."),
                 _entry("/model gpt-6.3-astra persistent", "Use persistent only if the Codex catalog lists it for this model."),
                 _entry("/effort auto", AUTO_GUIDE),
                 Line(PERSISTENT_NOTE, "muted"))
        if key == "/repo":
            emit(_entry("List local repositories", "Look in nearby development folders."),
                 Line("Type a number and press Enter to select a project. Press Enter alone to cancel."),
                 Line("A numbered selection does not turn on chat sources. Use /context to check.", "muted"),
                 Line("After a search from home, /index, /search and /read reuse the checkout."),
                 Line("Use /clear to forget a temporary checkout.", "muted"))
        if key == "/scope":
            emit(_entry("/scope src", "Limit the next lookup to a directory or file at HEAD."),
                 _entry("/scope .", "Return to the repository root when allowed."),
                 Line("A temporary checkout keeps its own scope without changing chat sources.", "muted"))
        if key == "/search":
            emit(_entry("Find files related to cart", "Look for matching modules and tests."),
                 _entry("Where is total defined?", "Search for a declaration and show its line."),
                 _entry("Find count_items", "Look for a code identifier across local batches."),
                 _entry("Find files containing checkout", "Look for the word in committed text."),
                 _entry("/scope PATH", "Narrow the search when results are partial."))
        if key == "/read":
            emit(_entry("Read src/cart.py", "Read a page of local source at HEAD."),
                 _entry("/read src/cart.py:42", "Jump to a specific line."),
                 _entry("/more", "Read the next page of the same commit."))
        if key == "/forensics":
            emit(_entry("/forensics --language=Java", "Inspect committed Java sources."),
                 _entry("/forensics --language=Rust", "Inspect committed Rust sources."),
                 Line("ANACONDA reads source files without running the project. It skips compiled binaries.", "muted"),
                 Line("Some languages support structured parsing. Others have text inspection only.", "muted"))
        if key in {"/history", "/report", "/integrity", "/findings"}:
            if key != "/history":
                emit(_usage("/history"))
            emit(_entry("/report AUDIT_ID", "Open a saved analysis. Replace AUDIT_ID with an ID from history."),
                 _entry("/integrity AUDIT_ID", "Check the evidence seal for that analysis."),
                 Line("In the shell, use anaconda history, then anaconda report AUDIT_ID.", "muted"))
        if key == "/create":
            emit(_entry("/create --preview shop", "List the files without creating them."),
                 _entry("/create shop", "Create the project and select its initial commit."),
                 _entry("/implement --preview --target=shop/app.py Sum integer arguments",
                        "Check the first change locally."),
                 Line("Choose a new folder name. Existing projects cannot be overwritten.", "muted"))
        if key == "/copy":
            emit(_entry("Draft code #N", "A temporary preview. Use /copy N for block N in the last completed answer."),
                 _entry("/copy", "Copy the last answer to the clipboard."),
                 _entry("/copy 1", "Copy the first code block from the last answer."),
                 _entry("/copy 1 FILE", "Save this code block to a new file."),
                 _entry("/copy FILE", "Save the last answer to a new file."),
                 _entry("/copy patch", "Copy the newest patch's diff."),
                 _entry("/copy patch PATCH_ID", "Copy a specific patch's diff."),
                 _entry("/copy chat", "Copy this window's chat as Markdown."),
                 _entry("/copy chat FILE.md", "Save this window's chat to a new file."),
                 Line("File destinations must not already exist.", "muted"))
        if key in {"/patches", "/implement"} or (key == "/create" and mode.rich):
            from .terminal_views import command_examples
            emit(*command_examples(command_name(key)))
        if key == "/patches":
            emit(_entry("/patches", "List local patch proposals."),
                 _entry("/patches PATCH_ID", "Inspect a patch's diff and recorded test results."),
                 _entry("/copy patch PATCH_ID", "Copy a specific patch's diff."),
                 Line("Use the short or full patch ID. Viewing never runs code.", "muted"))
            _patch_guide()
        if key == "/implement":
            emit(_entry("Fix src/cart.py", "Find matching files and tests, then confirm before sending."),
                 _entry("/ask TEXT", "Ask a question even if it sounds like an edit."),
                 _entry("/implement --preview TEXT", "Check the patch request locally before sending it."),
                 _entry("/implement TEXT", "Request a patch for review before applying it."),
                 _entry("/implement --target=README.md TEXT", "Edit a tracked README.md or a Markdown file under docs/."),
                 _entry("/patches PATCH_ID", "Read the proposed diff and review the tests."))
            _patch_guide()
            emit(_entry("/implement --preview --repair=PATCH_ID TEXT",
                        "Preview a repair when a new test failed on both the base and the proposed change."),
                 Line("Remove --preview to request a patch. Replace PATCH_ID with the proposal's ID.", "muted"),
                 Line("To test or apply in the console, type yes and then the requested short patch ID (or full ID if asked).", "muted"))
