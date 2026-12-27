"""Only interface messages change language during a private question, recovery or local preview."""
import json
from contextlib import nullcontext
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import cli, console_ui, i18n, private_prompt, prompt_privacy, providers, terminal, terminal_dispatch
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture(params=["pt-BR", "en"])
def language(request, monkeypatch):
    monkeypatch.setenv(i18n.ENVIRONMENT, request.param)
    return i18n.language()


@pytest.fixture(params=["plain", "rich"])
def presentation(request):
    if request.param == "rich":
        request.getfixturevalue("rich_tty")(width=116)


@pytest.mark.parametrize("shell", [False, True])
def test_private_help_and_prompt_agree_on_the_delimiters(
        language, presentation, shell, tmp_path, monkeypatch, capsys):
    word = "privado" if language == "pt" else "private"
    tags = f"[{word}]...[/{word}]"
    answer = "Answer" if language == "pt" else "Plano offline"
    session = terminal.Session(data_dir=tmp_path)
    if shell:
        assert cli.main([word, "--help"]) == 0
    else:
        session.execute("/help " + word)
    help_text, err = capsys.readouterr()
    assert "/" + word in help_text and tags in help_text and not err

    marker = uuid4().hex
    question = "Check {0} " + tags.replace("...", marker) + " and <redacted>."
    hidden = Mock(return_value=question)
    send = Mock(return_value=(answer, None))
    confirm = Mock(return_value=True)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(private_prompt, "_hidden_line", nullcontext)
    monkeypatch.setattr(private_prompt.getpass, "getpass", hidden)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(providers.codex, "complete", send)
    if shell:
        assert cli.main([word, "--ledger-dir", str(tmp_path)]) == 0
    else:
        session.execute("/" + word)
    out, err = capsys.readouterr()
    assert not err and marker not in out
    assert tags in out and answer in out.splitlines()
    hidden.assert_called_once_with("Pergunta oculta (uma linha): " if language == "pt" else "Hidden question (one line): ")
    confirm.assert_called_once_with()
    send.assert_called_once()
    wire = send.call_args.args[0]
    assert marker not in wire
    assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": "Check {0} <redacted> and <redacted>."}


@pytest.mark.parametrize("question", ["Answer", "3 files", "1,234", "Dúvida. Arquivo ocultado pela verificação de privacidade. {0}", "Arquivo ocultado pela verificação de privacidade."])
def test_recovery_quotes_the_public_question_verbatim(language, presentation, question, tmp_path, monkeypatch, capsys):
    session = terminal.Session(data_dir=tmp_path)
    ask = Mock(side_effect=[ValueError("offline"), None])
    monkeypatch.setattr(session, "ask", ask)
    with pytest.raises(ValueError, match="^offline$"):
        session.execute(question)
    terminal_dispatch._codex_login_ready(session)
    session.execute("try again")
    out, err = capsys.readouterr()
    hint = "Digite tente de novo para repetir: " if language == "pt" else "Type try again to repeat: "
    repeated = "Repetindo: " if language == "pt" else "Repeating: "
    assert not err and hint + question in out.splitlines() and repeated + question in out.splitlines()
    assert [call.args[0] for call in ask.call_args_list] == [question, question]
    assert not session.failed_line


def test_recovery_never_quotes_a_sensitive_question(language, presentation, tmp_path, monkeypatch, capsys):
    session = terminal.Session(data_dir=tmp_path)
    marker = uuid4().hex
    session.failed_line = "Answer; password=" + marker
    ask = Mock()
    monkeypatch.setattr(session, "ask", ask)
    terminal_dispatch._codex_login_ready(session)
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        session.execute("tente de novo")
    terminal.emit(*terminal._error_blocks(error.value))
    out, err = capsys.readouterr()
    assert marker not in out + err and not session.failed_line
    assert ("Edite a pergunta ou use /limpar." if language == "pt" else "Edit the question or use /clear.") in out
    ask.assert_not_called()


@pytest.mark.parametrize("shell", [False, True])
def test_privacy_translates_the_reason_but_never_the_filename(language, presentation, shell, tmp_path, capsys):
    repo = tmp_path / "repo"
    profile = tmp_path / "ledger"
    path = "Answer; {0}.py" if language == "pt" else "Plano offline; {0}.py"
    marker = uuid4().hex
    fixture_repository(repo, {path: f'password = "{marker}"\n', "sample.py": "amount = 2\n"}, "preview")
    if shell:
        assert cli.main(["privacy", "--repo", str(repo), "--scope", ".", "--ledger-dir", str(profile)]) == 0
    else:
        terminal.Session(repo=repo, data_dir=profile).execute("/privacy")
    out, err = capsys.readouterr()
    assert marker not in out + err and not err
    reason = "atribuição com possível segredo" if language == "pt" else "assignment with a possible secret"
    assert out.count(path) == 2 and f"{path}:1 — {reason}" in out
    assert ("--scope" if shell else "/escopo" if language == "pt" else "/scope") in out


def test_all_privacy_rules_have_english_explanations_and_literal_locations(monkeypatch, capsys):
    monkeypatch.setenv(i18n.ENVIRONMENT, "en")
    labels = {"sensitive_path": "path with a possible secret", "private_key_header": "private key header",
              "recognized_token": "recognized access token", "sensitive_assignment": "assignment with a possible secret",
              "credential_url": "address with a user and a password", "invalid_configuration": "unreadable configuration (not checked)"}
    paths = ["Plano offline", "Privacidade local", "3 arquivos", "Arquivos selecionados", "Escopo", "Sinais encontrados"]
    flags = [{"path": path, "rule": rule, "line": None} for path, rule in zip(paths, labels, strict=True)]
    terminal._show_privacy({"commit": "e" * 40, "scope": ".", "selected": paths, "flags": flags, "allowed_to_send": False})
    out, err = capsys.readouterr()
    assert not err and "Local privacy" in out
    for path, explanation in zip(paths, labels.values(), strict=True):
        assert f"  - {path}\n" in out and f"  - {path} — {explanation}\n" in out


@pytest.mark.parametrize("option", ["--format", "--budget-tokens"])
def test_argument_feedback_distinguishes_private_and_public_values(
        option, language, presentation, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fields = "id; Plano offline; 3 arquivos; {0}" if language == "en" else "id; Answer; 3 files; {0}"
    with pytest.raises(SystemExit) as failure:
        cli.main([option, fields])
    out, err = capsys.readouterr()
    assert failure.value.code == 2 and not out and repr(fields) in err and "anaconda --help" in err
    marker = uuid4().hex
    with pytest.raises(SystemExit) as failure:
        cli.main([option, "password=" + marker])
    out, err = capsys.readouterr()
    assert failure.value.code == 2 and not out and marker not in err
    assert ("anaconda privado sem argumentos" if language == "pt" else "anaconda private without arguments") in err
    assert ("comando do console" if language == "pt" else "console command") in err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("output", ["text", "json"])
def test_cli_keeps_public_replies_and_withholds_sensitive_replies(
        language, presentation, output, tmp_path, monkeypatch, capsys):
    marker = uuid4().hex
    public = "Answer; Plano offline; 1,234; {0}; <redacted>"
    send = Mock(side_effect=[(public, None), ("password=" + marker, None)])
    monkeypatch.setattr(providers.codex, "complete", send)
    args = ["--prompt", "What changed?", "--format", output, "--authorized", "--ledger-dir", str(tmp_path)]
    assert cli.main(args) == 0
    out, err = capsys.readouterr()
    assert marker not in err
    assert (json.loads(out)["answer"] if output == "json" else out.rstrip()) == public
    assert cli.main(args) == 0
    out, err = capsys.readouterr()
    assert send.call_count == 2 and marker not in out + err
    if output == "json":
        result = json.loads(out)
        assert result["answer_withheld"] is True and result["answer"]
    else:
        assert ("Esta resposta ficou fora do histórico da conversa." if language == "pt"
                else "This answer was left out of chat history.") in out


@pytest.mark.parametrize("option", ["--plan", "--format"])
@pytest.mark.parametrize("field", ["id (choose from Answer)", "id; Answer; Plano offline; {0}", """id "a"; Answer; Plano offline; 'b'"""])
def test_parser_keeps_its_own_vocabulary_inside_a_quoted_value(option, field, language, presentation, capsys):
    with pytest.raises(SystemExit) as failure:
        cli.main([option + "=" + field])
    out, err = capsys.readouterr()
    assert failure.value.code == 2 and not out and repr(field) in err
    if language == "pt":
        assert "argumento " + option in err


def test_path_labels_survive_policy_and_plan_views(language, presentation, tmp_path, capsys):
    name = "Answer" if language == "pt" else "Plano offline"
    path = f"id; {name}; {{0}}.py"
    marker = uuid4().hex
    repo = tmp_path / "repo"
    fixture_repository(repo, {path: f'password = "{marker}"\n'}, "privacy")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "ledger")
    session.execute("/plan")
    plan, err = capsys.readouterr()
    assert marker not in plan + err and plan.count(path) == 2
    terminal._show_policy({"repository": name, "policy": {"configured": True, "allow_send": False,
                           "allow": [name], "deny": [path]}})
    policy, err = capsys.readouterr()
    assert not err and policy.count(name) == 3 and path in policy


def test_the_private_path_placeholder_is_the_only_location(language, presentation, tmp_path, capsys):
    marker = uuid4().hex
    repo = tmp_path / "repo"
    fixture_repository(repo, {f"synthetic-{marker}@example.invalid.py": "amount = 1\n"}, "private path")
    terminal.Session(repo=repo, data_dir=tmp_path / "ledger").execute("/privacy")
    out, err = capsys.readouterr()
    expected = "caminho com possível segredo" if language == "pt" else "path with a possible secret"
    assert marker not in out + err and out.count("[caminho oculto]") == 2
    assert f"[caminho oculto] — {expected}" in out
