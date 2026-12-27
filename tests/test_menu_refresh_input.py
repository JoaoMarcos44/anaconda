"""Only a current Git completion can become prompt text, including after editing or undo."""
from io import StringIO
from uuid import uuid4

import pytest
from prompt_toolkit.buffer import CompletionState
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, path_completion, policy, prompt_privacy, terminal
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    repo = tmp_path_factory.mktemp("menu") / "repo"
    paths = ["src/archive.py", "src/current.py", "src/withdrawn.py"]
    fixture_repository(repo, {path: "x = 1\n" for path in paths}, "Editor")
    return repo, paths


@pytest.mark.parametrize("change", ["unchanged", "before_render", "after_render"])
@pytest.mark.parametrize("prefix, selected, keys, current, revised", [
    ("/read ", True, ":12", "archive.py:12", ":12"),
    ("/ler ", True, "\x1b[200~:7-9\x1b[201~", "archive.py:7-9", ":7-9"),
    ("/ler ", True, "\x01\x05", "archive.py", ""),
    ("/read ", True, "\x07", "archive.py", ""),
    ("/read ", False, "\x0e:3", "archive.py:3", ":3"),
    ("/ler ", False, "\x10:4", "withdrawn.py:4", ":4"),
    ("/read ", True, "\t\x1f", "archive.py", ""),
    ("/ler ", True, "\r\x1f", "archive.py", ""),
    ("/read ", True, "\t\x1b[A", "archive.py", "/help"),
], ids=["type", "paste", "home-end", "dismiss", "ctrl-n", "ctrl-p", "undo-tab", "undo-enter", "recall"])
def test_edits_never_accept_an_obsolete_completion(project, tmp_path, monkeypatch, change, prefix, selected, keys, current, revised):
    monkeypatch.setenv("ANACONDA_LANG", "pt" if prefix == "/ler " else "en")
    repo, paths = project
    profile = tmp_path / "profile"
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    original = Document(prefix + "src/")
    screen = StringIO()

    def revoke():
        policy.set_policy(profile, repo, ["src"], [paths[0], paths[-1]], False)

    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(screen, lambda: Size(rows=22, columns=96)))
        ui._session.history.append_string("/help")
        prompt = ui._session.prompt

        def after_render(app):
            app.after_render -= after_render
            revoke()
            screen.seek(0)
            screen.truncate()

        def open_menu(*, pre_run):
            def prepare():
                pre_run()
                buffer = ui._session.default_buffer
                buffer.document = original
                choices = list(ui._completer.get_completions(original, CompleteEvent(completion_requested=True)))
                assert [item.text for item in choices] == paths
                buffer.complete_state = CompletionState(original, choices)
                if selected:
                    buffer.go_to_completion(2)
                    buffer.save_to_undo_stack()  # the previous selection when cycling with Tab
                    buffer.go_to_completion(0)
                if change == "before_render":
                    revoke()
                elif change == "after_render":
                    ui._session.app.after_render += after_render
                pipe.send_text(keys + "\r\r")
            return prompt(pre_run=prepare)

        monkeypatch.setattr(ui._session, "prompt", open_menu)
        menu = path_completion.Menu(session)
        line = ui.read(repo, "src", session.model, scope_root="src", menu=menu)
        expected = current if change == "unchanged" else revised
        assert line == (expected if expected == "/help" else original.text + expected)
        assert ui._session.history.get_strings() == (["/help"] if expected == "/help" else ["/help", line])
        if change != "unchanged":
            assert "archive.py" not in screen.getvalue() and "withdrawn.py" not in screen.getvalue()
            assert menu.paths() == (paths[1],)


@pytest.mark.parametrize("language, command", [("pt", "/ler "), ("en", "/read ")])
def test_protected_names_never_reach_suggestions_screen_or_recall(tmp_path, monkeypatch, language, command):
    monkeypatch.setenv("ANACONDA_LANG", language)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    marker = uuid4().hex
    hidden = [f"src/{part}/ação.py" for part in (marker + "@empresa.invalid", marker + "%40empresa.invalid",
                                                 "senha=" + marker)]
    public = "src/private/ação.py"
    excluded = "src/omitted/ação.py"
    fixture_repository(repo, {path: "def total(): pass\n" for path in [public, excluded, *hidden]}, "Editor")
    policy.set_policy(profile, repo, ["src"], ["src/omitted"], False)
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    menu = path_completion.Menu(session)
    assert set(menu.paths()) == {public, *hidden}
    screen = StringIO()
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(screen, lambda: Size(rows=22, columns=96)))
        pipe.send_text(command + "src\\\t\r")
        assert ui.read(repo, "src", session.model, menu=menu) == command + public
        for text, expected in [
            (command + "aç", [public]), ("/scope src/", ["src/private", public]),
            ("/search defs:total@src/", [public]), ("/implementar --alvo=src/", [public]),
            ("Explique src/", [public]), ("/read " + public + ":t", ["total"]),
        ]:
            options = list(ui._completer.get_completions(Document(text), CompleteEvent(completion_requested=True)))
            assert [item.text for item in options] == expected
            assert all(marker not in str((item.display, item.display_meta)) for item in options)
        for path in hidden:
            line = command + path
            assert not ui.bring_back(line)
            pipe.send_text("\x1b[200~" + line + "\x1b[201~\t\r")
            with pytest.raises(prompt_privacy.SensitivePrompt):
                ui.read(repo, "src", session.model, menu=menu)
            assert ui._session.history.get_strings() == [command + public]
            pipe.send_text("\x1b[A\r")
            assert ui.read(repo, "src", session.model, menu=menu) == command + public
        assert marker[:8] not in screen.getvalue() and "omitted" not in screen.getvalue()
        assert "ação.py" in screen.getvalue()


def test_dismissing_a_menu_keeps_the_tab_after_a_field_name(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"token_parser.py": "x = 1\n", "token_reader.py": "y = 1\n"}, "Editor")
    session = terminal.Session(repo=repo, data_dir=profile)
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(StringIO(), lambda: Size(rows=22, columns=96)))
        prompt = ui._session.prompt

        def open_menu(*, pre_run):
            def prepare():
                pre_run()
                original = Document("/read token")
                buffer = ui._session.default_buffer
                buffer.document = original
                choices = list(ui._completer.get_completions(original, CompleteEvent(completion_requested=True)))
                assert [item.text for item in choices] == ["token_parser.py", "token_reader.py"]
                buffer.complete_state = CompletionState(original, choices)
                policy.set_policy(profile, repo, ["."], ["token_parser.py"], False)
                pipe.send_text("\t<redacted>\r")
            return prompt(pre_run=prepare)

        monkeypatch.setattr(ui._session, "prompt", open_menu)
        assert ui.read(repo, ".", session.model, menu=path_completion.Menu(session)) == "/read token\t<redacted>"
