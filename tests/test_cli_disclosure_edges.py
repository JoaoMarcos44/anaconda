"""Guard option values before diagnostics, namespace overwrites, callbacks or ledger writes."""
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import cli, prompt_privacy, providers, terminal
from anaconda_harness.experiment_data import fixture_repository


DENIED = {
    "en": "ANACONDA: Possible sensitive data in a message. Edit the question.",
    "pt": "ANACONDA: Possíveis dados sensíveis em uma mensagem. Edite a pergunta.",
}
PARSE_DENIED = {
    "en": "anaconda: error: A message has a possible secret. Edit the question or use /clear.",
    "pt": "anaconda: erro: Uma mensagem contém um possível segredo. Edite a pergunta ou use /limpar.",
}


@pytest.fixture(params=("en", "pt"))
def language(request, monkeypatch):
    monkeypatch.setenv("ANACONDA_LANG", request.param)
    return request.param


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    send = Mock(return_value=("Resposta simulada.", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    return send


@pytest.fixture(scope="module")
def repository(tmp_path_factory):
    repo = tmp_path_factory.mktemp("fixture") / "source"
    fixture_repository(repo, {"demo.py": "def soma(a, b): return a+b\n"}, "Amostra")
    return repo


def _refused(args, marker, language, client, capsys, tmp_path):
    assert cli.main(args) == 1
    out, err = capsys.readouterr()
    assert not out and marker not in err and err.strip() == DENIED[language]
    client.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("args", [
    ["--report", "token={}"], ["--claims=JSESSIONID={}"], ["--verify-evidence", "Senha atual: {}"],
    ["--status=token={}"], ["--transition", "CPF\t{}", "--to", "UNDER_REVIEW", "--note", "Conferido"],
    ["--minimize", "token={}"], ["--benchmark=token={}"], ["--ochiai", "{}@example.invalid"],
    ["--ledger-dir", "token={}", "--prompt", "Como testar?", "--authorized"],
    ["--ledger-dir=JSESSIONID={}", "--console", "--authorized", "ask", "Como testar?"],
    ["--prompt", "token={}", "--prompt", "Como testar?", "--authorized"],
    ["--model=JSESSIONID={}", "--model", "regular", "--authorized", "ask", "Como testar?"],
    ["--ledger-dir=token={}", "--ledger-dir", "normal", "--authorized", "ask", "Como testar?"],
    ["--status", "/privado {}"], ["--report", "private {}"],
])
def test_sensitive_options_do_not_reach_operations_or_diagnostics(args, client, language, tmp_path, capsys):
    marker = "Z7" + uuid4().hex
    _refused([word.format(marker) for word in args], marker, language, client, capsys, tmp_path)


@pytest.mark.parametrize("args", [
    ["--compare", "token={}"], ["--plan", "--lens", "JSESSIONID={}"], ["--plan", "--lente=token={}"],
    ["--set-policy", "--allow-path", "token={}", "--send-mode", "deny"],
    ["--set-policy", "--allow-path", ".", "--deny-path=token={}", "--send-mode", "allow"],
])
def test_reject_before_writing_policy_or_reporting_bad_lens(args, repository, client, language, tmp_path, capsys):
    marker = "Z7" + uuid4().hex
    argv = ["--repo", str(repository), "--authorized", *(word.format(marker) for word in args)]
    _refused(argv, marker, language, client, capsys, tmp_path)


@pytest.mark.parametrize("args", [
    ["--private={}"], ["--PRÍVADO", "{}"], ["--privado={}"],
    ["--provider", "private {}"], ["--provider=/privado {}"],
    ["--format", "json", "private {}", "--provider", "{}"],
    ["PRÍVADO {}", "--budget-tokens", "{}"], [r"C:\Program Files\Git\private {}", "--provider", "{}"],
    ["--provider", "private {}", "--help"], ["--format", "privado:{}", "-h"],
    ["--bad=/private {}"], ["--skill=PRIVADO {}"],
])
def test_quoted_private_aliases_cannot_escape_in_usage_errors(args, language, client, tmp_path, capsys, monkeypatch):
    marker = uuid4().hex
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", r"C:\Program Files\Git")
    with pytest.raises(SystemExit) as error:
        cli.main([word.format(marker) for word in args])
    assert error.value.code == 2
    out, err = capsys.readouterr()
    assert not out and marker not in err and err.splitlines()[0] == PARSE_DENIED[language]
    client.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("args", [
    ["rsi", "status", "--private={}"], ["rsi", "PRÍVADO {}"], ["rsi", "private {}"],
    ["rsi", "cycle", "--provider=/privado:{}"], ["rsi", "status", "--ledger-dir=JSESSIONID={}"],
])
def test_rsi_refuses_suspect_options_before_its_parser(args, language, client, tmp_path, capsys):
    marker = uuid4().hex
    _refused([word.format(marker) for word in args], marker, language, client, capsys, tmp_path)


def test_structured_consumer_and_profile_are_untouched(client, tmp_path, capsys):
    output = Mock()
    marker = uuid4().hex
    assert cli.main(["--ledger-dir=token=" + marker, "--prompt", "Como testar?", "--format", "json",
                     "--authorized"], on_json=output) == 1
    out, err = capsys.readouterr()
    assert not out and marker not in err and err.strip() == "ANACONDA: " + prompt_privacy.BLOCKED
    client.assert_not_called()
    output.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_reusing_a_parser_does_not_carry_a_refusal_into_the_next_call(language, client, tmp_path, capsys, monkeypatch):
    parser = cli._build_parser()
    monkeypatch.setattr(cli, "_build_parser", lambda: parser)
    marker = uuid4().hex
    with pytest.raises(SystemExit) as error:
        cli.main(["--budget-tokens=token=" + marker])
    assert error.value.code == 2
    assert capsys.readouterr().err.splitlines()[0] == PARSE_DENIED[language]
    _refused(["--report=JSESSIONID=" + marker], marker, language, client, capsys, tmp_path)
    with pytest.raises(SystemExit) as error:
        cli.main(["--provider", "unavailable"])
    assert error.value.code == 2
    err = capsys.readouterr().err
    assert "unavailable" in err and marker not in err and PARSE_DENIED[language] not in err
    ask = "Onde fica o manual?"
    assert cli.main(["--prompt=ignorar", "--authorized", "--prompt", ask]) == 0
    client.assert_called_once()
    wire = client.call_args.args[0]
    assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": ask}
    assert marker not in wire and "ignorar" not in wire


def test_help_before_an_invalid_option_prints_only_the_help(language, client, tmp_path, capsys):
    marker = uuid4().hex
    with pytest.raises(SystemExit) as error:
        cli.main(["--help", "--provider=token=" + marker])
    assert error.value.code == 0
    out, err = capsys.readouterr()
    assert "--provider" in out and "--ledger-dir" in out and marker not in out and not err
    client.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("question", [
    "Como usar uma chave privada?", "private static int tamanho() { return 4; }",
    "private/store.py contains cache code", "Como trocar minha senha atual?",
])
def test_legitimate_questions_still_reach_the_client_exactly(question, language, client):
    assert cli.main(["--prompt", question, "--authorized"]) == 0
    client.assert_called_once()
    assert json.loads(client.call_args.args[0].splitlines()[-1]) == {"role": "user", "content": question}


@pytest.mark.parametrize("argv", [
    [r"C:\Program Files\Git\private {}"], [r"C:\Program Files\Git\PRÍVADO:{}"],
    [r"C:\Program Files\Git\private={}"], ["--ledger-dir", r"C:\Program Files\Git\private {}", "ask", "Question?"],
    ["--prompt", r"C:\Program Files\Git\private {}"], ["ask", r"C:\Program Files\Git\privado {}"],
    ["--prompt=privado:{}"], ["--prompt", "private={}"], ["ask", "privado:{}"],
    ["--prompt", "/private {}"], ["perguntar", "/privado {}"],
])
def test_quoted_private_command_in_git_bash_never_reaches_client(
        argv, language, client, tmp_path, capsys, monkeypatch):
    marker = uuid4().hex
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", r"C:\Program Files\Git")
    _refused(["--authorized", *(word.format(marker) for word in argv)], marker, language, client, capsys, tmp_path)


@pytest.mark.parametrize("args", [
    ["private", "{}"], ["--format", "PRÍVADO:{}"], ["private\t{}"], ["--format=/private={}"],
    ["privado", "--{}"], ["--bad=private {}"], ["--unknown", "privado={}"],
])
def test_invalid_rsi_status_arguments_cannot_echo_a_private_command(args, language, client, tmp_path, capsys):
    marker = uuid4().hex
    _refused(["rsi", "status", *(word.format(marker) for word in args)], marker, language, client, capsys, tmp_path)


@pytest.mark.parametrize("path", ["private", "work/privado"])
@pytest.mark.parametrize("inline", [True, False])
def test_private_directory_names_are_not_private_commands(path, inline, language, client, tmp_path, capsys):
    argv = ["--ledger-dir=" + path] if inline else ["--ledger-dir", path]
    assert cli.main(["rsi", "status", *argv, "--format=json"]) == 0
    out, err = capsys.readouterr()
    assert not err
    assert json.loads(out) == {"status": "verified", "total": 0, "last_sha256": None, "recent": []}
    client.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("args", [
    ["model", "private:{}"], ["modelo", "PRÍVADO={}"], ["model", "%2Fprivate%20{}"],
    ["model", "JSESSIONID={}"], ["ask", "CPF\t{}"], ["ask", "Senha atual: {}"],
])
def test_sensitive_first_action_argument_is_not_operator_output(args, client, language, tmp_path, capsys):
    marker = uuid4().hex
    _refused(["--authorized", *(word.format(marker) for word in args)], marker, language, client, capsys, tmp_path)


@pytest.mark.parametrize("args", [
    ["--provider", "token={}"], ["--budget-tokens=JSESSIONID={}"], ["--skill", "PRIVADO {}"],
    ["--invalid=%2Fprivate%20{}"], ["--unknown", "%2Fprivado%20{}"], ["--bad", "/prívado {}"],
])
def test_argparse_exception_chain_does_not_retain_the_rejected_value(args, client, language, tmp_path, capsys):
    marker = uuid4().hex
    with pytest.raises(SystemExit) as error:
        cli.main([word.format(marker) for word in args])
    assert error.value.code == 2
    out, err = capsys.readouterr()
    assert not out and marker not in err and err.splitlines()[0] == PARSE_DENIED[language]
    assert error.value.__context__ is None and error.value.__cause__ is None
    client.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("question", ["private static int tamanho() { return 4; }", "private methods in Python?"])
def test_ask_accepts_ordinary_prose_or_code_starting_with_private(question, language, client):
    assert cli.main(["--authorized", "ask", question]) == 0
    client.assert_called_once()
    assert json.loads(client.call_args.args[0].splitlines()[-1]) == {"role": "user", "content": question}
