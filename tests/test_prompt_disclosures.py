"""Visible values must be refused even on an approved conversation or alongside a private span."""
from contextlib import closing, nullcontext
import json
import sqlite3
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import console_ui, private_prompt, prompt_privacy, providers, review, session_state, terminal
from anaconda_harness.console_history import CommandHistory
from anaconda_harness.conversation import Conversation
from anaconda_harness.experiment_data import fixture_repository


# Use short values too. A verification code can be much shorter than a provider token.
def _examples():
    token = "Q4" + "mPsJ72nU" + "DJ8W3y1v"
    code = "82" + "7493"
    owner = "Ana Pessoa Simulada XQT"
    address = "Rua das Nuvens Simuladas 923B"
    return [
        ("Senha atual: {}", token),
        ("A senha atual é {}", token),
        ("Senha antiga: {}", token),
        ("Senha mestra: {}", token),
        ("Senha do banco de dados: {}", token),
        ("Senha Wi-Fi: {}", token),
        ("A senha era {}", token),
        ("A senha que eu uso é {}", token),
        ("Palavra-passe: {}", token),
        ("Chave de assinatura: {}", token),
        ("Chave de criptografia: {}", token),
        ("Chave SSH privada: {}", token),
        ("Chave de API do serviço: {}", token),
        ("Chave de recuperação: {}", token),
        ("Token de acesso da conta: {}", token),
        ("Credencial de produção: {}", token),
        ("Frase de recuperação: {}", token),
        ("Código de login: {}", code),
        ("Código de uso único: {}", code),
        ("Código recebido por SMS: {}", code),
        ("Código do autenticador: {}", code),
        ("Código de autenticação de dois fatores: {}", code),
        ("Código temporário: {}", code),
        ("Código de validação: {}", code),
        ("Your login code is {}", code),
        ("PIN do cartão: {}", code),
        ("PIN do aplicativo: {}", code),
        ("Access code: {}", code),
        ("Chave PIX aleatória: {}", 'deadbeef-abcd-4cde-babc-012345abcde0'),
        ("RG do titular: {}", code + "-0"),
        ("Nome do titular: {}", owner),
        ("Nome completo do titular: {}", owner),
        ("Endereço completo: {}", address),
        ("Endereço de entrega: {}", address),
        ("Agência bancária: {}", "0000-5"),
        ("Conta corrente: {}", code + "-0"),
        ("Número da conta bancária: {}", code + "-0"),
        ("senha_atual={}", token),
        ("senhaAnterior={}", token),
        ("passwordConfirm={}", token),
        ("password[0]={}", token),
        ("pinCode={}", code),
        ("JSESSIONID={}", token),
        ("PHPSESSID={}", token),
        ("ASP.NET_SessionId={}", token),
        ("connect.sid={}", token),
        ("X-Session-ID: {}", token),
        ("X-Session-Key: {}", token),
        ("https://example.invalid/q?X-Goog-Signature={}", token),
        ("code_verifier={}", token * 3),
        ("curl -b {} https://example.invalid", "sid=" + token),
        ("curl --cookie '{}' https://example.invalid", "JSESSIONID=" + token),
        ("WIFI:T:WPA;S:Demo;P:{};;", token),
        ("Senha — {}", token),
        ("Senha → {}", token),
        ("Senha: {}", token),
        ("Código de segurança: {}", code),
        ("Nome completo: {}", owner),
        ("Cookie: {}", "sid=" + token),
        ("X-Access-Token: {}", token),
        ("env TOKEN={} python job.py", token),
    ]


EXAMPLES = _examples()
BASELINE = "Revisar a configuração inerte do ambiente."


@pytest.fixture(scope="module")
def repository(tmp_path_factory):
    repo = tmp_path_factory.mktemp("disclosures") / "repo"
    fixture_repository(repo, {"demo.py": "def soma(a, b): return a+b\n"}, "Amostra local")
    return repo


@pytest.fixture
def client(monkeypatch):
    send = Mock(return_value=("Resposta sintética.", None))
    confirm = Mock(return_value=True)
    hidden = Mock()
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "_hidden_line", nullcontext)
    monkeypatch.setattr("getpass.getpass", hidden)
    return send, confirm, hidden


def _session(repo, profile):
    return terminal.Session(repo=repo, data_dir=profile, use_sources=False, chat=Conversation(approved=True))


@pytest.mark.parametrize("text", [
    "Onde a senha atual é validada?",
    "Como é validada a senha da conta?",
    "O formulário pede a senha anterior?",
    "A senha atual é válida?",
    "Como trocar a senha atual?",
    "Como trocar minha senha atual?",
    "Como guardar a senha do banco de dados?",
    "Onde está a senha do banco de dados?",
    "Como renovar o token de acesso da conta?",
    "Como gerar uma chave PIX aleatória?",
    "Como alterar a senha do Wi-Fi?",
    "Quanto tempo dura o código de login?",
    "Onde o código de uso único é gerado?",
    "Como funciona o código de login?",
    "Meu código é válido?",
    "Meu código é lento, como otimizar?",
    "O que faz a função senhaAtual em conta.py?",
    "O parâmetro passwordConfirm é obrigatório?",
    "Procure por confirmarSenha() nos testes.",
    "Onde o X-Session-ID é verificado?",
    "Qual é a duração do cookie JSESSIONID?",
    "Como gerar um code_verifier para PKCE?",
    "Onde está o code_verifier na documentação?",
    "Como ler o QR Code do Wi-Fi?",
    "Como validar o dígito de uma conta corrente?",
    "Explique o formato do documento de identidade.",
    "Onde aparece o nome do titular?",
    "Qual é a máscara do campo RG do titular?",
    "Onde altero o PIN do cartão?",
    "Como funciona o código de autenticação de dois fatores?",
    "Como validar o endereço completo?",
    "Onde fica a chave de API do serviço?",
    "Qual arquivo lê a senha do banco de dados?",
    "Onde a senha do banco de dados é validada?",
    "Qual é a diferença entre chave secreta e chave pública?",
    "Como exibir apenas os dígitos finais do cartão?",
    "Como validar o endereço de e-mail?",
    "Resuma os dados de demonstração.",
    "Senha atual: <redacted>",
    "Código de login: <redacted>",
    "JSESSIONID=<redacted>",
    "<input name=\"passwordConfirm\" type=\"password\" value=\"\">",
    "Onde fica a senha de acesso?",
    "Qual é o formato da chave PIX?",
    "Onde o token é validado?",
    "How do I change my current password?",
    "How does the login code expire?",
])
def test_references_and_questions_arrive_unchanged(text):
    prompt_privacy.check(text)
    prompt_privacy.check("/ask " + text)
    assert prompt_privacy.without_private(text) == text
    assert review.input_bytes(text) == text.encode("utf-8")
    assert prompt_privacy.reply(text) == {"answer": text}


@pytest.mark.parametrize("template, value", EXAMPLES)
def test_direct_clients_history_and_private_spans(template, value):
    text = template.format(value)
    assert prompt_privacy.sensitive_entry("/ask " + text)
    history = CommandHistory()
    history.append_string("/help")
    history.append_string("/read " + text)
    assert history.bring_back(text) is False
    assert history.get_strings() == ["/help"]
    for check, data in [
        (prompt_privacy.check, text),
        (prompt_privacy.check_messages, [{"role": "user", "content": text}]),
        (review.input_bytes, text),
        (prompt_privacy.without_private, text),
        (prompt_privacy.without_private, "[privado]detalhes[/privado]. " + text),
    ]:
        with pytest.raises(prompt_privacy.SensitivePrompt) as error:
            check(data)
        assert str(error.value) == prompt_privacy.BLOCKED
        assert value not in repr(error.value)
    result = prompt_privacy.reply(text)
    assert result["answer_withheld"] is True and value not in str(result)


@pytest.mark.parametrize("template, value", EXAMPLES)
def test_explicitly_masking_the_whole_value_preserves_the_question(template, value):
    hidden = template.format("[privado]" + value + "[/privado]")
    expected = template.format("<redacted>")
    assert prompt_privacy.without_private(hidden) == expected
    assert review.input_bytes(expected) == expected.encode("utf-8")
    assert prompt_privacy.reply(expected) == {"answer": expected}


@pytest.mark.parametrize("template, value", EXAMPLES)
@pytest.mark.parametrize("route", ["/ask", "/privado", "/checkpoint objetivo"])
def test_no_dispatch_consent_output_or_storage(route, template, value, repository, tmp_path, capsys, client):
    state = _session(repository, tmp_path)
    send, confirm, hidden = client
    hidden.return_value = text = template.format(value)
    line = route if route == "/privado" else route + " " + text
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        state.execute(line)
    assert str(error.value) == prompt_privacy.BLOCKED
    assert value not in repr(error.value)
    assert hidden.call_count == int(route == "/privado")
    send.assert_not_called()
    confirm.assert_not_called()
    assert value not in "".join(capsys.readouterr())
    assert not (state.chat.history or state.transcript or state.failed_line or state.last_answer)
    assert value not in repr((state.chat.excerpts, state.chat._meant))
    assert list(tmp_path.iterdir()) == []


def _saved(profile):
    database = profile / "review-ledger.sqlite3"
    assert database.is_file()
    with closing(sqlite3.connect(database)) as conn:
        return conn.execute("SELECT objective FROM anaconda_session_state").fetchall()


def _absent(profile, value):
    for path in profile.rglob("*"):
        assert value not in path.name
        if path.is_file():
            data = path.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert value.encode(encoding) not in data


@pytest.mark.parametrize("template, value", EXAMPLES)
def test_checkpoint_preserves_existing_objective(template, value, repository, tmp_path):
    def save(objective):
        session_state.checkpoint(tmp_path, repository, ".", "model", 32000, objective=objective)

    save(BASELINE)
    assert _saved(tmp_path) == [(BASELINE,)]
    with pytest.raises(ValueError) as error:
        save(template.format(value))
    assert str(error.value) == "Use um objetivo local de até 240 caracteres em uma linha, sem dados sensíveis."
    assert _saved(tmp_path) == [(BASELINE,)]
    _absent(tmp_path, value)


def test_visible_questions_and_masked_questions_reach_the_client(repository, tmp_path, client):
    send, confirm, hidden = client
    valid = "Como implementar o fluxo local?"
    state = _session(repository, tmp_path)
    state.execute("/ask " + valid)
    send.assert_called_once()
    assert json.loads(send.call_args.args[0].splitlines()[-1]) == {"role": "user", "content": valid}
    before = repr((state.chat.history, state.transcript, state.last_answer, state.chat._meant))
    assert valid in before
    marker = uuid4().hex
    hidden.return_value = "Como trocar a senha de [privado]" + marker + "[/privado]?"
    state.execute("/privado")
    hidden.assert_called_once()
    confirm.assert_called_once_with()
    assert send.call_count == 2
    wire = send.call_args.args[0]
    expected = "Como trocar a senha de <redacted>?"
    assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": expected}
    assert valid not in wire and marker not in wire
    assert repr((state.chat.history, state.transcript, state.last_answer, state.chat._meant)) == before
    _absent(tmp_path, marker)


@pytest.mark.parametrize("field", [
    "Senha atual", "Senha do banco de dados", "Senha Wi-Fi", "Palavra-passe",
    "Chave PIX aleatória", "Chave SSH privada", "Chave de API do serviço", "Chave de recuperação",
    "Token de acesso da conta", "Credencial de produção", "Frase de recuperação", "Código de login",
    "Código de autenticação de dois fatores", "Código de uso único", "Código recebido por SMS",
    "Código do autenticador", "PIN do aplicativo", "Access code", "Nome completo do titular", "RG do titular",
    "Endereço de entrega", "Agência bancária", "Conta corrente", "Número da conta bancária",
    "password[0]", "pinCode", "JSESSIONID", "PHPSESSID", "ASP.NET_SessionId", "connect.sid", "X-Session-ID",
    "X-Session-Key", "X-Goog-Signature", "code_verifier", "Cookie",
])
def test_same_field_in_pasted_rows_labels_and_quoted_logs(field):
    marker = "D7" + uuid4().hex[:16]
    assert prompt_privacy.ends_in_field("/read lote " + field)
    for template in [
        "**{}**: {}", "{} — {}", "{} → {}", "{}\t{}", "{},type\n{},base",
        "{}\tname\n{}\tbase", "| {} | name |\n| --- | --- |\n| {} | base |",
    ]:
        text = template.format(field, marker)
        for raw in (text, "/checkpoint objetivo " + text, json.dumps(text)):
            with pytest.raises(prompt_privacy.SensitivePrompt):
                prompt_privacy.check(raw)
        omitted = template.format(field, "<redacted>")
        assert review.input_bytes(omitted) == omitted.encode("utf-8")


@pytest.mark.parametrize("phrase", [
    "my passphrase was invalid{}", "my password was invalid-{}", "a senha era inválida.{}",
    "a senha era inválida {}", "meu token atual é válido{}", "a senha do banco de dados é pública-{}",
    "WIFI:S:Demo\\;rede;T:WPA;P:{};;", "WIFI:P:{};T:WPA;S:Demo;;", "curl --cookie name={} site",
])
def test_status_words_and_new_separators_cannot_hide_a_value(phrase):
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.check(phrase.format(uuid4().hex))


@pytest.mark.parametrize("text", [
    "my passphrase was invalid", "a senha era inválida", "Verifique se a minha chave mestra é válida?",
    "Meu token atual é válido?", "A senha de Wi-Fi é pública?", "How do I change my current password?",
    "curl --cookie cookies.txt https://example.invalid", "WIFI:T:nopass;S:Demo;P:;;",
])
def test_asking_about_status_does_not_supply_a_value(text):
    assert review.input_bytes(text) == text.encode("utf-8")
