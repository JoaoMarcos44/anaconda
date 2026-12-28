"""Help for copying and reviewing patches stays useful on a small terminal."""
import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import console_ui, i18n, terminal, theme
from anaconda_harness.conversation import Conversation, Prompt


SHORT_ACTIONS = {
    "copy": ("/copy", "/copy 1", "/copy patch", "/copy chat"),
    "patches": ("/patches", "/patches PATCH_ID", "/copy patch PATCH_ID"),
    "implement": ("/implement --preview TEXT", "/implement TEXT", "/patches PATCH_ID",
                  "/test PATCH_ID", "/apply PATCH_ID"),
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Local help reached a provider")

    monkeypatch.setattr(Conversation, "ask", unexpected)
    monkeypatch.setattr(Prompt, "submit", unexpected)


@pytest.mark.parametrize("topic", SHORT_ACTIONS)
@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width,height", [(38, 18), (48, 24), (79, 24), (100, 24)])
def test_compact_code_help_fits_and_points_to_full_guide(
        topic, language, width, height, rich_tty, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("LINES", str(height))
    rich_tty(width=width)
    state = terminal.Session(data_dir=tmp_path / "profile", skill="code-review", effort="low")
    state.chat.history = [("keep", "this")]
    before = state.chat_settings()
    with i18n.using(language):
        state.execute(f"/help {topic}")
        text = capsys.readouterr().out
        lines = text.splitlines()
        assert len(lines) <= height - 5
        assert all(theme.cells(line) <= width for line in lines)
        assert " --- " not in text
        for action in SHORT_ACTIONS[topic]:
            assert i18n.usage(action) in text
        assert i18n.usage(f"/help {topic} all") in text
    assert state.chat_settings() == before and state.chat.history == [("keep", "this")]
    assert not state.data_dir.exists()


@pytest.mark.parametrize("topic,alias", [("copy", "copiar"), ("implement", "implementar")])
def test_portuguese_aliases_stay_compact_in_english(topic, alias, rich_tty, capsys, monkeypatch):
    monkeypatch.setenv("LINES", "18")
    rich_tty(width=38)
    with i18n.using("en"):
        terminal.Session().execute(f"/help {alias}")
        text = capsys.readouterr().out
        lines = text.splitlines()
        assert len(lines) <= 13 and all(theme.cells(line) <= 38 for line in lines)
        assert f"Also accepted as /{alias}" in text
        for action in SHORT_ACTIONS[topic]:
            assert action in text
        assert f"/help {topic} all" in text


@pytest.mark.parametrize("topic,examples", [
    ("copy", ("/copy 1", "/copy patch", "/copy chat", "/copy 1 FILE")),
    ("patches", ("/patches PATCH_ID", "/copy patch PATCH_ID", "/test PATCH_ID")),
    ("implement", ("/implement --preview", "/patches PATCH_ID", "/test PATCH_ID",
                   "/apply PATCH_ID", "/implement --preview --repair=PATCH_ID TEXT")),
])
def test_plain_and_expanded_help_keep_complete_examples(topic, examples, capsys, rich_tty, monkeypatch):
    state = terminal.Session()
    with i18n.using("en"):
        monkeypatch.setattr(theme, "_is_tty", lambda stream: False)
        state.execute(f"/help {topic}")
        plain = capsys.readouterr().out
        rich_tty(width=79)
        state.execute(f"/help {topic} all")
        expanded = " ".join(capsys.readouterr().out.split())
    for example in examples:
        assert example in plain
        assert example in expanded


@pytest.mark.parametrize("english,portuguese", [
    ("copy", "copiar"), ("patches", "patches"), ("implement", "implementar"),
])
def test_portuguese_aliases_open_their_local_full_guides(english, portuguese, rich_tty, capsys):
    rich_tty(width=79)
    state = terminal.Session()
    with i18n.using("pt"):
        state.execute(f"/ajuda {portuguese} all")
        text = capsys.readouterr().out
        for action in SHORT_ACTIONS[english]:
            assert i18n.usage(action) in " ".join(text.split())


@pytest.mark.parametrize("prefix", [
    "/help copy ", "/help /patches al", "/help implement a",
    "/ajuda copiar ", "/ajuda patches a", "/ajuda implementar al",
])
def test_tab_completes_full_code_help(prefix):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    choices = list(completer.get_completions(Document(prefix), CompleteEvent(completion_requested=True)))
    assert len(choices) == 1
    assert prefix[:len(prefix) + choices[0].start_position] + choices[0].text == prefix.rpartition(" ")[0] + " all"


@pytest.mark.parametrize("language, copy, implement, link", [
    ("en", "/copy", "/implement TEXT", "/help"),
    ("pt", "/copiar", "/implementar TEXTO", "/ajuda"),
])
@pytest.mark.parametrize("width, height", [(22, 15), (23, 15), (37, 18), (39, 18), (78, 24)])
def test_code_help_leaves_the_first_step_and_full_guide_above_a_focused_prompt(
        rich_tty, capsys, tmp_path, monkeypatch, language, copy, implement, link, width, height):
    monkeypatch.setenv("LINES", str(height))
    rich_tty(width=width)
    state = terminal.Session(data_dir=tmp_path / "empty", skill="responsible-disclosure", effort="persistent")
    with i18n.using(language):
        for topic, first in (("copy", copy), ("patches", "/patches"), ("implement", implement)):
            state.execute(f"/help {topic}")
            text = capsys.readouterr().out
            lines = text.splitlines()
            visible = height - (9 if width <= 23 else 7)
            assert len(lines) <= visible, (topic, width, text)
            assert all(theme.cells(line) <= width for line in lines)
            assert first in text
            full_topic = {"copy": copy[1:], "implement": implement.split()[0][1:]}.get(topic, topic)
            full = f"{link} {full_topic} all"
            assert full in lines[-1], text
            assert sum(full in line for line in lines) == 1
            if topic == "implement":
                assert ("--preview" if language == "en" else "--previa") in text
                for action in ("/test", "/apply", "/patches"):
                    assert i18n.usage(action) in text
            if topic == "copy":
                assert f"{copy} 1" in text and f"{copy} patch" in text and f"{copy} chat" in text
            state.execute(full)
            expanded = " ".join(capsys.readouterr().out.split())
            assert len(expanded.split()) > len(text.split())
    assert not state.data_dir.exists()


@pytest.mark.parametrize("topic", ["implement", "patches", "copy"])
@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("rich", [False, True])
def test_code_help_distinguishes_temporal_previews_from_completed_results(
        rich_tty, capsys, language, topic, rich):
    if rich:
        rich_tty(width=79)
    with i18n.using(language):
        terminal.Session().execute(f"/help {topic} all")
        out = " ".join(capsys.readouterr().out.split())
    if topic == "copy":
        if language == "en":
            assert "Draft code #N" in out and "/copy N" in out and "last completed answer" in out
        else:
            assert "Código proposto #N" in out and "/copiar N" in out and "última resposta concluída" in out
    elif language == "en":
        assert "Current code" in out and "Draft" in out and "no files change" in out
        assert "VALIDATED" in out and "static checks" in out and "after confirmation" in out
        assert "without a test plan" in out and "documents" in out
        assert "For code, repeat tests and apply the changes if they pass." not in out
    else:
        assert "Código atual" in out and "Rascunho" in out and "nenhum arquivo muda" in out
        assert "VALIDADO" in out and "verificações estáticas" in out and "após a confirmação" in out
        assert "sem plano de testes" in out and "documentos" in out


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("topic", SHORT_ACTIONS)
def test_code_help_aligns_descriptions_in_one_column_when_they_fit(language, topic, rich_tty, capsys):
    rich_tty(width=79)
    with i18n.using(language):
        terminal.Session().execute(f"/help {topic}")
        lines = capsys.readouterr().out.splitlines()
        columns = set()
        for action in SHORT_ACTIONS[topic]:
            usage = i18n.usage(action)
            match, = [line for line in lines if line.startswith(usage + "  ")]
            columns.add(theme.cells(match) - theme.cells(match[len(usage):].lstrip()))
        assert len(columns) == 1


@pytest.mark.parametrize("width", [37, 38, 39, 40, 49])
@pytest.mark.parametrize("language, description", [
    ("en", ("Offline", "Get a diff", "Review", "In a copy", "Edit files")),
    ("pt", ("Só local", "Propor", "Revisar", "Em cópia", "Gravar")),
])
def test_compact_implementation_guide_explains_each_effect_once(language, description, width, rich_tty, capsys):
    rich_tty(width=width)
    with i18n.using(language):
        terminal.Session().execute("/help implement")
        screen = capsys.readouterr().out
        assert "Location" not in screen
        lines = [line for line in screen.splitlines() if line.startswith("/")]
        assert len(lines) == len(description)
        for command, hint, line in zip(SHORT_ACTIONS["implement"], description, lines, strict=True):
            assert line.split() == [*i18n.usage(command).split(), *hint.split()], line
            assert theme.cells(line) <= width


@pytest.mark.parametrize("language, command, topic, pair", [
    ("pt", "ajuda", "patches", "Exemplo: /patches PATCH_ID (no terminal: anaconda patches PATCH_ID)"),
    ("en", "help", "patches", "Example: /patches PATCH_ID (in the shell: anaconda patches PATCH_ID)"),
    ("pt", "ajuda", "implementar", 'Exemplo: /implementar --previa --alvo=src/loja.py Corrija o total '
     '(no terminal: anaconda implementar --previa --repo . --scope src --alvo src/loja.py "Corrija o total")'),
    ("en", "help", "implement", 'Example: /implement --preview --target=src/loja.py Fix the total '
     '(in the shell: anaconda implement --preview --repo . --scope src --target src/loja.py "Fix the total")'),
])
def test_one_shot_help_and_flags_include_a_localized_shell_example_once(
        monkeypatch, capsys, tmp_path, language, command, topic, pair):
    from anaconda_harness import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(i18n.ENVIRONMENT, language)
    assert cli.main([command, topic]) == 0
    standard = capsys.readouterr()
    assert standard.err == "" and standard.out.count(pair) == 1
    assert "/patches PATCH_ID" in standard.out
    assert cli.main([topic, "--help"]) == 0
    assert capsys.readouterr() == standard


@pytest.mark.parametrize("lang", ["en", "pt"])
@pytest.mark.parametrize("width", [38, 80, 120])
def test_patch_shell_example_only_uses_space_in_the_expanded_guide(lang, width, capsys, rich_tty, monkeypatch):
    monkeypatch.setenv("LINES", "18")
    rich_tty(width=width)
    with i18n.using(lang):
        session = terminal.Session()
        session.execute("/help patches")
        compact = capsys.readouterr().out.splitlines()
        assert len(compact) <= 13 and all(theme.cells(line) <= width for line in compact)
        assert "anaconda patches" not in "\n".join(compact)
        session.execute("/help patches all")
        full = capsys.readouterr().out.splitlines()
        assert all(theme.cells(line) <= width for line in full)
        assert sum(line.rstrip().endswith("anaconda patches PATCH_ID") for line in full) == 1
        assert any(line.rstrip().endswith("/patches PATCH_ID") for line in full)
