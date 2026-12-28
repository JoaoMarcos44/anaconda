"""The skill tutorial and every advertised shortcut share the real console parser."""
import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import cli, console_ui, terminal
from anaconda_harness.commands import COMMANDS, ENGLISH_HELP, FOCUS_COMMANDS, command_name, parse_command
from anaconda_harness.conversation import Conversation, Prompt
from anaconda_harness.review import SKILLS


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A tutorial or skill selection reached a provider")

    monkeypatch.setattr(Conversation, "ask", unexpected)
    monkeypatch.setattr(Prompt, "submit", unexpected)


@pytest.mark.parametrize("command", ["/help skill", "/help /skills"])
def test_tutorial_is_english_and_read_only(command, capsys, tmp_path):
    state = terminal.Session(data_dir=tmp_path / "profile", skill="code-review")
    state.chat.history.append(("private question", "private answer"))
    state.chat.approved = True
    state.execute(command)
    text = capsys.readouterr().out
    assert "/skill ---" in text and "Active focus" in text and "code-review" in text
    assert "anaconda --console ---" in text
    assert "/skill code-review" in text and "/skill off ---" in text
    assert "/ask TEXT --- Send a question to the selected provider." in text
    assert "/budget tokens TEXT ---" in text and "/login sign-in ---" in text
    assert "/help ---" in text and "/help keys ---" in text
    assert "Replace TEXT" in text and "PATCH_ID" in text
    assert "/compact preview ---" in text and "/context-window ---" in text
    assert "/compact ---" in text and "locally" in text and "latest" in text
    assert "/analyze" in text and "/create --preview shop" in text and "/implement" in text
    assert "Find files related to cart" in text and "Fix src/cart.py" in text
    assert "/repo PATH" in text and "List local repositories" in text
    assert "Read src/cart.py" in text and "number" in text
    assert "/patches PATCH_ID ---" in text and "/test PATCH_ID ---" in text
    assert "/models ---" in text and "/model 1 ---" in text and "/help effort ---" in text
    assert "/provider ---" in text
    assert "starts a new chat" in text and "private" not in text
    for name in SKILLS:
        assert f"/{name} --- " in text
    assert "revisão" not in text and "Foco" not in text and "\x1b" not in text
    assert state.skill == "code-review" and state.chat.approved and len(state.chat.history) == 1
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("command", ["/skill", "/skills"])
def test_skill_catalog_is_short_english_and_read_only(command, capsys, tmp_path):
    state = terminal.Session(data_dir=tmp_path / "profile", skill="code-review")
    state.chat.history.append(("private question", "private answer"))
    state.chat.approved = True
    state.execute(command)
    text = capsys.readouterr().out
    assert "Review skills" in text and "Active focus: code-review" in text
    for number, name in enumerate(SKILLS, 1):
        assert f"{number}. /{name}" in text
    assert "/help skills" in text and "/skill off" in text and "private" not in text
    assert len(text.splitlines()) <= 23
    assert state.skill == "code-review" and state.chat.approved and len(state.chat.history) == 1
    assert not list(tmp_path.iterdir())


def test_command_and_explanation_fit_together_in_an_80_column_console(capsys):
    terminal.Session().execute("/skill")
    lines = capsys.readouterr().out.splitlines()
    assert all(get_cwidth(line) <= 80 for line in lines), max(lines, key=get_cwidth)


@pytest.mark.parametrize(("command", "expected"), [
    ("/help repo", ("List local repositories", "number", "Enter", "/index", "/search", "/clear")),
    ("/help scope", ("/scope src", "/scope .", "chat sources")),
    ("/help read", ("Read src/cart.py", "/more", "HEAD")),
    ("/help search", ("Find files related to cart", "Where is total defined?", "Find count_items", "/scope")),
])
def test_discovery_help_explains_the_next_step_locally(command, expected, capsys, tmp_path):
    state = terminal.Session(data_dir=tmp_path / "profile")
    state.execute(command)
    out = capsys.readouterr().out
    assert all(phrase in out for phrase in expected)
    assert not state.data_dir.exists()


def test_discovery_explanations_follow_the_interface_language(capsys):
    from anaconda_harness import i18n

    state = terminal.Session()
    with i18n.using("pt"):
        for command in ("/help skills", "/help repo", "/help search", "/help implement"):
            state.execute(command)
    text = capsys.readouterr().out
    assert "/repo CAMINHO --- Selecionar" in text and "Use /limpar para esquecer" in text
    assert "Buscar módulos e testes correspondentes." in text
    assert "Look in nearby" not in text and "Search committed" not in text
    assert "Ask a question even" not in text and "Edit a tracked" not in text


def test_tutorial_create_example_is_a_local_preview(tmp_path, capsys):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    state.execute("/create --preview shop")
    out = capsys.readouterr().out
    assert "shop" in out and "app.py" in out
    assert not list(tmp_path.iterdir()) and state.repo == tmp_path


@pytest.mark.parametrize("focus", SKILLS)
def test_each_advertised_shortcut_activates_the_real_focus_and_can_be_turned_off(focus, capsys):
    state = terminal.Session()
    assert parse_command("/" + focus.upper()) == ("/skill", focus)
    state.execute("/" + focus)
    assert state.skill == focus and SKILLS[focus] in state.chat_settings().instructions
    assert "Active focus" in capsys.readouterr().out
    state.chat.history.append(("q", "a"))
    state.execute("/skill " + focus)
    assert state.chat.history == [("q", "a")]
    state.execute("/skill off")
    assert state.skill is None and SKILLS[focus] not in state.chat_settings().instructions
    assert not state.chat.history
    out = capsys.readouterr().out
    assert "general" in out and "new chat" in out and "recomeçou" not in out


def test_help_for_shortcut_explains_without_activating(capsys):
    state = terminal.Session()
    state.execute("/help code-review")
    output = capsys.readouterr().out
    assert "/code-review" in output and SKILLS["code-review"] in output
    assert "/skill off" in output and state.skill is None
    assert cli.main(["help", "skill"]) == 0 and "/compact ---" in capsys.readouterr().out
    assert cli.main(["skill"]) == 0 and "/context-window ---" in capsys.readouterr().out
    assert cli.main(["help"]) == 0
    help_text = capsys.readouterr().out
    assert "/skill" in help_text and "/compact" in help_text and "/context-window" in help_text
    assert "Comandos da sessão" not in help_text


@pytest.mark.parametrize("name", SKILLS)
def test_each_focus_has_a_copyable_example_without_changing_the_chat(name, capsys):
    session = terminal.Session(skill="context-builder")
    session.chat.history = [("previous", "answer")]
    session.execute(f"/help {name}")
    text = capsys.readouterr().out
    assert SKILLS[name] in text and "Example question" in text
    example, = [line.strip() for line in text.splitlines() if line.strip().startswith("/ask ")]
    assert parse_command(example) == ("/perguntar", example.removeprefix("/ask "))
    assert session.skill == "context-builder" and session.chat.history == [("previous", "answer")]


@pytest.mark.parametrize("name", SKILLS)
@pytest.mark.parametrize("width", [39, 40, 79])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_interactive_skill_help_is_short_local_and_shows_the_active_focus(
        name, width, language, rich_tty, capsys, tmp_path):
    from anaconda_harness import i18n, skill_ui
    from anaconda_harness.commands import SKILL_HINTS

    rich_tty(width=width)
    state = terminal.Session(skill="code-review", data_dir=tmp_path / "profile")
    state.chat.history = [("previous", "answer")]
    with i18n.using(language):
        state.execute(f"/help {name}")
        text = capsys.readouterr().out
        lines = text.splitlines()
        heading = i18n.tr("Active focus" if name == state.skill else "Review focus")
        assert "/" + name in lines[0] and heading in " ".join(lines[:2])
        assert all(get_cwidth(line) <= width for line in lines)
        assert " --- " not in text and "Input:" not in text
        flat = " ".join(text.split())
        assert i18n.tr(SKILL_HINTS[name]) in flat
        assert f"/skill {name}" in flat and "/skill off" in flat
        assert i18n.tr("Changing the focus starts a new chat. Selecting a focus sends nothing.") in flat
        example = i18n.usage("/ask") + " " + i18n.tr(skill_ui._EXAMPLES[name])
        assert example in flat and i18n.tr("Example question") in flat
        if width >= 79:
            assert len(lines) <= 11
            assert any(line.strip() == example for line in lines)
        else:
            assert len(lines) <= 13  # Leave five rows for input on a 40x18 terminal.
            for command in (f"/skill {name}", "/skill off", i18n.usage(f"/help {name} all")):
                assert any(line.strip().endswith(command) for line in lines)
            assert i18n.tr("Help stays local. /ask sends your question to the selected provider.") in flat
        assert state.skill == "code-review" and state.chat.history == [("previous", "answer")]
        assert not state.data_dir.exists()


@pytest.mark.parametrize("width", [None, 38, 39, 40, 79])
@pytest.mark.parametrize("language,guide", [
    ("en", "Use /context on for Git sources."),
    ("pt", "Use /contexto on para fontes Git."),
])
@pytest.mark.parametrize("suffix", ["", " all"])
def test_context_builder_help_explains_sources_without_enabling_them(
        width, language, guide, suffix, request, capsys, tmp_path):
    from anaconda_harness import i18n, theme

    if width is not None:
        request.getfixturevalue("rich_tty")(width=width)
    assert theme.mode().rich is (width is not None)
    state = terminal.Session(skill="code-review", data_dir=tmp_path / "profile")
    with i18n.using(language):
        state.execute("/context off")
        state.chat.history = [("earlier question", "answer")]
        capsys.readouterr()
        state.execute("/help context-builder" + suffix)
        text = capsys.readouterr().out
        assert guide in " ".join(text.split())
        assert text.index(i18n.usage("/context on")) < text.index(i18n.usage("/ask"))
        if width:
            assert all(get_cwidth(line) <= width for line in text.splitlines())
            if not suffix:
                assert len(text.splitlines()) <= (11 if width == 79 else 13)
    assert state.sources_declined and not state.use_sources
    assert state.skill == "code-review" and state.chat.history == [("earlier question", "answer")]
    assert not state.data_dir.exists()


@pytest.mark.parametrize("language,summary", [("en", "Who sees what"), ("pt", "Quem vê o quê")])
def test_isolation_summary_describes_a_review(language, summary, rich_tty, capsys):
    from anaconda_harness import i18n

    rich_tty(width=38)
    with i18n.using(language):
        terminal.Session().execute("/help skills")
        row, = (line for line in capsys.readouterr().out.splitlines() if line.startswith("/data-isolation"))
        assert " ".join(row.split()) == "/data-isolation " + summary


@pytest.mark.parametrize("width", [38, 39, 40, 48, 79, 80, 120])
@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("active", [None, "code-review", "responsible-disclosure"])
def test_skill_guide_keeps_the_whole_catalog_next_to_its_actions(
        width, language, active, rich_tty, tmp_path, capsys):
    from anaconda_harness import i18n
    from anaconda_harness.commands import SKILL_HINTS, SKILL_SUMMARIES

    rich_tty(width=width)
    state = terminal.Session(skill=active, data_dir=tmp_path / "profile")
    state.chat.history = [("keep", "this")]
    with i18n.using(language):
        state.execute("/help skills")
        text = capsys.readouterr().out
        lines = text.splitlines()
        flat = " ".join(text.split())
        assert all(get_cwidth(line) <= width for line in lines)
        assert " --- " not in text and "/patches" not in text
        assert " ".join(i18n.tr_field("Active focus", active or "general")) in flat
        assert i18n.tr("Review skills") in lines[0]
        assert len(lines) <= 19
        for name in SKILL_HINTS:
            hint = SKILL_SUMMARIES[name] if width <= 48 else SKILL_HINTS[name]
            assert any(" ".join(row.split()) == f"/{name} {i18n.tr(hint)}" for row in lines)
        assert "/skill off" in flat and i18n.usage("/help " + (active or "code-review")) in flat
        full = i18n.usage("/help skills all")
        assert any(full in line for line in lines)
        if width <= 48:
            assert i18n.tr("Changing focus starts a new chat.") in flat
        else:
            assert any(line.strip().startswith(full) for line in lines)
        state.execute(full)
        expanded = capsys.readouterr().out
        rows = expanded.splitlines()
        tutorial = " ".join(expanded.split())
        assert " --- " not in expanded and all(get_cwidth(row) <= width for row in rows)
        assert i18n.tr("Skill tutorial") in tutorial
        assert all(i18n.tr(hint) in tutorial for hint in SKILL_HINTS.values())
        assert i18n.usage("/effort 2 high") in tutorial and i18n.usage("/model 1") in tutorial
        if width >= 79:
            offsets = []
            for name, description in SKILL_HINTS.items():
                row = next(row for row in rows if row.strip().startswith(f"/{name}  "))
                offsets.append(get_cwidth(row[:row.index(i18n.tr(description))]))
            assert len(set(offsets)) == 1
            if language == "en":
                assert not [line for line in rows if line.startswith("    ")]  # One row per example at 80 columns.
        assert i18n.usage("/compact preview") in tutorial and i18n.usage("/help effort") in tutorial
        assert i18n.usage("/implement --preview TEXT") in tutorial
        assert state.skill == active and state.chat.history == [("keep", "this")]
        assert not state.data_dir.exists()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("active", [None, "responsible-disclosure"])
def test_skill_index_still_fits_when_switching_to_full_descriptions(language, active, rich_tty, capsys):
    from anaconda_harness import i18n

    state = terminal.Session(skill=active)
    with i18n.using(language):
        for width in range(38, 81):
            rich_tty(width=width)
            state.execute("/help skills")
            lines = capsys.readouterr().out.splitlines()
            assert len(lines) <= 19 and all(get_cwidth(line) <= width for line in lines), width


@pytest.mark.parametrize("width", [23, 31, 36, 37, 38])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_very_narrow_skill_index_keeps_each_summary_together(width, language, rich_tty, capsys):
    from anaconda_harness import i18n
    from anaconda_harness.commands import SKILL_SUMMARIES

    rich_tty(width=width)
    with i18n.using(language):
        terminal.Session(skill="responsible-disclosure").execute("/help skills")
        lines = capsys.readouterr().out.splitlines()
        assert all(get_cwidth(line) <= width for line in lines)
        flat = " ".join(" ".join(lines).split())
        assert i18n.usage("/help responsible-disclosure") in flat
        assert i18n.tr("Active focus") + " responsible-disclosure" in flat
        for name, hint in SKILL_SUMMARIES.items():
            start = next(i for i, row in enumerate(lines) if row.strip().startswith("/" + name))
            assert any(i18n.tr(hint) in row for row in lines[start:start + 2])


@pytest.mark.parametrize("name", SKILLS)
@pytest.mark.parametrize("language", ["en", "pt"])
def test_expanded_skill_help_keeps_the_full_instruction_available(name, language, rich_tty, capsys):
    from anaconda_harness import i18n

    rich_tty(width=79)
    state = terminal.Session(skill="code-review")
    with i18n.using(language):
        state.execute(f"/help {name}")
        guide = capsys.readouterr().out
        full = i18n.usage(f"/help {name} all")
        assert any(line.strip().startswith(full) for line in guide.splitlines())
        state.execute(full)
        text = capsys.readouterr().out
        assert i18n.tr(SKILLS[name]) in " ".join(text.split())
        assert i18n.tr("Example question") in text and " --- " not in text
        assert state.skill == "code-review" and not state.chat.history


@pytest.mark.parametrize("prefix", [
    "/help skills ", "/help skill a", "/help /code-review al", "/ajuda evidence-review ",
    "/help effort ", "/help /effort al", "/ajuda esforco a",
])
def test_tab_offers_all_only_for_topics_with_a_full_guide(prefix):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    event = CompleteEvent(completion_requested=True)
    choice, = completer.get_completions(Document(prefix), event)
    assert prefix[:len(prefix) + choice.start_position] + choice.text == prefix.rpartition(" ")[0] + " all"
    for invalid in ("/help provider a", "/help missing a", "/help code-review all extra"):
        assert not list(completer.get_completions(Document(invalid), event))


def test_repository_help_distinguishes_static_sources_from_running_tests(capsys):
    session = terminal.Session()
    session.execute("/help forensics")
    text = capsys.readouterr().out
    assert "/forensics --language=Java ---" in text and "/forensics --language=Rust ---" in text
    assert "binaries" in text and "without running" in text
    session.execute("/help implement")
    text = capsys.readouterr().out
    assert "/implement --preview " in text and "/patches PATCH_ID ---" in text and "/test PATCH_ID ---" in text
    assert "before sending" in text and "review" in text
    assert "/implement --preview --repair=PATCH_ID TEXT ---" in text
    assert "short patch ID" in text and "/apply PATCH_ID ---" in text
    assert "Fix src/cart.py" in text and "/ask TEXT" in text and "README.md" in text
    session.execute("/help create")
    text = capsys.readouterr().out
    assert "/create --preview shop ---" in text and "/create shop ---" in text
    assert "initial commit" in text and "shop/app.py" in text
    assert session.skill is None and not session.chat.history


@pytest.mark.parametrize("rich", [False, True])
@pytest.mark.parametrize(("topic", "syntax"), [
    ("modelo", "/model [ID|N [LEVEL]]"),
    ("esforco", "/effort [ID|N] [LEVEL|auto]"),
    ("ler", "/read PATH[:LINE]"),
    ("implementar", "/implement [--preview] [--target=PATH] [--new-file=PATH.py] [--tests=PATH] TEXT"),
])
def test_english_help_shows_only_the_name_of_a_portuguese_alias(topic, syntax, rich, request, monkeypatch, capsys):
    monkeypatch.setenv("ANACONDA_LANG", "en")
    if rich:
        request.getfixturevalue("rich_tty")(width=180)
    terminal.Session().execute(f"/help {topic}")
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    assert sum(line.startswith(syntax + " ---") for line in lines) == 1
    assert [line for line in lines if "Also accepted as " in line] == [f"Also accepted as /{topic}"]
    assert parse_command(f"/{topic}") == parse_command(syntax.split()[0])


@pytest.mark.parametrize("command", ["/ajuda ler", "/help ler"])
def test_portuguese_help_keeps_its_portuguese_syntax(command, monkeypatch, capsys):
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    terminal.Session().execute(command)
    text = capsys.readouterr().out
    assert "/ler CAMINHO[:LINHA]" in text and "ler o arquivo em HEAD" in text
    assert "Also accepted as" not in text


@pytest.mark.parametrize("width,height", [(38, 18), (39, 18), (47, 24), (64, 24), (79, 18), (100, 19)])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_small_effort_help_keeps_shortcuts_and_every_level_visible_above_the_prompt(
        width, height, language, monkeypatch, rich_tty, tmp_path, capsys):
    from anaconda_harness import codex_models, i18n, model_ui

    monkeypatch.setattr(codex_models, "catalog", lambda: pytest.fail("local help opened the catalog"))
    monkeypatch.setenv("LINES", str(height))
    rich_tty(width=width)
    state = terminal.Session(data_dir=tmp_path / "profile", skill="code-review", effort="low")
    state.chat.history = [("keep", "this")]
    before = state.chat_settings()
    with i18n.using(language):
        state.execute("/help effort")
        lines = capsys.readouterr().out.splitlines()
        assert len(lines) <= height - 5  # Leave space for the composer and toolbar.
        assert all(get_cwidth(line) <= width for line in lines)
        assert i18n.tr("Reasoning depth") in lines[0]
        assert any(row.strip().startswith(i18n.usage("/effort 2 high")) for row in lines)
        full = i18n.usage("/help effort all")
        assert any(full in line for line in lines)
        for level, hint in model_ui.EFFORT_SUMMARIES.items():
            assert any(" ".join(row.split()).startswith(f"{level} {i18n.tr(hint)}") for row in lines)
        assert "Ctrl+C" in lines[-1]
        state.execute(full)
        guide = " ".join(capsys.readouterr().out.split())
        for level, hint in model_ui.EFFORT_HINTS.items():
            assert f"{level} {i18n.tr(hint)}" in guide
        assert i18n.usage("/effort high") in guide and "gpt-6.3-astra" in guide
        assert state.chat_settings() == before and state.chat.history == [("keep", "this")]
        assert not state.model_ids and not state.data_dir.exists()


@pytest.mark.parametrize("language", ["en", "pt"])
def test_one_long_effort_example_does_not_stack_every_level(language, rich_tty, monkeypatch, capsys):
    from anaconda_harness import i18n, model_ui

    monkeypatch.setenv("LINES", "24")
    with i18n.using(language):
        for width in range(30, 38):
            rich_tty(width=width)
            terminal.Session().execute("/help effort")
            lines = capsys.readouterr().out.splitlines()
            assert len(lines) <= 19 and all(get_cwidth(line) <= width for line in lines), width
            text = " ".join(" ".join(lines).split())
            assert i18n.usage("/help effort all") in text and "Ctrl+C" in text
            for level, hint in model_ui.EFFORT_SUMMARIES.items():
                assert f"{level} {i18n.tr(hint)}" in text


@pytest.mark.parametrize("width", [40, 64, 79, 80, 120])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_interactive_effort_help_groups_shortcuts_above_comparable_levels(
        width, language, monkeypatch, rich_tty, capsys):
    from anaconda_harness import codex_models, i18n, model_ui, theme

    monkeypatch.setattr(codex_models, "catalog", lambda: pytest.fail("local help opened the catalog"))
    # A tall console has space for the full guide even when its columns are narrow.
    monkeypatch.setenv("LINES", "60" if width < 79 else "24")
    rich_tty(width=width)
    state = terminal.Session(skill="code-review", effort="low")
    before = state.chat_settings()
    with i18n.using(language):
        state.execute("/help effort")
        text = capsys.readouterr().out
        lines = text.splitlines()
        assert " --- " not in text and all(theme.cells(line) <= width for line in lines)
        command = i18n.usage("/effort")
        shortcuts = [command + suffix for suffix in (" gpt-6.3-astra", " 2 high", " high", " auto")]
        heading = next(i for i, line in enumerate(lines) if i18n.tr("Reasoning levels") in line)
        for shortcut in shortcuts:
            assert any(line.strip().startswith(shortcut) for line in lines[:heading])
        assert i18n.tr("Changing models starts a new chat.") in " ".join(text.split())
        levels = " ".join(" ".join(lines[heading + 1:]).split())
        for level, hint in model_ui.EFFORT_HINTS.items():
            assert f"{level} {i18n.tr(hint)}" in levels
        assert "gpt-6.3-astra" in levels and "Ctrl+C" in levels
        assert state.chat_settings() == before and not state.model_ids
        if language == "en" and width >= 79:
            assert len(lines) <= 19  # A 24-row screen still has room for the prompt and toolbar.
            assert "saved" in text.lower() and "time and tokens" in text
            assert "catalog" in text.lower()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [38, 39, 48, 64, 79, 120])
def test_keyboard_guide_keeps_menu_controls_and_display_settings_together(
        language, width, rich_tty, tmp_path, capsys):
    from anaconda_harness import i18n

    rich_tty(width=width)
    state = terminal.Session(data_dir=tmp_path / "profile", skill="code-review")
    state.chat.history = [("keep", "this")]
    with i18n.using(language):
        state.execute("/help keys")
        text = capsys.readouterr().out
        lines = text.splitlines()
        assert i18n.tr("Keyboard shortcuts") in lines[0] and " --- " not in text
        assert len(lines) <= (13 if width < 68 else 19)
        assert all(get_cwidth(line) <= width for line in lines)
        divider = next(i for i, row in enumerate(lines) if i18n.tr("Accessibility") in row)
        keys = ("Tab", "Shift+Tab", "Up / Down", "Enter", "Backspace", "Esc", "Ctrl+C", "Ctrl+D", "Ctrl+L")
        for key in keys:
            assert any(line.strip().startswith(i18n.tr(key) + "  ") for line in lines[:divider]), key
        for setting in ("NO_COLOR=1", "ANACONDA_REDUCED_MOTION=1"):
            assert any(line.strip().startswith(setting + "  ") for line in lines[divider + 1:]), setting
        if language == "en":
            back = next(row.casefold() for row in lines if row.strip().startswith("Backspace"))
            assert all(word in back for word in ("model", "effort", "empty"))
            assert any("Ctrl+L" in line and "chat" in line for line in lines)
            if width >= 79:
                assert "empty effort prompt" in text and "Ctrl+C twice" in text
        assert state.skill == "code-review" and state.chat.history == [("keep", "this")]
        assert not state.data_dir.exists()


@pytest.mark.parametrize("topic", ["model", "models"])
@pytest.mark.parametrize("width", [38, 39, 48, 64, 79, 100])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_model_guide_leads_with_paired_selection_and_preserves_the_current_chat(
        topic, width, language, monkeypatch, rich_tty, tmp_path, capsys):
    from anaconda_harness import codex, codex_models, i18n

    def unexpected(*args, **kwargs):
        pytest.fail("Local model help must work offline")

    monkeypatch.setattr(codex_models, "catalog", unexpected)
    monkeypatch.setattr(codex, "logged_in", unexpected)
    rich_tty(width=width)
    state = terminal.Session(data_dir=tmp_path / "profile", skill="code-review", effort="low")
    state.chat.history = [("keep", "this")]
    before = state.chat_settings()
    with i18n.using(language):
        state.execute("/help " + topic)
        text = capsys.readouterr().out
        rows = text.splitlines()
        flat = " ".join(text.split())
        assert " --- " not in text and all(get_cwidth(line) <= width for line in rows)
        assert "Codex" in rows[0] and "Enter" in text
        actions = ("/effort", "/effort 2 high", "/help effort", "/models", "/model 1", "/model ID", "/context-window")
        for command in actions:
            assert any(line.strip().startswith(i18n.usage(command) + "  ") for line in rows), command
        assert text.index(i18n.usage("/effort 2 high")) < text.index(i18n.usage("/model 1"))
        for notice in ("Changing models starts a new chat.", "Changing effort keeps this chat.",
                       "The catalog can be cached. Listing a model does not verify account access."):
            assert i18n.tr(notice) in flat
        assert len(rows) <= (13 if width < 64 and language == "en" else 19)
        assert state.chat_settings() == before and state.chat.history == [("keep", "this")]
        assert not state.model_ids and not state.data_dir.exists()


def test_model_help_explains_effort_without_checking_login_or_changing_settings(monkeypatch, capsys):
    from anaconda_harness import codex, codex_models

    def unexpected(*args, **kwargs):
        pytest.fail("Reading the guide must not check an account")

    monkeypatch.setattr(codex_models, "catalog", unexpected)
    monkeypatch.setattr(codex, "logged_in", unexpected)
    state = terminal.Session()
    initial = state.chat_settings()
    state.execute("/skill")
    state.execute("/help effort")
    state.execute("/help models")
    text = capsys.readouterr().out
    assert "/model gpt-6.3-astra persistent ---" in text and "only" in text
    assert "/effort auto ---" in text and "more tokens" in text and "catalog" in text
    assert "/context-window" in text and "account access" in text
    assert text.count("/effort 2 high ---") == 2 and "/help effort ---" in text
    assert state.chat_settings() == initial and state.effort is None and not state.model_ids


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [38, 39, 48, 64, 79, 120])
def test_provider_help_distinguishes_saved_choices_from_the_current_session(
        language, width, rich_tty, tmp_path, capsys, monkeypatch):
    from anaconda_harness import console_preferences, i18n

    monkeypatch.setattr(console_preferences, "load", lambda *args: pytest.fail("help read the profile"))
    rich_tty(width=width)
    state = terminal.Session(data_dir=tmp_path / "profile", skill="code-review", effort="low")
    state.inline_choices = True
    state.chat.history = [("keep", "this")]
    before = state.chat_settings()
    with i18n.using(language):
        state.execute("/help provider")
        text = capsys.readouterr().out
        rows = text.splitlines()
        flat = " ".join(text.split())
        assert " --- " not in text and all(get_cwidth(row) <= width for row in rows)
        assert len(rows) <= (13 if language == "en" and width < 64 else 19)
        for action in ("/provider", "/provider codex", "/provider claude-code"):
            assert any(row.strip().startswith(i18n.usage(action) + "  ") for row in rows)
        assert i18n.usage("/effort") in text
        assert i18n.tr("Switching providers starts a new chat.") in flat
        assert i18n.tr("The console first loads saved choices or defaults for each provider.") in flat
        assert i18n.tr("Switching back restores the last choices used in this session.") in flat
        if language == "en":
            assert "model identity" in flat and "Claude Code" in flat and "Codex" in flat
            if width >= 64:
                assert "startup options" in flat
        assert state.chat_settings() == before and state.chat.history == [("keep", "this")]
        assert not state.provider_choices and not state.data_dir.exists()


def test_provider_guide_explains_review_limits_without_changing_the_session(capsys):
    state = terminal.Session(skill="code-review")
    state.chat.history = [("keep", "this")]
    for topic in ("provider", "audit"):
        state.execute("/help " + topic)
        guide = capsys.readouterr().out
        assert "/provider ---" in guide and "Codex" in guide and "Claude Code" in guide
        assert "model identity" in guide
        assert "saved choices or defaults" in guide and "last choices used in this session" in guide
        assert "startup options" in guide
    state.execute("/provider")
    report = capsys.readouterr().out
    assert "Destination: Codex CLI" in report and "Chat: available" in report
    assert "Formal review: unavailable" in report and "before sending" in report
    assert state.provider == "codex" and state.skill == "code-review"
    assert state.chat.history == [("keep", "this")]
    state.execute("/provider claude-code")
    report = capsys.readouterr().out
    assert "A new chat started." in report and "Claude Code (local CLI)" in report
    assert "Formal review: available" in report and "requested model" in report
    assert not state.chat.history and state.skill == "code-review"
    with pytest.raises(ValueError, match="Choose a provider"):
        state.execute("/provider unknown")


def test_english_help_covers_all_session_commands_and_examples(capsys):
    state = terminal.Session()
    state.execute("/help")
    text = capsys.readouterr().out
    commands = [line.split()[0] for line in text.splitlines() if line.lstrip().startswith("/")]
    assert {command_name(key) for key in commands} == set(COMMANDS)
    assert "Chat and context" in text and "Software development" in text and "Investigations" in text
    for topic, phrase in (("login", "sign-in"), ("search", "imports:"), ("compact", "keep 2"),
                          ("context-window", "UTF-8"), ("patches", "diff")):
        state.execute("/help " + topic)
        detail = capsys.readouterr().out
        assert phrase in detail and "Exemplo" not in detail
    assert cli.main(["skill", "--help"]) == 0 and "Skill tutorial" in capsys.readouterr().out
    assert cli.main(["code-review", "--help"]) == 0 and "Review focus" in capsys.readouterr().out
    assert state.skill is None


def test_tutorial_help_uses_only_real_commands_and_retains_the_active_focus(capsys):
    state = terminal.Session(skill="evidence-review")
    state.execute("/help skills")
    lines = capsys.readouterr().out.splitlines()
    rows = [line.strip().partition(" --- ") for line in lines if line.lstrip().startswith("/")]
    assert len(rows) >= len(SKILLS) + 12
    for example, separator, explanation in rows:
        assert separator and explanation and parse_command(example) is not None
    actions = {example: parse_command(example) for example, _, _ in rows}
    assert actions["/ask TEXT"] == ("/perguntar", "TEXT")
    assert actions["/budget tokens TEXT"] == ("/orcamento", "tokens TEXT")
    assert actions["/login sign-in"] == ("/login", "entrar")
    assert actions["/effort 2 high"] == ("/esforco", "2 high")
    assert actions["/help keys"] == ("/ajuda", "english keys")
    assert state.skill == "evidence-review"


def test_focus_shortcuts_do_not_accept_text_or_accidentally_forward_unknown_names(capsys):
    state = terminal.Session(skill="code-review")
    for command in ("/skill no-such-skill", "/regression-review extra text", "/skills unknown", "/code-revew"):
        with pytest.raises(ValueError):
            state.execute(command)
    assert state.skill == "code-review"
    assert parse_command("/ask /code-review") == ("/perguntar", "/code-review")
    assert parse_command("compact the introduction of my README") is None
    assert parse_command("/context on") == ("/contexto", "on")
    assert parse_command("/window") == ("/context-window", "")
    assert parse_command("/forensics --language=Rust") == ("/analisar", "--language=Rust")


def test_following_context_window_advice_stays_in_english_and_local(capsys):
    session = terminal.Session()
    session.chat.binding = session.chat_settings(), None
    session.chat.history = [("one", "A" * 800), ("two", "B" * 800)]
    session.execute("/compact")
    session.execute("/context-window")
    session.execute("/budget tokens What should I test next?")
    out = capsys.readouterr().out
    assert "Local prompt preview" in out and "Earlier excerpts included: 1/1" in out
    assert "No data was sent" in out and "/clear keep 0" in out and "What should I test" not in out
    assert len(session.chat.history) == len(session.chat.excerpts) == 1
    for command, message in (
        ("/clear keep 0", "Git context preserved"),
        ("/budget", "Prompt limit"),
        ("/context off", "Git sources in chat: off"),
        ("/clear", "Cleared the chat and cached context"),
    ):
        session.execute(command)
        assert message in capsys.readouterr().out


def test_context_help_explains_chat_resets_before_the_user_changes_settings(capsys):
    session = terminal.Session()
    session.chat.history = [("retain me", "ok")]
    for topic, example in (
        ("budget", "/budget tokens Which tests cover empty orders?"),
        ("context", "/context off"),
        ("context-window", "/compact preview"),
        ("clear", "/clear keep 2"),
    ):
        session.execute("/help " + topic)
        out = capsys.readouterr().out
        assert example + " --- " in out
        if topic in {"budget", "context"}:
            assert "starts a new chat" in out
    assert session.chat.history == [("retain me", "ok")]


def test_misspelled_focus_id_after_skills_stays_local(capsys):
    with pytest.raises(ValueError, match="Unknown review focus"):
        terminal.Session().execute("skills code-revew")
    assert cli.main(["skills", "code-revew"]) == 1
    assert "Unknown review focus" in capsys.readouterr().err


@pytest.mark.parametrize("question", ["skills available for testing?", "skills existentes"])
def test_plural_in_a_shell_question_stays_conversational(monkeypatch, question):
    asked = []
    monkeypatch.setattr(Conversation, "ask", lambda self, text, *a, **kw: asked.append(text) or {"answer": "ok"})
    assert cli.main(question.split()) == 0
    assert asked == [question]


@pytest.mark.parametrize("focus", ["off", *SKILLS])
def test_plural_with_a_focus_is_a_local_command_in_both_parsers(focus, capsys):
    assert parse_command(f"skills {focus}") == ("/skill", focus)
    assert cli.main(["skills", focus]) == 0
    out = capsys.readouterr().out
    assert "Active focus" in out
    if focus != "off":
        assert f"anaconda --console --skill {focus}" in out
        assert "only to this command" in out


def test_pasted_shell_hint_starts_the_console_with_the_selected_focus(capsys, monkeypatch, tmp_path):
    import io
    import sys

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("/context-window\n/skill off\n/exit\n"))
    assert cli.main(["code-review"]) == 0
    line, = [line for line in capsys.readouterr().out.splitlines() if "anaconda --console --skill" in line]
    assert cli.main(line.strip().split()[1:]) == 0
    out = capsys.readouterr().out
    assert "Active focus: code-review" in out and "Active focus: general" in out
    assert "only to this command" not in out and not list(tmp_path.iterdir())


@pytest.mark.parametrize("topic", ["report", "history", "integrity", "findings"])
def test_saved_analysis_help_links_the_id_to_the_local_history(topic, capsys):
    state = terminal.Session(skill="evidence-review")
    state.execute("/help " + topic)
    out = capsys.readouterr().out
    assert "/history ---" in out and "/report AUDIT_ID ---" in out
    assert "anaconda history" in out and "anaconda report AUDIT_ID" in out
    assert state.audit_id is None and state.skill == "evidence-review"


def test_starting_a_command_surfaces_the_tutorial_and_context_tools_first():
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    event = CompleteEvent(completion_requested=True)
    for line in ("", "/"):
        entries = list(completer.get_completions(Document(line), event))
        assert [item.text for item in entries[:4]] == ["/skill", "/compact", "/context-window", "/help"]
        assert all(item.display_meta_text for item in entries)
        assert {item.text for item in entries} == ENGLISH_HELP.keys() | FOCUS_COMMANDS.keys()
    assert [c.text for c in completer.get_completions(Document("/aju"), event)] == ["/ajuda"]


def test_tab_keeps_matching_english_commands_together_when_names_overlap():
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    event = CompleteEvent(completion_requested=True)
    english = ENGLISH_HELP.keys() | FOCUS_COMMANDS.keys()
    prefixes = {key[:i] for key in english for i in range(2, len(key) + 1)}
    for prefix in sorted(prefixes):
        options = {c.text for c in completer.get_completions(Document(prefix), event)}
        assert options == {key for key in english if key.startswith(prefix)}, prefix
    for prefix, command in (("/modeLO", "/modelo"), ("/compacTA", "/compactar"), ("/aj", "/ajuda")):
        assert command in {c.text for c in completer.get_completions(Document(prefix), event)}


def test_tab_completes_actions_and_describes_each_focus():
    commands = terminal.completion_commands()
    completer = console_ui._ConsoleCompleter(commands)
    event = CompleteEvent(completion_requested=True)
    for line, expected in (("/skill code", "code-review"), ("/skills reg", "regression-review"),
                           ("/compa", "/compact"), ("/compact ", "preview"), ("/compact preview ", "keep"),
                           ("/code-re", "/code-review"), ("/context-w", "/context-window")):
        options = {c.text: c for c in completer.get_completions(Document(line), event)}
        assert expected in options
        if expected.endswith("-review") or expected in {"preview", "keep"}:
            assert options[expected].display_meta_text and "revisão" not in options[expected].display_meta_text
    for name in SKILLS:
        assert "/" + name in commands
    assert "Show all commands" in commands["/help"]
    assert "sign-in" in commands["/login"]


@pytest.mark.parametrize("prefix", ["/compact keep ", "/compact preview keep "])
def test_tab_explains_which_turns_each_compaction_setting_keeps(prefix):
    from anaconda_harness.conversation import MAX_PAIRS

    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    event = CompleteEvent(completion_requested=True)
    choices = list(completer.get_completions(Document(prefix), event))
    assert [choice.text for choice in choices] == [str(n) for n in range(MAX_PAIRS + 1)]
    assert "latest" in choices[0].display_meta_text and "default" in choices[1].display_meta_text
    assert "full turns" in choices[-1].display_meta_text
    assert not list(completer.get_completions(Document(prefix + "9"), event))


def test_help_tab_only_offers_working_english_topics(capsys):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    options = completer.get_completions(Document("/help "), CompleteEvent(completion_requested=True))
    topics = {item.text: item.display_meta_text for item in options}
    assert set(topics) == {name[1:] for name in ENGLISH_HELP.keys() | FOCUS_COMMANDS.keys()} | {"all", "english", "keys"}
    assert topics["keys"] == "Keyboard shortcuts and accessibility"
    session = terminal.Session()
    for name in topics:
        session.execute(f"/help {name}")
        text = capsys.readouterr().out
        assert text and "Exemplo:" not in text and "Comandos da sessão" not in text
        if name == "keys":
            assert "Tab ---" in text and "Ctrl+C" in text and "NO_COLOR" in text
    assert session.skill is None and not session.chat.history


@pytest.mark.parametrize("command", ["help", "search", "login", "cache", "patches", "repo", "skill", "code-review"])
def test_english_shell_help_uses_the_same_explanation_as_the_console(command, capsys):
    terminal.Session().execute("/help " + command)
    expected = capsys.readouterr().out
    assert cli.main([command, "--help"]) == 0
    assert capsys.readouterr().out == expected


def test_tutorial_related_toolbar_hints_are_in_english():
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=DummyOutput())
        ui._session.default_buffer.reset(document=Document("/"))
        hint = "".join(value for _, value in ui._toolbar())
        assert all(word in hint for word in ("Tab", "/skill", "/context-window", "/compact", "/help"))
        assert "/ajuda" not in hint and "completar" not in hint
        for command, phrase in (("/skill", "NAME"), ("/help", "COMMAND"), ("/login", "sign-in"),
                                ("/search", "QUERY"), ("/code-review", "Review edge cases"),
                                ("/compact", "preview"), ("/window", "/window")):
            ui._session.default_buffer.reset(document=Document(command))
            text = "".join(value for _, value in ui._toolbar())
            assert command in text and phrase in text, text
            assert "/ajuda" not in text


@pytest.mark.parametrize("name", ["ask", "create", "implement", "test", "apply", "scope", "read", "repo", "search"])
def test_incomplete_tutorial_commands_show_english_syntax_in_each_interface(name, capsys):
    label = "/" + name
    syntax = ENGLISH_HELP[label][0]
    session = terminal.Session()
    if name in {"repo", "scope"}:
        # In the console these commands show the current place and how to change it.
        session.execute(label)
        assert f"Use {label} {syntax}." in capsys.readouterr().out
    else:
        with pytest.raises(ValueError) as error:
            session.execute(label)
        assert str(error.value) == f"Use {label} {syntax}."
    assert cli.main([name]) == 1
    err = capsys.readouterr().err
    if name == "implement":
        assert "Use anaconda implement --preview TEXT" in err
        assert "--repo, --scope and --authorized" in err and "Nothing was sent" in err
    else:
        assert f"Use anaconda {name} {syntax}." in err
    assert not session.chat.history


def test_context_errors_explain_how_to_recover_without_sending_a_question(capsys, monkeypatch):
    import io
    import sys

    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("/budget 2\n/budget tokens Long\n/budget 100\n"
                                               "/budget preview Hello\n/cache extra\n/skill\n/exit\n"))
    assert terminal.session() == 0
    out = capsys.readouterr().out
    assert "Question exceeds the limit of 2 UTF-8 bytes" in out
    assert "Prompt exceeds the local budget" in out and "/budget" in out
    assert "/cache takes no arguments" in out and "/help cache" in out
    assert "Review skills" in out
    assert cli.main(["budget", "tokens", "Long", "--budget-bytes", "100"]) == 1
    assert "anaconda budget" in capsys.readouterr().err


def test_unknown_slash_command_points_to_english_help_without_echoing_the_message(capsys):
    with pytest.raises(ValueError, match=r"^Unknown command\. Use /help to see commands\.$"):
        terminal.Session().execute("/xyzzy private words")
    assert cli.main(["/xyzzy", "private words"]) == 1
    err = capsys.readouterr().err
    assert "Unknown command. Use anaconda help to see commands." in err
    assert "private words" not in err


def test_unknown_skill_shortcuts_and_invalid_window_arguments_stay_local():
    state = terminal.Session()
    with pytest.raises(ValueError, match=r"Did you mean /code-review\?"):
        state.execute("/code-revew")
    with pytest.raises(ValueError, match="takes no arguments"):
        state.execute("/context-window extra")
    assert state.skill is None


def test_requests_in_plain_words_are_shown_in_portuguese_and_work(monkeypatch, capsys):
    from anaconda_harness.commands import parse_command
    from anaconda_harness.development_intent import request_intent
    from anaconda_harness.skill_ui import show_tutorial
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    show_tutorial()
    out = capsys.readouterr().out
    for request, action in (("Liste repositórios locais", "repositories"), ("Encontre arquivos relacionados a cart", "explore"),
                            ("Leia src/cart.py", "read"), ("Corrija src/cart.py", "implement")):
        assert request in out
        assert request_intent(request, parse_command(request)).action == action
    assert "List local repositories" not in out and "Fix src/cart.py" not in out
