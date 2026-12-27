"""English shortcuts must share the original routing, privacy and consent checks."""
import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import cli, console_history, console_ui, i18n, terminal
from anaconda_harness.commands import parse_command
from anaconda_harness.conversation import Conversation, Prompt
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def no_send(*args, **kwargs):
        pytest.fail("A local command reached the provider path")

    monkeypatch.setattr(Conversation, "ask", no_send)
    monkeypatch.setattr(Prompt, "submit", no_send)


def test_read_and_preview_use_the_local_cli_without_recording_the_question(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/shop.py": "def price(): return 17\n", "other.py": "x = 2\n"}, "shop")
    args = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile)]
    assert cli.main([*args, "read", "src/shop.py"]) == 0
    assert "return 17" in capsys.readouterr().out
    assert cli.main([*args, "/read", "other.py"]) != 0
    assert "x = 2" not in capsys.readouterr().out
    question = "What is price() in src/shop.py? 🍏"
    assert cli.main([*args, "budget", "preview", question]) == 0
    preview = capsys.readouterr().out
    assert "src/shop.py" in preview and question not in preview and "other.py" not in preview
    assert cli.main([*args, "orcamento", "prever", question]) == 0
    assert capsys.readouterr().out == preview
    assert console_history.history_line(f"/budget preview {question}") is None
    assert not profile.exists()


def test_clear_keeps_whole_turns_and_the_question_text_is_not_rewritten():
    session = terminal.Session()
    session.chat.history = [("one", "1"), ("two", "2")]
    session.execute("/clear keep 1")
    assert session.chat.history == [("two", "2")]
    session.execute("/clear keep 0")
    assert not session.chat.history
    assert parse_command("/BUDGET Preview preview  keep ler") == ("/orcamento", "prever preview  keep ler")
    assert parse_command("/ask /clear keep 0") == ("/perguntar", "/clear keep 0")
    assert parse_command("read the next lines and explain them") is None
    assert parse_command("analyze why the test failed") is None


def test_english_reference_reuses_the_local_help_path(capsys):
    for args in (["help", "english"], ["help", "budget"], ["budget", "--help"]):
        assert cli.main(args) == 0
        assert "/budget preview TEXT" in capsys.readouterr().out
    assert cli.main(["ajuda", "orcamento"]) == 0
    assert "/orcamento prever TEXTO" in capsys.readouterr().out


def test_completion_uses_the_language_of_the_alias_and_the_same_inventory():
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.paths = ("src/shop.py",)
    for prefix, expected in (("/budget ", "preview"), ("/clear ", "keep"), ("/orcamento ", "prever"),
                             ("/read src/sh:2", "src/shop.py:2"), ("/help eng", "english")):
        choices = completer.get_completions(Document(prefix), CompleteEvent(completion_requested=True))
        expected_choices = [expected, "tokens"] if prefix in {"/budget ", "/orcamento "} else [expected]
        assert [c.text for c in choices] == expected_choices


@pytest.mark.parametrize("language, label", [("en", "folder"), ("pt", "pasta")])
@pytest.mark.parametrize("command", ["/scope", "/escopo"])
def test_completion_localizes_only_the_folder_label(language, label, command):
    with i18n.using(language):
        completer = console_ui._ConsoleCompleter(terminal.completion_commands())
        completer.paths = ("pasta/app.py",)
        options = completer.get_completions(Document(command + " pa"), CompleteEvent(completion_requested=True))
        assert [(item.text, item.display_meta_text) for item in options] == [
            ("pasta", label), ("pasta/app.py", ""),
        ]


@pytest.mark.parametrize("typo, expected", [("implementr", "implement"), ("esforc", "effort"), ("lerr", "read")])
def test_typo_matching_a_portuguese_alias_suggests_the_english_command(typo, expected, capsys):
    with i18n.using("en"):
        with pytest.raises(ValueError) as caught:
            terminal.Session().execute("/" + typo)
        assert f"Did you mean /{expected}?" in terminal._error_blocks(caught.value)[0].text
        forms = ["/" + typo] if expected == "implement" else ["/" + typo, typo]
        for word in forms:
            assert cli.main([word]) != 0
            assert f"Did you mean anaconda {expected}?" in capsys.readouterr().err


@pytest.mark.parametrize("rich", [False, True])
def test_create_help_examples_follow_the_interface_even_for_an_alias(capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    with i18n.using("en"):
        terminal.Session().execute("/ajuda criar")
        help_text = capsys.readouterr().out
        assert "/create --preview --new-file=adder/calc.py adder Add integers" in help_text
        assert "Somar inteiros" not in help_text and i18n.tr("Somar inteiros") == "Somar inteiros"
        shell = 'anaconda create --preview adder --new-file adder/calc.py "Add integers"'
        assert shell in help_text
        if rich:
            assert any(line.strip().startswith("Console") and "/create --preview" in line for line in help_text.splitlines())
            assert any(line.strip().startswith("Shell") and line.endswith(shell) for line in help_text.splitlines())
            terminal.Session().execute("/help create")
            english = capsys.readouterr().out
            assert english.count(shell) == 1 and english.count("/create --preview --new-file=adder/calc.py") == 1
    with i18n.using("pt"):
        terminal.Session().execute("/ajuda criar")
        portuguese = capsys.readouterr().out
        assert "Somar inteiros" in portuguese and "adder/calc.py" not in portuguese
        if rich:
            assert "Terminal" in portuguese and "anaconda criar --previa" in portuguese


@pytest.mark.parametrize("rich", [False, True])
def test_english_resume_labels_the_old_destination_without_changing_saved_text(
        monkeypatch, tmp_path, capsys, request, rich):
    from anaconda_harness import terminal_dispatch

    if rich:
        request.getfixturevalue("rich_tty")
    saved = {"provider": "claude", "model": "old-model", "scope": ".", "budget_tokens": 5000,
             "audit_id": None, "blue": False, "skill": None, "use_sources": False, "stale": False,
             "objective": "Somar inteiros"}
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *args: saved)
    with i18n.using("en"):
        session = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
        session.execute("/resume")
        output = " ".join(capsys.readouterr().out.split())
        assert "Destination: Claude (retired API)" in output and "API retirada" not in output
        assert "Somar inteiros" in output and session.provider == "claude"
        assert "/provider claude-code" in output and "/provider codex" in output


def test_rsi_cycle_alias_requires_the_same_explicit_authorization(tmp_path, capsys):
    assert cli.main(["rsi", "cycle", "--repo", str(tmp_path), "--scope", ".", "--dev-set", str(tmp_path)]) != 0
    assert "--authorized" in capsys.readouterr().err
    with pytest.raises(ValueError, match="anaconda rsi cycle"):
        terminal.Session().execute("rsi cycle")


def test_completing_a_bare_verb_produces_an_explicit_console_command():
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.paths = ("src/shop.py",)
    event = CompleteEvent(completion_requested=True)
    options = [c.text for c in completer.get_completions(Document("rea"), event)]
    assert "/read" in options and "read" not in options
    assert not list(completer.get_completions(Document("read src"), event))
    line = "/read src"
    choice, = completer.get_completions(Document(line), event)
    assert parse_command(line[:choice.start_position] + choice.text) == ("/ler", "src/shop.py")


def test_preview_and_implementation_aliases_obey_consent_rules(tmp_path, capsys):
    assert parse_command("budget preview private text") == ("/orcamento", "prever private text")
    assert cli.main(["--repo", str(tmp_path), "--scope", ".", "implement", "fix the sum"]) != 0
    assert "--authorized" in capsys.readouterr().err
    assert cli.main(["apply", "1234", "--authorized"]) != 0
    assert capsys.readouterr().err


def test_english_options_select_the_same_lenses_and_patch_tests():
    from anaconda_harness.patch_ui import _split_tests

    parser = cli._build_parser()
    for english, legacy in (("--lens", "--lente"), ("--auto-lenses", "--lentes-auto"),
                            ("--coverage", "--cobertura"), ("--tests", "--testes")):
        value = ["example"] if english in {"--lens", "--tests"} else []
        assert parser.parse_args([english, *value]) == parser.parse_args([legacy, *value])
    assert _split_tests("--tests=tests/shop.py fix the sum") == (("tests/shop.py",), "fix the sum")


@pytest.mark.parametrize(("words", "command"), [
    (["raed", "src/shop.py"], "read"),
    (["buget", "preview", "Where is price calculated?"], "budget"),
    (["buget", "tokens", "Where is price calculated?"], "budget"),
    (["orcament", "tokens", "Onde está o preço?"], "orcamento"),
])
def test_mistyped_local_shell_commands_do_not_send_arguments(words, command, capsys):
    assert cli.main(words) == 2
    err = capsys.readouterr().err
    assert "anaconda " + command in err
    assert words[-1] not in err


@pytest.mark.parametrize("command", ["ask", "/perguntar"])
def test_explicit_question_can_discuss_a_mistyped_command(command, monkeypatch):
    captured = []

    def answer(self, question, *args, **kwargs):
        captured.append(question)
        return {"answer": "OK"}

    monkeypatch.setattr(Conversation, "ask", answer)
    question = "buget preview example"
    assert cli.main([command, question]) == 0
    assert captured == [question]
