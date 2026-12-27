"""Check round five of CLI presentation changes while preserving JSON and exit codes."""
from __future__ import annotations

import io
import os
import subprocess
import sys

import pytest

from anaconda_harness import cli, console_history, terminal


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(repo):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=", "commit", "-qm", "fixture")


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    (repo / "app" / "db.py").write_text("import os\n\n\ndef busca(nome):\n    return nome\n", encoding="utf-8")
    commit(repo)
    return repo, tmp_path / "perfil"


@pytest.fixture
def no_send(monkeypatch):
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    monkeypatch.setattr(terminal.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))


def _console(lines, data_dir, monkeypatch, capsys, **kwargs):
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join([*lines, "/sair"]) + "\n"))
    assert terminal.session(data_dir=data_dir, **kwargs) == 0
    return capsys.readouterr().out


# ---------------------------------------------------------------- item 1: Git Bash converts /command into a path


_MSYS_ENVS = {
    "git-for-windows": ({"EXEPATH": "C:\\Program Files\\Git\\bin", "MSYSTEM_PREFIX": "C:/Program Files/Git/mingw64"},
                        "C:/Program Files/Git"),
    "portable": ({"EXEPATH": "E:\\Apps\\PortableGit\\bin"}, "E:/Apps/PortableGit"),
    "scoop": ({"EXEPATH": "C:\\Users\\me\\scoop\\apps\\git\\current\\bin"},
              "C:/Users/me/scoop/apps/git/current"),
    "msys2": ({"MSYSTEM_PREFIX": "C:/msys64/ucrt64", "MINGW_PREFIX": "C:/msys64/ucrt64"}, "C:/msys64"),
}


@pytest.fixture
def msys(monkeypatch):
    """Git Bash as it really looks to a native Python: MSYSTEM plus the install root in the environment."""
    def activate(kind="git-for-windows"):
        for name in ("EXEPATH", "MSYSTEM_PREFIX", "MINGW_PREFIX"):
            monkeypatch.delenv(name, raising=False)
        environ, root = _MSYS_ENVS[kind]
        monkeypatch.setenv("MSYSTEM", "MINGW64")
        for name, value in environ.items():
            monkeypatch.setenv(name, value)
        return root
    return activate


@pytest.mark.parametrize("kind", sorted(_MSYS_ENVS))
def test_git_bash_converted_help_runs_the_help(kind, msys, capsys, no_send):
    root = msys(kind)
    assert cli.main([f"{root}/ajuda"]) == 0
    assert "Comandos da sessão" in capsys.readouterr().out


def test_msys2_prefix_form_is_also_a_command(msys, capsys, no_send):
    msys("msys2")
    assert cli.main(["C:/msys64/ucrt64/ajuda"]) == 0
    assert "Comandos da sessão" in capsys.readouterr().out


def test_git_bash_converted_command_keeps_its_arguments(msys, capsys, no_send):
    root = msys()
    assert cli.main([f"{root}/ajuda", f"{root}/ler"]) == 0  # ajuda's topic too
    assert "/ler" in capsys.readouterr().out


def test_git_bash_converted_command_help_flag(msys, capsys, no_send):
    root = msys()
    assert cli.main([f"{root}/ler", "--help"]) == 0
    assert "/ler CAMINHO" in capsys.readouterr().out


def test_git_bash_converted_unknown_name_is_refused_and_not_sent(msys, capsys, no_send):
    root = msys()
    assert cli.main([f"{root}/xyzzy"]) == 2
    err = capsys.readouterr().err
    assert "Unknown command: /xyzzy. Use anaconda help to see commands." in err
    assert "sem barra" not in err  # "anaconda xyzzy" would be sent as a question


def test_git_bash_converted_typo_suggests_the_command(msys, capsys, no_send):
    root = msys()
    assert cli.main([f"{root}/analizar"]) == 2
    err = capsys.readouterr().err
    assert "Comando desconhecido: /analizar. Você quis dizer anaconda analisar?" in err


@pytest.mark.parametrize("with_msys", [True, False])
def test_option_values_and_other_folders_named_git_are_never_rewritten(with_msys, msys, monkeypatch, tmp_path,
                                                                     capsys, no_send):
    if with_msys:
        msys()
    else:
        monkeypatch.delenv("MSYSTEM", raising=False)
    repo = tmp_path / "fx" / "Git" / "repo"
    (repo / "app").mkdir(parents=True)
    git(repo, "init", "-q")
    (repo / "app" / "m.py").write_text("x = 1\n", encoding="utf-8")
    commit(repo)
    code = cli.main(["--privacy", "--repo", repo.as_posix(), "--scope", "app", "--authorized",
                     "--ledger-dir", str(tmp_path / "perfil")])
    assert code == 0 and '"allowed_to_send"' in capsys.readouterr().out
    for argv in (["--repo", "C:/Users/me/git/repo", "--plan"], ["--scope", "D:/src/Git/config", "--plan"]):
        assert cli._undo_msys_words(argv) == argv


@pytest.mark.parametrize("word", ["C:/x/Git/foo", "C:/Users/me/git/ajuda", "D:/src/Git/config"])
def test_paths_outside_the_real_install_are_plain_words(word, msys, monkeypatch):
    msys()
    assert cli._msys_name(word) is None
    monkeypatch.delenv("MSYSTEM")
    assert cli._msys_name("C:/Program Files/Git/ajuda") is None  # PowerShell, cmd: nothing is converted


@pytest.mark.parametrize("action", ["achados", "findings"])
def test_findings_with_an_unknown_id_stays_local_and_suggests_history(action, capsys, no_send, project):
    repo, data = project
    code = cli.main([action, "audit_0123456789abcdef", "--repo", str(repo), "--ledger-dir", str(data)])
    assert code == 1  # unknown analysis: a local error, nothing sent
    error = capsys.readouterr().err
    assert "Analysis ID not found: audit_0123456789abcdef." in error
    assert "Use anaconda history --repo PATH" in error


def test_cli_hints_use_the_form_without_slash():
    from anaconda_harness import cli_help
    from anaconda_harness.display import human_error
    assert "anaconda /" not in " ".join(text for pair in cli_help.USAGE for text in pair)
    assert "anaconda achados ID_DA_ANÁLISE" in human_error("ID do achado não encontrado: x.", console=False)


# Items 2 to 4 cover localized Git output and directories outside a repository.


NOT_A_REPO = "Esta pasta não é um repositório Git. Use /repo CAMINHO ou rode git init."
NO_COMMITS = "O repositório ainda não tem commits. Rode git add . e git commit -m inicial."


@pytest.fixture
def plain_dir(tmp_path):
    folder = tmp_path / "solta"
    folder.mkdir()
    return folder


@pytest.fixture
def empty_repo(tmp_path):
    repo = tmp_path / "vazio"
    repo.mkdir()
    git(repo, "init", "-q")
    return repo


def test_repository_state_tells_folder_empty_and_ready(plain_dir, empty_repo, project):
    from anaconda_harness.snapshot import repository_state
    assert repository_state(plain_dir) == "none"
    assert repository_state(empty_repo) == "empty"
    assert repository_state(project[0]) == "repo"


def test_repo_on_a_plain_folder_says_it_is_not_git(plain_dir, tmp_path, monkeypatch, capsys):
    out = _console([f'/repo "{plain_dir}"'], tmp_path / "perfil", monkeypatch, capsys)
    assert NOT_A_REPO in out


def test_repo_without_commits_says_how_to_commit(empty_repo, tmp_path, monkeypatch, capsys):
    out = _console([f'/repo "{empty_repo}"', "/escopo app"], tmp_path / "perfil", monkeypatch, capsys)
    assert NO_COMMITS in out


def test_repo_success_shows_the_next_step(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"'], profile, monkeypatch, capsys)
    assert "Repository selected" in out and "Use /analyze" in out and "/scope" in out


def test_scope_outside_a_repository_is_refused(plain_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(plain_dir)
    out = _console(["/escopo qualquer/coisa", "/contexto"], tmp_path / "perfil", monkeypatch, capsys)
    assert NOT_A_REPO in out and "Selected scope" not in out


def test_welcome_warns_when_the_folder_is_not_git(plain_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(plain_dir)
    out = _console([], tmp_path / "perfil", monkeypatch, capsys)
    assert "No Git repository here. Use /repo PATH" in out


def test_welcome_is_quiet_inside_a_repository(project, monkeypatch, capsys):
    repo, profile = project
    monkeypatch.chdir(repo)
    assert "No Git repository" not in _console([], profile, monkeypatch, capsys)


def test_generic_git_failure_names_the_cause_when_known(plain_dir, empty_repo):
    from anaconda_harness.display import human_error
    assert human_error("Git command failed", console=True, repo=plain_dir) == NOT_A_REPO
    assert human_error("Git command failed", console=True, repo=empty_repo) == NO_COMMITS
    assert human_error("Git command failed", console=False, repo=plain_dir) == (
        "Esta pasta não é um repositório Git. Use --repo CAMINHO ou rode git init.")


@pytest.mark.parametrize("raised, console, expected", [
    ("Git tree exceeds entry limit", True, "O repositório tem arquivos demais para ler de uma vez (limite de 50000). "
                                           "Use /escopo PASTA para focar uma parte."),
    ("Git tree exceeds entry limit", False, "O repositório tem arquivos demais para ler de uma vez (limite de 50000). "
                                            "Use --scope PASTA para focar uma parte."),
    ("Git executable not found in absolute PATH entries", True,
     "O Git não foi encontrado. Rode winget install --id Git.Git em um terminal, abra outro terminal e tente de novo."
     if os.name == "nt" else "O Git não foi encontrado. Instale o Git e confira com git --version."),
    ("Git tree command failed", True, "O Git não conseguiu listar os arquivos do commit."),
    ("Git tree could not be read", False, "O Git não conseguiu listar os arquivos do commit."),
])
def test_more_git_errors_are_portuguese(raised, console, expected):
    from anaconda_harness.display import human_error
    assert human_error(raised, console=console) == expected


# Item 17 checks for missing Codex before confirmation.


def test_missing_codex_is_said_before_the_send_confirmation(project, monkeypatch, capsys):
    from anaconda_harness import codex, console_ui
    monkeypatch.setattr(terminal, "client_present", terminal._client_present)  # the real check (conftest fakes it)
    monkeypatch.setattr(codex, "installed_path", lambda: None)
    monkeypatch.setattr(console_ui, "ask", lambda *a, **k: pytest.fail("não deve pedir confirmação"))
    monkeypatch.setattr(terminal.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/perguntar onde fica a busca?"], profile, monkeypatch, capsys)
    assert "Codex CLI is not installed. Run npm install -g @openai/codex" in out and "check with /doctor." in out


def test_present_codex_keeps_the_flow(project, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(terminal.Conversation, "ask", lambda self, question, *a, **k: asked.append(question)
                        or {"answer": "ok"})
    repo, profile = project
    _console([f'/repo "{repo}"', "/perguntar onde fica a busca?"], profile, monkeypatch, capsys)
    assert asked == ["onde fica a busca?"]


# Items 5 to 11 cover keys, prompts, history and completion.


from contextlib import contextmanager  # noqa: E402

from prompt_toolkit.completion import CompleteEvent  # noqa: E402
from prompt_toolkit.data_structures import Size  # noqa: E402
from prompt_toolkit.document import Document  # noqa: E402
from prompt_toolkit.input import create_pipe_input  # noqa: E402
from prompt_toolkit.output import DummyOutput  # noqa: E402

from anaconda_harness import console_ui, theme  # noqa: E402


class _Output(DummyOutput):
    def get_size(self):
        return Size(rows=24, columns=100)


@contextmanager
def _ui(clock=None):
    kwargs = {} if clock is None else {"clock": clock}
    with create_pipe_input() as pipe:
        yield console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=_Output(), **kwargs), pipe


def _text(fragments):
    return "".join(text for _, text in fragments)


def test_ctrl_c_on_empty_prompt_twice_within_two_seconds_ends_the_session():
    with _ui(clock=iter([0.0, 1.5]).__next__) as (ui, pipe):
        pipe.send_text("\x03\x03")
        with pytest.raises(KeyboardInterrupt):
            ui.read("repo", ".", "modelo")


def test_first_ctrl_c_on_empty_prompt_only_warns():
    with _ui(clock=iter([0.0, 3.0]).__next__) as (ui, pipe):
        pipe.send_text("\x03\x03\r")  # the second touch is late: it warns again
        assert ui.read("repo", ".", "modelo") == ""


def test_ctrl_c_warning_is_shown_in_the_empty_prompt():
    with _ui(clock=iter([0.0]).__next__) as (ui, _):
        ui._ctrl_c.press(has_text=False)
        assert ui._placeholder() == [("class:muted", "Press Ctrl+C again or Ctrl+D to exit.")]


def test_ctrl_c_with_text_clears_and_ctrl_d_still_exits():
    with _ui(clock=iter([0.0, 0.5]).__next__) as (ui, pipe):
        pipe.send_text("texto\x03\r")
        assert ui.read("repo", ".", "modelo") == ""
    with _ui() as (ui, pipe):
        pipe.send_text("\x04")
        with pytest.raises(EOFError):
            ui.read("repo", ".", "modelo")


def test_failed_command_marks_the_prompt_with_a_glyph():
    with _ui() as (ui, _):
        ui.mark_error(True)
        assert ui._message()[-1] == ("class:warn", "! › ")
        ui.mark_error(False)
        assert ui._message()[-1] == ("class:prompt", "› ")


def test_no_color_marks_the_current_completion():
    style = theme._mono_style()
    for name in ("completion-menu.completion.current", "completion-menu.meta.completion.current"):
        attrs = style.get_attrs_for_style_str(f"class:{name}")
        assert attrs.reverse and attrs.bold


def test_help_keys_topic_and_footer(capsys):
    terminal._help("teclas")
    out = capsys.readouterr().out
    assert ("Tab completa · ↑/↓ comandos recentes · Ctrl+C limpa a linha ou cancela · "
            "Ctrl+C duas vezes ou Ctrl+D sai · Ctrl+L limpa a tela") in out
    assert "Sem animação: ANACONDA_REDUCED_MOTION=1 · Sem cores: NO_COLOR=1" in out
    terminal._help()
    assert "/ajuda teclas" in capsys.readouterr().out


def test_history_keeps_safe_commands_with_arguments_only():
    history = console_history.CommandHistory()
    lines = ["/analisar src", "escopo app/db.py", "/ler app/db.py:10", "/lentes auto", "/investigar CWE-89",
             "/repo C:/projetos/x", "/achados", "/buscar senha=123", "/perguntar minha senha é 123",
             "/implementar algo", "/decidir f_1 aceito nota", "/login entrar", "uma pergunta livre",
             "achados importantes no app.py?", "/ler " + "x" * 130]
    for line in lines:
        history.append_string(line)
    assert history.get_strings() == lines[:7]


@pytest.mark.parametrize("text, expected", [
    ("/lentes ", ["auto", "off", "cobertura"]),
    ("/config ", ["on", "off"]),
    ("/fatiar ", ["off"]),
    ("/caso ", ["off"]),
    ("/investigar ", ["off"]),
    ("/investigar CWE-89 ", ["criar", "detalhes"]),
    ("/daybreak ", ["on", "off", "status"]),
    ("/ajuda tec", ["teclas"]),
])
def test_tab_completes_subarguments(text, expected):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    found = [item.text for item in completer.get_completions(Document(text), CompleteEvent(completion_requested=True))]
    assert found == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("/ler src/tot:12", "src/total mensal.py:12"),
    ('/ler "src/tot":12', '"src/total mensal.py":12'),
    ('/ler "src/tot:12"', '"src/total mensal.py":12'),
    ('/fatiar "src/tot":12', '"src/total mensal.py":12'),
])
def test_tab_completes_a_source_reference_without_losing_its_line(text, expected):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.paths = ("src/total mensal.py", "src/total mensal.txt")
    completions = list(completer.get_completions(Document(text), CompleteEvent(completion_requested=True)))
    assert completions[0].text == expected
    assert completions[0].start_position == -len(text.split(maxsplit=1)[1])
    if text.startswith("/fatiar"):
        assert len(completions) == 1


@pytest.mark.parametrize("typed", ["/analisar ", "/escopo ", "/ler "])
def test_toolbar_says_paths_come_after_indexing(typed):
    with _ui() as (ui, _):
        ui._session.default_buffer.reset(document=Document(typed))
        assert "Tab completa caminhos depois de /indexar" in _text(ui._toolbar())
        ui._completer.paths = ("app/db.py",)
        assert "depois de /indexar" not in _text(ui._toolbar())


# Item 13 covers unknown CLI commands.


def test_unknown_command_in_the_cli_uses_shell_syntax(capsys, no_send):
    assert cli.main(["/analizar"]) == 1
    err = capsys.readouterr().err
    assert "Comando desconhecido. Você quis dizer anaconda analisar? Use anaconda ajuda." in err
    assert "/ajuda" not in err


@pytest.mark.parametrize(("typo", "expected"), [
    ("/moels", "models"), ("/effot", "effort"), ("/hlep", "help"),
    ("/compct", "compact"), ("/skil", "skill"), ("/code-revew", "code-review"),
])
def test_misspelled_english_commands_stay_local_and_use_the_right_syntax(typo, expected, capsys, no_send, msys):
    with pytest.raises(ValueError, match=rf"Did you mean /{expected}\?"):
        terminal.Session().execute(typo)
    for word, status in ((typo, 1), (typo[1:], 2), (msys() + typo, 2)):
        assert cli.main([word]) == status
        error = capsys.readouterr().err
        assert f"Did you mean anaconda {expected}?" in error
        assert "/ajuda" not in error and "Você" not in error


def test_unknown_help_topic_in_the_cli_has_no_far_suggestion(capsys, no_send):
    assert cli.main(["ajuda", "teclaz"]) == 1
    err = capsys.readouterr().err
    assert "Comando desconhecido." in err and "quis dizer" not in err and "Use anaconda ajuda." in err


def test_unknown_command_in_the_console_keeps_console_syntax():
    from anaconda_harness.commands import unknown_command
    assert str(unknown_command("/analizar")) == "Comando desconhecido. Você quis dizer /analisar? Digite /ajuda."
    assert "Você quis" not in str(unknown_command("/teclas"))


# Item 12 covers redirected output on Windows and Git Bash/mintty.


class _Stream:
    def __init__(self, tty):
        self.tty, self.calls = tty, []

    def isatty(self):
        return self.tty

    def reconfigure(self, **kwargs):
        self.calls.append(kwargs)


def test_msys_without_tty_writes_utf8(monkeypatch):
    from anaconda_harness import launcher
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    out, err = _Stream(False), _Stream(True)
    launcher.utf8_for_msys(out, err)
    assert out.calls == [{"encoding": "utf-8"}] and err.calls == []


def test_msys_respects_pythonioencoding(monkeypatch):
    from anaconda_harness import launcher
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    out = _Stream(False)
    launcher.utf8_for_msys(out)
    assert out.calls == []


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_outside_msys_nothing_changes(monkeypatch, platform):
    from anaconda_harness import launcher
    monkeypatch.setattr(launcher.sys, "platform", platform)
    monkeypatch.delenv("MSYSTEM", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    out = _Stream(False)
    launcher.utf8_for_msys(out)
    assert out.calls == []


@pytest.mark.parametrize(("out_tty", "err_tty", "out_utf8", "err_utf8"), [
    (False, False, True, True),
    (True, False, False, True),
    (False, True, True, False),
    (True, True, False, False),
])
def test_windows_redirected_streams_use_utf8(monkeypatch, out_tty, err_tty, out_utf8, err_utf8):
    from anaconda_harness import launcher
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.delenv("MSYSTEM", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    out, err = _Stream(out_tty), _Stream(err_tty)
    launcher.utf8_for_msys(out, err)
    assert out.calls == ([{"encoding": "utf-8"}] if out_utf8 else [])
    assert err.calls == ([{"encoding": "utf-8"}] if err_utf8 else [])


def test_windows_respects_pythonioencoding(monkeypatch):
    from anaconda_harness import launcher
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.delenv("MSYSTEM", raising=False)
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    out, err = _Stream(False), _Stream(False)
    launcher.utf8_for_msys(out, err)
    assert out.calls == [] and err.calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pipe encoding")
@pytest.mark.parametrize("explicit_encoding", [None, "cp1252"])
def test_windows_console_pipe_encoding(tmp_path, explicit_encoding):
    env = os.environ.copy()
    env.pop("MSYSTEM", None)
    env.pop("PYTHONIOENCODING", None)
    env["PYTHONUTF8"] = "0"
    if explicit_encoding:
        env["PYTHONIOENCODING"] = explicit_encoding
    result = subprocess.run(
        [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--ledger-dir", str(tmp_path / "profile")],
        input=b"/sair\n", capture_output=True, cwd=tmp_path, env=env, timeout=20, check=True,
    )
    output = result.stdout.decode(explicit_encoding or "utf-8")
    assert "ANACONDA \u00b7 Software engineering" in output


# Item 16 puts the analysis ID on its own line.


def test_analysis_id_has_its_own_line(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    lines = out.splitlines()
    assert any(line.startswith("Analysis ID: audit_") for line in lines)
    assert any(line.endswith("1 Python file.") for line in lines)


# ---------------------------------------------------------------- item 18: .anaconda/.gitignore


def test_first_local_write_ignores_the_profile_folder(tmp_path):
    from anaconda_harness.locking import audit_lock
    profile = tmp_path / ".anaconda"
    with audit_lock(profile):
        pass
    assert (profile / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_existing_gitignore_and_custom_folders_are_left_alone(tmp_path):
    from anaconda_harness.locking import audit_lock
    profile = tmp_path / ".anaconda"
    profile.mkdir()
    (profile / ".gitignore").write_text("meu\n", encoding="utf-8")
    with audit_lock(profile):
        pass
    assert (profile / ".gitignore").read_text(encoding="utf-8") == "meu\n"
    with audit_lock(tmp_path / "perfil"):
        pass
    assert not (tmp_path / "perfil" / ".gitignore").exists()


# E1 and E2 cover static presentation.


class _Recording(_Output):
    def __init__(self):
        self.text = []

    def write(self, data):
        self.text.append(data)

    write_raw = write


@pytest.mark.parametrize("reduced", [True, False])
def test_reduced_motion_opening_is_a_static_line(reduced, monkeypatch):
    if reduced:
        monkeypatch.setenv("ANACONDA_REDUCED_MOTION", "1")
    else:
        monkeypatch.delenv("ANACONDA_REDUCED_MOTION", raising=False)
        monkeypatch.delenv("ANACONDA_NO_ANIMATION", raising=False)
    monkeypatch.setattr(console_ui.motion, "intro_allowed", lambda m: False)
    with create_pipe_input() as pipe:
        output = _Recording()
        console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output).welcome("repo", ".", "m")
    assert ("◢•▼•◣ reduced motion" in "".join(output.text)) is reduced


def test_history_shows_the_report_command_in_rich_mode(project, monkeypatch, capsys, rich_tty):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar", "/historico"], profile, monkeypatch, capsys)
    assert "Use /report AUDIT_ID to open a saved analysis." in out


def test_history_plain_mode_keeps_the_listing_free_of_hints(project, monkeypatch, capsys):
    repo, profile = project
    out = _console([f'/repo "{repo}"', "/analisar", "/historico"], profile, monkeypatch, capsys)
    assert "Use /report AUDIT_ID to open a saved analysis." not in out


def test_only_known_subfolders_lead_to_the_parent_root(msys, monkeypatch):
    msys()
    monkeypatch.setenv("EXEPATH", "E:\\Apps\\PortableGit")
    monkeypatch.delenv("MSYSTEM_PREFIX")
    assert cli._msys_name("E:/Apps/PortableGit/ajuda") == "ajuda"
    assert cli._msys_name("E:/Apps/ajuda") is None


def test_conversation_receipt_in_the_default_folder_also_ignores_it(tmp_path):
    from anaconda_harness.ledger import conversation_receipt
    profile = tmp_path / ".anaconda"
    with conversation_receipt(profile, provider="codex", model="m", commit=None, selection_id=None):
        pass
    assert (profile / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_welcome_warns_when_the_repository_has_no_commits(empty_repo, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(empty_repo)
    out = _console([], tmp_path / "perfil", monkeypatch, capsys)
    assert "This repository has no commits. Create an initial commit" in out
