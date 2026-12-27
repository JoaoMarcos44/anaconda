"""Exercise both public command syntaxes and their local-only boundaries."""
import io
import json
from pathlib import Path
import sys

import pytest

from anaconda_harness import cli, codex, terminal
from anaconda_harness.commands import parse_command
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.locking import audit_lock


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    fixture_repository(path, {"src/um arquivo.py": "saldo = 17\n", "fora.py": "externo = True\n"}, "fixture")
    return path


def test_local_commands_share_routing_and_never_submit(monkeypatch, capsys):
    monkeypatch.setattr(codex, "complete", lambda *a, **kw: pytest.fail("local command sent to model"))
    for args in (["/daybreak", "status"], ["daybreak status"], ["daybreak", "status"]):
        assert cli.main(args) == 0
        assert capsys.readouterr().out.strip() == "Programa solicitado: padrão"
    assert cli.main(["help", "ler"]) == 0
    help_text = capsys.readouterr().out
    assert "/read PATH[:LINE]" in help_text
    assert "Also accepted as /ler" in help_text.splitlines()
    for args in (["/ajuad"], ["/ler"], ["codex", "login", "--", "anything"], ["/ajuda", "--format=json"]):
        assert cli.main(args) != 0
        out = capsys.readouterr()
        assert out.err and not out.out
    with pytest.raises(SystemExit) as invalid:
        cli.main(["--auth", "/ajuda"])
    assert invalid.value.code == 2


def test_explicit_questions_and_multiword_prose_reach_only_chat(monkeypatch, capsys):
    texts = []
    def answer(self, question, settings, *args, **kw):
        texts.append(question)
        return {"answer": "Recebido"}
    monkeypatch.setattr(cli.Conversation, "ask", answer)
    for args in (["--prompt", "/ajuda"], ["Como", "funciona", "o", "cache?"], ["/perguntar", "/sair"]):
        assert cli.main(args) == 0
        assert "Recebido" in capsys.readouterr().out
    assert texts == ["/ajuda", "Como funciona o cache?", "/sair"]


SENTENCES = (
    "testar a função soma com lista vazia", "testar soma?", "compactar o histórico ajuda no cache?",
    "janela de contexto do modelo", "forense digital é diferente de revisão?", "esforco para refatorar o parser",
    "esforço high vale a pena?", "histórico de vendas em src/app.py", "context-window size?",
)


@pytest.mark.parametrize("line", SENTENCES)
def test_sentences_that_start_with_a_command_word_reach_the_chat(line, monkeypatch):
    questions = []
    monkeypatch.setattr(terminal.Session, "ask", lambda self, text, **kw: questions.append(text))
    terminal.Session().execute(line)
    assert questions == [line]
    assert parse_command("/" + line) is not None  # The slash still makes the command explicit.


@pytest.mark.parametrize("line, expected", [
    ("testar abcdef12", ("/testar", "abcdef12")), ("testar", ("/testar", "")),
    ("compactar", ("/compact", "")), ("compactar keep 2", ("/compact", "keep 2")),
    ("forense --linguagem=Rust src", ("/analisar", "--linguagem=Rust src")),
    ('forense "meu projeto"', ("/analisar", '"meu projeto"')), ("esforco high", ("/esforco", "high")),
    ("janela", ("/context-window", "")),
])
def test_bare_commands_with_their_own_arguments_stay_local(line, expected):
    assert parse_command(line) == expected


@pytest.mark.parametrize("line, focus", [
    ("skills 1", "context-builder"), ("SKILLS 4", "code-review"),
    ("skills 0004", "code-review"), ("skills 13", "responsible-disclosure"),
    ("/skills 1", "context-builder"),
])
def test_plural_skill_number_selects_locally(line, focus, monkeypatch, tmp_path):
    session = terminal.Session(data_dir=tmp_path / "profile")
    monkeypatch.setattr(session, "ask", lambda *a, **kw: pytest.fail("skill selection sent to chat"))
    assert parse_command(line) == ("/skill", line.split(maxsplit=1)[1])
    session.execute(line)
    assert session.skill == focus and not session.data_dir.exists()


@pytest.mark.parametrize("number", ["0", "14", "999999999999999999", "\u0661", "+1", "-1", "1.5"])
def test_invalid_plural_skill_number_is_rejected_locally(number, monkeypatch, tmp_path):
    session = terminal.Session(data_dir=tmp_path / "profile", skill="code-review")
    session.chat.history.append(("keep", "this"))
    monkeypatch.setattr(session, "ask", lambda *a, **kw: pytest.fail("invalid skill sent to chat"))
    assert parse_command("skills " + number) == ("/skill", number)
    with pytest.raises(ValueError):
        session.execute("skills " + number)
    assert session.skill == "code-review" and session.chat.history == [("keep", "this")]
    assert not session.data_dir.exists()


@pytest.mark.parametrize("name", ["code-review", "off", "code-revew"])
def test_plural_skill_names_keep_existing_local_routing(name):
    assert parse_command("skills " + name) == ("/skill", name)


@pytest.mark.parametrize("question", [
    "skills available for testing?", "skills existentes", "skills unknown",
    "skills 1 could be useful?", "skills 1.5 is a rating?",
])
def test_plural_skill_questions_stay_conversational(question, monkeypatch):
    asked = []
    session = terminal.Session()
    monkeypatch.setattr(session, "ask", lambda text, **kw: asked.append(text))
    assert parse_command(question) is None
    session.execute(question)
    assert asked == [question]


@pytest.mark.parametrize("line, expected", [
    ("/orçamento", ("/orcamento", "")), ("/orçamento prever total()", ("/orcamento", "prever total()")),
    ("/HISTÓRICO", ("/historico", "")), ("/esforço high", ("/esforco", "high")), ("/política", ("/politica", "")),
    ("histórico", ("/historico", "")), ("/crítico", ("/critico", "")), ("/evide\u0302ncias", ("/evidencias", "")),
])
def test_portuguese_commands_accept_their_accented_spelling(line, expected):
    assert parse_command(line) == expected


@pytest.mark.parametrize("program", ["anaconda", "ANACONDA.EXE", "anaconda-audit", "anaconda-audit.exe"])
@pytest.mark.parametrize("action", ["status", "ciclo", "cycle", "seal", "selar", "verify", "verificar"])
def test_pasted_rsi_examples_use_the_same_shell_guidance_for_every_entry_point(tmp_path, monkeypatch, program, action):
    session = terminal.Session(data_dir=tmp_path / "profile", scope="keep")

    def unexpected(*args, **kwargs):
        pytest.fail("A pasted shell command was executed or sent to chat")

    monkeypatch.setattr(session, "ask", unexpected)
    monkeypatch.setattr(session, "execute_command", unexpected)
    if action == "status":
        options = " --run latest --limit 5"
    elif action in ("cycle", "ciclo"):
        options = " --preview --repo . --scope src --target src/total.py"
    else:
        options = " --dev-set ../sample-dataset --repo ."
    with pytest.raises(ValueError, match=rf"anaconda rsi {action} no terminal") as error:
        session.execute(f"{program} rsi {action}{options}")
    assert "src/total.py" not in str(error.value) and "sample-dataset" not in str(error.value)
    assert session.scope == "keep" and not session.data_dir.exists()
    assert not session.transcript and not session.chat.history


@pytest.mark.parametrize("subcommand", ["status", "ciclo", "seal", "selar", "verify", "verificar"])
def test_shell_only_rsi_commands_never_fall_through_to_conversation(subcommand, tmp_path, monkeypatch, capsys):
    def no_send(*args, **kwargs):
        pytest.fail("RSI command sent to model")

    monkeypatch.setattr(cli.Conversation, "ask", no_send)
    profile = tmp_path / "profile"
    assert cli.main(["--ledger-dir", str(profile), "rsi", subcommand]) == 1
    assert f"anaconda rsi {subcommand}" in capsys.readouterr().err
    for command in (f"rsi {subcommand}", f"/rsi {subcommand}", f"anaconda rsi {subcommand}"):
        with pytest.raises(ValueError, match=f"anaconda rsi {subcommand}"):
            terminal.Session(data_dir=profile).execute(command)
    assert not profile.exists()


def test_nested_repo_limits_command_reads_and_paths_with_spaces(repo, tmp_path, capsys):
    options = ["--repo", str(repo / "src"), "--ledger-dir", str(tmp_path / "profile")]
    assert cli.main(["/ler", "src/um arquivo.py", *options]) == 0
    assert "saldo = 17" in capsys.readouterr().out
    assert cli.main([*options, "/ler", "fora.py"]) != 0
    captured = capsys.readouterr()
    assert captured.err and "externo = True" not in captured.out + captured.err
    assert cli.main([*options, "/indexar", "--scope", "."]) == 0  # "." is the folder of --repo, and never the one above it
    assert "src/um arquivo.py" in (out := capsys.readouterr().out) and "fora.py" not in out


def test_search_reuses_local_scope_in_the_cli_and_console(repo, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **kw: pytest.fail("search sent a prompt"))
    options = ["--repo", str(repo / "src"), "--ledger-dir", str(tmp_path / "profile")]
    assert cli.main([*options, "--scope", "src", "--authorized", "--search", "saldo"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "offline_hybrid_search"
    assert [row["path"] for row in result["results"]] == ["src/um arquivo.py"]
    for command in ("buscar", "/buscar"):
        assert cli.main([command, "saldo", *options]) == 0
        output = capsys.readouterr().out
        assert "src/um arquivo.py" in output and "fora.py" not in output
    assert cli.main([*options, "--scope", "src", "--search", "saldo"]) != 0
    assert "--authorized" in capsys.readouterr().err
    assert cli.main([*options, "--scope", ".", "--authorized", "--search", "externo"]) == 0
    assert "fora.py" not in capsys.readouterr().out
    assert not (tmp_path / "profile").exists()


def test_update_runs_only_on_an_explicit_package_command(tmp_path, monkeypatch, capsys):
    from anaconda_harness import updater

    calls = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **kw: pytest.fail("update sent a prompt"))
    monkeypatch.setattr(updater, "update_package", lambda: calls.append(True) or 0)
    assert cli.main(["ajuda", "update"]) == 0
    assert "/update" in capsys.readouterr().out and not calls
    assert cli.main(["update", "outro-pacote"]) != 0
    assert capsys.readouterr().err and not calls
    assert cli.main(["update"]) == 0 and len(calls) == 1
    def failed_update():
        raise ValueError("O instalador não conseguiu atualizar.")
    monkeypatch.setattr(updater, "update_package", failed_update)
    assert cli.main(["/update"]) != 0
    assert not (tmp_path / ".anaconda").exists()


def test_console_stays_open_after_initial_command_and_restores_sources_off(repo, tmp_path, monkeypatch, capsys):
    options = ["--console", "--repo", str(repo), "--ledger-dir", str(tmp_path / "profile")]
    monkeypatch.setattr(sys, "stdin", io.StringIO("/checkpoint\n/sair\n"))
    assert cli.main([*options, "/contexto", "off"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("/contexto\n/sair\n"))
    assert cli.main([*options, "/retomar"]) == 0
    assert "Git sources in chat: off" in capsys.readouterr().out


def test_report_stays_in_selected_repository(repo, tmp_path, capsys):
    profile = ["--ledger-dir", str(tmp_path / "profile")]
    assert cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--analyze", *profile]) == 0
    audit_id = json.loads(capsys.readouterr().out)["audit_id"]
    other = tmp_path / "outro"
    fixture_repository(other, {"b.py": "b = 2\n"}, "outro")
    assert cli.main(["/relatorio", audit_id, "--repo", str(other), *profile]) != 0
    denied = capsys.readouterr()
    assert not denied.out and "não corresponde" in denied.err
    assert cli.main(["/relatorio", audit_id, "--repo", str(repo), *profile]) == 0
    assert audit_id in capsys.readouterr().out


@pytest.mark.parametrize("link_appeared_during_creation", [False, True])
def test_symbolic_lock_cannot_create_a_file_outside_the_profile(tmp_path, monkeypatch, link_appeared_during_creation):
    profile = tmp_path / "perfil"
    profile.mkdir()
    absent = tmp_path / "ausente"
    try:
        lock = profile / ".anaconda.lock"
        lock.symlink_to(absent)
    except OSError:
        pytest.skip("symlinks unavailable")
    if link_appeared_during_creation:
        lstat = Path.lstat
        def first_lookup_missing(path):
            if path == lock:
                monkeypatch.setattr(Path, "lstat", lstat)
                raise FileNotFoundError(path)
            return lstat(path)
        monkeypatch.setattr(Path, "lstat", first_lookup_missing)
    with pytest.raises(ValueError), audit_lock(profile):
        pytest.fail("unexpected lock")
    assert not absent.exists()
    assert list(profile.iterdir()) == [lock]


def test_console_recovers_from_unknown_command_without_provider(repo, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli.Conversation, "ask", lambda *args, **kwargs: pytest.fail("local command sent to model"))
    monkeypatch.setattr(sys, "stdin", io.StringIO("/ajuad\n/ler src/um arquivo.py\n/sair\n"))
    assert cli.main(["--console", "--repo", str(repo), "--ledger-dir", str(tmp_path / "profile")]) == 0
    captured = capsys.readouterr()
    assert "Comando desconhecido" in captured.out + captured.err
    assert "saldo = 17" in captured.out


def test_analyze_relative_path_enforces_selected_scope(repo, tmp_path, capsys):
    opts = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(tmp_path / "ledger")]
    assert cli.main(["analisar", "src/um arquivo.py", *opts]) == 0
    assert "audit_" in capsys.readouterr().out
    assert cli.main(["analisar", "fora.py", *opts]) == 1
    assert "escopo" in capsys.readouterr().err


def test_one_shot_question_consent_and_json_do_not_grant_the_next_turn(repo, tmp_path, monkeypatch, capsys):
    from unittest.mock import Mock
    from anaconda_harness import claude_code
    from anaconda_harness.provenance import Reply
    model = "fixture"
    submit = Mock(side_effect=lambda *a, **kw: Reply("Resposta sintética", None, {"reported_model": model}))
    monkeypatch.setattr(claude_code, "complete", submit)
    opts = ["--repo", str(repo), "--scope", "src", "--provider", "claude-code", "--model", model,
            "--ledger-dir", str(tmp_path / "ledger"), "--authorized"]
    assert cli.main(["perguntar", "O que o arquivo faz?", *opts, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["selected"] == ["src/um arquivo.py"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("Segunda pergunta?\nnão\n/sair\n"))
    assert cli.main(["--console", *opts, "Pergunta inicial?"]) == 0
    assert submit.call_count == 2 and "Cancelled. Nothing was sent." in capsys.readouterr().out
    assert cli.main(["auditar", "--authorized", "--repo", str(repo)]) == 1
    assert "--scope" in capsys.readouterr().err


def test_tui_codex_audit_preflight_never_confirms_or_spawns(monkeypatch, repo, tmp_path, capsys):
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("confirmation should not be offered"))
    monkeypatch.setattr(codex, "verified_binary", lambda: pytest.fail("provider process started"))
    assert cli.main(["auditar", "--repo", str(repo), "--scope", "src", "--ledger-dir", str(tmp_path / "profile")]) == 1
    assert "Nada foi enviado" in capsys.readouterr().err


def test_console_operations_keep_the_result_and_the_error_as_they_are(monkeypatch, tmp_path):
    from anaconda_harness import repository_actions, terminal
    from anaconda_harness.review import ProviderError
    result, error = {"files": [{"path": "a.py"}]}, ProviderError("timeout", "Codex excedeu o limite de execução.")
    error.timeout_seconds = 180
    requests = []

    def operation(request, **caches):
        requests.append((request.action, request.repo, request.scope, request.profile, request.authorized))
        if request.action == "audit":
            raise error
        return result

    monkeypatch.setattr(repository_actions, "run", operation)
    session = terminal.Session(repo=tmp_path, scope="src", data_dir=tmp_path / "profile")
    assert session.repository_action("index") is result
    with pytest.raises(ProviderError) as caught:
        session.repository_action("audit")
    assert caught.value is error
    assert requests == [(action, tmp_path, "src", tmp_path / "profile", True) for action in ("index", "audit")]


@pytest.mark.parametrize("source_flags", [["--scope", "src"], ["--repo", "."]])
def test_initial_console_question_cannot_preauthorize_implicit_sources(repo, tmp_path, monkeypatch, capsys, source_flags):
    monkeypatch.chdir(repo)
    monkeypatch.setattr(codex, "complete", lambda *a, **kw: pytest.fail("source consent bypassed"))
    assert cli.main(["--console", "perguntar", "Pergunta inicial?", "--authorized", *source_flags,
                     "--ledger-dir", str(tmp_path / "ledger")]) == 1
    assert "--repo e --scope" in capsys.readouterr().err and not (tmp_path / "ledger").exists()


@pytest.mark.parametrize("line", ["anaconda update", " ANACONDA   UPDATE ", "anaconda\tupdate", "update", "/update"])
def test_explicit_update_in_the_console_never_starts_a_conversation(monkeypatch, tmp_path, line):
    from anaconda_harness import updater

    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(updater, "update_package", lambda: calls.append("update") or 0)
    state = terminal.Session(model="keep-this-model", blue=True)
    monkeypatch.setattr(state, "ask", lambda *a, **kw: pytest.fail("package command sent to a provider"))
    assert state.execute(line) is False
    assert calls == ["update"] and state.commands_run == 1
    assert state.model == "keep-this-model" and state.blue
    assert not state.data_dir.exists()


@pytest.mark.parametrize(("line", "question"), [
    ("Como usar anaconda update?", "Como usar anaconda update?"),
    ("anaconda update?", "anaconda update?"),
    ("anaconda update funciona no Windows?", "anaconda update funciona no Windows?"),
    ("/perguntar anaconda update", "anaconda update"),
    ("/ask anaconda update", "anaconda update"),
])
def test_discussing_updates_does_not_modify_the_installation(monkeypatch, tmp_path, line, question):
    from anaconda_harness import updater

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(updater, "update_package", lambda: pytest.fail("question triggered update"))
    messages = []
    state = terminal.Session()
    monkeypatch.setattr(state, "ask", lambda value, **kw: messages.append(value))
    assert state.execute(line) is None
    assert messages == [question]


def test_console_can_retry_a_failed_explicit_package_update(monkeypatch, tmp_path):
    from anaconda_harness import updater

    monkeypatch.chdir(tmp_path)
    state = terminal.Session()
    monkeypatch.setattr(state, "ask", lambda *a, **kw: pytest.fail("update sent a prompt"))

    def unavailable():
        raise updater.UpdateError("offline")

    monkeypatch.setattr(updater, "update_package", unavailable)
    with pytest.raises(updater.UpdateError, match="offline"):
        state.execute("anaconda update")
    monkeypatch.setattr(updater, "update_package", lambda: 0)
    assert state.execute("anaconda update") is False


@pytest.mark.parametrize("typed, portuguese, english", [
    ("/atualizar", "/update", "/update"), ("/grep", "/buscar", "/search"), ("/cat", "/ler", "/read"), ("/revisar", "/auditar", "/audit"),
    ("/ls", "/indexar", "/index"), ("/corrigir", "/implementar", "/implement"), ("/versão", "/diagnostico", "/doctor"),
])
def test_a_habitual_word_names_the_command_that_does_it(monkeypatch, typed, portuguese, english):
    for language, expected in (("pt", portuguese), ("en", english)):
        monkeypatch.setenv("ANACONDA_LANG", language)
        with pytest.raises(ValueError) as error:
            parse_command(typed)
        assert f" {expected}?" in str(error.value)


def test_habitual_words_never_hide_a_command():
    from anaconda_harness.commands import COMMANDS, _MEANT, command_name
    assert set(_MEANT.values()) <= COMMANDS.keys()
    for word in _MEANT:
        with pytest.raises(ValueError, match="meant|mean|dizer"):
            parse_command("/" + word)
        assert command_name(word) not in COMMANDS
