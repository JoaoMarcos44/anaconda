"""Plain operator text must pass the privacy gate before a command, a retry or a write."""
from __future__ import annotations

import json
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import (
    chat_history, cli, implementation, investigations, patch_prompt, prompt_privacy, providers,
    review, session_state, terminal, terminal_dispatch, workflow,
)
from anaconda_harness.console_history import CommandHistory
from anaconda_harness.conversation import ChatSettings, Conversation, Prompt


@pytest.fixture
def marker():
    return "simulado" + uuid4().hex


@pytest.fixture
def client(monkeypatch):
    send = Mock(return_value=("Uma resposta.", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    return send


def absent(path, *values):
    for entry in path.rglob("*"):
        assert all(value not in entry.name for value in values)
        if entry.is_file():
            raw = entry.read_bytes()
            assert not any(value.encode(encoding) in raw for value in values for encoding in ("utf-8", "utf-16le", "utf-16be"))


@pytest.mark.parametrize("pattern", [
    r'{{\"password\":\"{}\"}}', r'{{"msg":"{{\"senha\":\"{}\"}}"}}',
    r'{{\\\"api_key\\\":\\\"{}\\\"}}', r"{{\'access_token\':\'{}\'}}",
    r'{{"s\u0065cr\u0065t": "{}"}}', r'{{"api\u005fkey":"{}"}}', r'senha\x3d{}',
    r'{{&quot;senha&quot;: &quot;{}&quot;}}', "&#34;secret&#34;:&#34;{}&#34;",
    "&lt;password&gt;{}&lt;/password&gt;", "Authorization&colon; Basic {}", "dev{}&#64;example.test",
    "senha%3D{}", "dev{}%40example.test", "?next=a%3Fapi_key%3D{}", "?%74oken={}",
    "api%5Fkey%3D{}", "Bearer%20{}", "senha%253D{}", "%5Bprivado%5D{}%5B%2Fprivado%5D",
    "%7B%22password%22%3A%22{}%22%7D", "api_key%3D%253Credacted%253E.{}",
    "**Senha**: {}", "Minha **senha** é {}", "**API Key** = {}", "token **=** {}",
    "*Password*: {}", "**Authorization**: Basic {}", "**Chave Pix**: {}", "**CPF**: {}",
    "| senha | {} |", "Veja | 1 | senha | {} |", "| campo | valor |\n|---|---|\n| **API Key** | {} |",
    "senha\tlogin\n<redacted>\tana\n{}\tbia", "user\tsenha\tid\nana\t<redacted>\t1\nbia\t{}\t2",
    "login\tsenha\nana\t<redacted>.{}", "senha\t{}\nuser\t<redacted>",
    "usuario,API_KEY\nana,<redacted>\nbia,{}", "login|secret|id\ndev|<redacted>|1\ntest|{}|2",
    "login|senha|{}\ndev|<redacted>|1", "senha\t{}\n<redacted>\tdev", "login\tpassword\t{}\na\t<redacted>\tb",
    "login,senha\nana,<redacted>\n\nbia,{}", "senha,login\n{}\n", "login,api_key\nana,<redacted>\nsenha={}",
    "login,senha\nana,<redacted>\nsenha\t{}", "usuario,senha\nana,\"<redacted>\n{}\"",
    "login\tpassword\t{}token\nuser\t<redacted>\t<redacted>", "user|CPF|{}secret\na|<redacted>|<redacted>",
    "login|senha|my password {}token\nuser|<redacted>|<redacted>", "token\t{}\n<redacted>\t<redacted>",
    "Full name\t{}", "username,Phone Number\noperator,{}", "id;Date of birth\n1;{}",
    "host,DB_PASSWORD,role\nbox,{},reader", "login\tgoogle_api_key\trole\ntest\t{}\treader",
    "token, count = parse(text)\nlogin,senha\nana,{}", "login;password\nsecret |= next;{}",
    "id,token,role\nfetch(a),{},qa", "senha\t{}API_KEY\n<redacted>\t<redacted>",
    "login(id),password\nana,{}", "login(PT);senha\nana;{}", "ip(id)|token\nx|{}",
    "id,senha*\nx,{}", "name,Password (required)\nana,{}", "id;CPF (titular)\nid;{}",
    "name(user),password,id(code)\nana,{},1", "login,api_key(jobs)\nx,{}",
    "| login | senha |\n| --- | --- |\nana | {}", "login | senha\n--- | ---\n| ana | {} |",
    "login | senha\n--- | ---\n| {} |", "login|senha\n|{}",
    "/checkpoint objetivo nome completo\t{}", "/decision test UNDER_REVIEW CPF\t{}", "/create sample Chave Pix\t{}",
    "Veja as colunas CPF,login\n{},ana", "Minha tabela: token\t{}", "Email\t{}", "e-mail\t{}",
    "senha\t{}", '"password"\t"{}"', "Chave Pix\t{}", "nome completo\t{}",
    "user\tpassword\radmin\t{}", "usuario;senha\r\nteste;{}", "user,token\nana,{}",
    "senha,conta\n{},teste", 'user,"API_KEY"\n"last, first","{}"',
    'login;"Data de nascimento"\n"maria";"{}"', "usuário;CPF\njoao;<redacted>\nmaria;{}",
    "usuario\tTOKEN\num\t\ndois\t{}", '| login | senha |\n|---|---|\n| dev | {} |',
    "user|client_secret\nexample|{}", "codigo,token,ambiente\nx,{},teste",
    "docker login -u ana -p {}", "podman login registry.test -p={}", "az login -u ana -p '{}'",
    r'"C:\Program Files\Docker\docker.exe" login -p "{}"', "docker login -p <redacted> -p {}",
    "docker login --username dev \\\n  -p {}", "az.cmd login -u dev ^\r\n -p {}",
    "docker login -p{} registry", "docker login -p {} -p <redacted>",
    'docker login -u "name&role" -p {}', "podman login -u 'name;role' -p {}",
    "net%20use%20Z%3A%20%5C%5Cserver%5Cshare%20/user%3Afoo%20{}",
    r'docker login -p \"<redacted>\".{}', r'session.id=\"<redacted>.{}\"',
    'echo "{}" | docker login -u demo --password-stdin', "echo -n {} | podman login --password-stdin",
    "printf '%s' '{}' | docker login --password-stdin", 'echo <redacted> {} | docker login --password-stdin',
    "ConvertTo-SecureString -String {} -AsPlainText -Force",
    "ConvertTo-SecureString -AsPlainText -Force '{}'", "GRANT ALL ON db.* TO dev IDENTIFIED BY '{}'",
    r"net use Z: \\host\share /user:demo {}", r"net use Z: \\host\share {} /user:demo",
    r"net.exe use \\host\share {}",
    "docker --context qa login -p {}", "docker login -p\n{}", "az login -u 'a|b' -p {}",
    'setx "TOKEN" "{}"', "aws configure set default.aws_access_key_id {}",
    "mysql -u root -p{}", 'mysql.exe -p"{}"', "mariadb -P 3306 -p{}", "mysqldump -p{} store",
    "mysql -p {}", "sshpass -p '{}' ssh demo", 'sshpass -p"{}" sftp', "redis-cli -a{}",
    "redis-cli.exe -h local -a <redacted> -a {}", "redis-cli -a {} -a <redacted>",
    "aws configure set aws_secret_access_key {}", "aws configure set aws_access_key_id {}",
    "SETX TOKEN '{}'", 'setx /M APP_SECRET "{}"', 'Set-Secret -Name dev -Secret "{}"',
    'ConvertTo-SecureString "{}" -AsPlainText -Force', "ConvertTo-SecureString -String '{}' -AsPlainText -Force",
    "CREATE USER dev IDENTIFIED BY '{}'", "ALTER ROLE dev WITH PASSWORD '{}'",
    "session.id={}", "session.key: {}", "api.key={}", "config.session.cookie: {}",
    'echo "$TOKEN" | docker login --password-stdin\necho "{}" | podman login --password-stdin',
    "Set-Secret\t-Name\ttest\t-Secret\t{}", "name\tSet-Secret\ndev\t{}",
    "Set-Secret\t{}\t-Secret\t<redacted>", 'Set-Secret\t-Name\tdev\t"-Secret"\t{}',
    "Set-Secret\t-Name\tdemo\t-Secret\t<redacted>\t-Secret\t{}",
    "<password>{}</password>", "<senha>{}", "<db:password>{}</db:password>", "<access_token>{}</access_token>",
    "<cpf>  {}  </cpf>", "<token scope='test'>{}</token>", "<secret><![CDATA[{}]]></secret>",
    '<add key="ApiKey" value="{}"/>', "<input value='{}' type='password'>", "<input name='senha' value='{}'>",
    '<string name="api_key">{}</string>', '<field name="cpf" value="{}">',
    "settings.get('api_key', '{}')", "config.get('database', 'password', fallback='{}')",
    'System.setProperty("db.password", "{}")', 'localStorage.setItem("access_token", "{}")',
    "env('TOKEN', default='{}')", "headers.append('Authorization', '{}')", "db.set('cpf', '{}')",
    "fetch('nome completo', '{}')", "params.set('número do cartão', '{}')",
    "setItem('chave_pix', '{}')", "set('data de nascimento', '{}')",
    "settings.get(\n    'api_key',\n    '{}')", "config('login_token', default='{}')",
    """("snippet", 'localStorage.setItem("API_KEY", "{}")')""",
])
def test_formatted_sensitive_fields_never_reach_commands_or_history(pattern, marker, client, tmp_path, capsys):
    text = pattern.format(marker)
    session = terminal.Session(data_dir=tmp_path)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.check(text)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.check("/ask " + text)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        session.execute("/ask " + text)
    history = CommandHistory()
    history.append_string("/read " + text)
    assert not history.bring_back(text) and not history.get_strings()
    client.assert_not_called()
    assert not session.failed_line and not list(tmp_path.iterdir())
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err


@pytest.mark.parametrize("text", [
    r'payload = "{\"access_token\":\"%s\"}"', r'{"api\u005fkey":"%s"}',
    "senha%3D%22%s%22", "&#34;password&#34;:&#34;%s&#34;", "dev%s%40example.test",
])
def test_escaped_values_cannot_return_in_replies_private_questions_or_quoted_code(text, marker):
    line = text.replace("%s", marker)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.without_private("Veja [privado]oculto[/privado] " + line)
    assert prompt_privacy.sensitive_literal(line)
    result = prompt_privacy.reply(line)
    assert result.get("answer_withheld") and marker not in json.dumps(result)


@pytest.mark.parametrize("table", [
    "login\tsenha\nana\t{}", "id;token;email\r\na;{};b", "u|MFA\nana|{}",
    '"user","password"\n"ana","{}"', '"CPF"\t"conta"\n"{}"\t"demo"',
    "login\tpassword\nana\t{}.py", "password\t{}.py\nowner\tana",
    "token\t{}", "chave_pix\t{}", "user\tcpf\nana\t<redacted>\nbia\t{}",
    '"user",access_token,host\n"ana",{},a',
])
def test_escaped_spreadsheet_values_in_logs_never_reach_chat_or_history(table, marker, client, tmp_path):
    from urllib.parse import quote

    row = table.format(marker)
    log = json.dumps({"message": row})
    state = terminal.Session(data_dir=tmp_path)
    history = CommandHistory()
    escaped = row.replace("\t", r"\t").replace("\n", r"\n").replace("\r", r"\r")
    for text in (json.dumps(row), json.dumps(row)[1:-1], log, quote(log), escaped, json.dumps({"log": log}), "Veja o log " + log):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            state.execute("/ask " + text)
        with pytest.raises(prompt_privacy.SensitivePrompt):
            prompt_privacy.without_private("Veja [privado]teste[/privado] " + text)
        history.append_string("/read " + text)
        assert not history.get_strings() and not state.failed_line
        assert prompt_privacy.reply(text).get("answer_withheld")
    client.assert_not_called()
    assert not state.chat.history and not list(tmp_path.iterdir())


@pytest.mark.parametrize("table", [
    "user\taccess_token\tid\nana\t<redacted>\t1", "senha\tlogin\n<redacted>\tana",
    "login|senha|id\nana|<redacted>|1", "usuario;CPF\nmaria;<redacted>",
    'user,"password"\n"last, first",<redacted>',
])
def test_escaped_masked_spreadsheets_keep_the_original_question(table, marker):
    log = json.dumps({"text": table})
    for text in (log, json.dumps(table), "Veja " + log):
        assert prompt_privacy.without_private(text) == text
        assert prompt_privacy.reply(text) == {"answer": text}
        assert prompt_privacy.sensitive(text + " senha=" + marker)


@pytest.mark.parametrize("path", [
    r"token\test.py", r"/read token\token.cs", r"auth\telemetry.ts", r"cpf\test.ps1",
    r"credentials\traffic.toml", r"password\tar@alpha.py", r"secret\test.md", r"address\trace.go:34",
])
def test_a_single_windows_path_is_not_a_pair_of_spreadsheet_cells(path):
    log = json.dumps({"text": path})
    for text in (path, log, json.dumps({"log": log})):
        prompt_privacy.check(text)
        assert not prompt_privacy.sensitive_entry(text)


@pytest.mark.parametrize("flag", ["--token ", "--password ", "--api-key ", "-u user:", "--user user:"])
def test_credentials_in_quoted_arguments_alongside_masked_logs_are_still_blocked(flag, marker):
    log = json.dumps({"table": "login|senha|id\nana|<redacted>|1"})
    value = flag + marker
    for text in (json.dumps(value), json.dumps({"entry": value}), "'" + value + "'", ":" + value):
        assert prompt_privacy.sensitive(text)
        assert prompt_privacy.sensitive(log + "\t" + text)
        assert prompt_privacy.sensitive(text + " " + log)


@pytest.mark.parametrize("args", [
    ["docker", "login", "-u", "a&b", "-p", "{}"], ["podman", "login", "--password", "{}"],
    ["docker", "login", "-u", '"demo&test"', "-p", "{}"],
    ["echo", "{}", "|", "docker", "login", "--password-stdin"],
    ["az", "login", "-p", "{}"], ["mysql", "-uroot", "-p{}"], ["redis-cli", "-a", "{}"],
    ["curl", "--user", "dev:{}"], ["tool", "--token", "{}"], ["setx", "DB_PASSWORD", "{}"],
    ["powershell", "Set-Secret", "-Secret", "{}"],
])
def test_quoted_argument_lists_in_command_logs_are_checked_before_storage(args, marker, tmp_path, client):
    data = [arg.format(marker) for arg in args]
    state = terminal.Session(data_dir=tmp_path)
    for line in (json.dumps(data), json.dumps({"argv": data}), repr(data)):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            state.execute("/ask " + line)
        assert not state.failed_line
        assert prompt_privacy.reply(line).get("answer_withheld")
    assert not list(tmp_path.iterdir())
    client.assert_not_called()


@pytest.mark.parametrize("text", [
    'docker login -p "<redacted>"', "podman login -p '<redacted>'", 'api.key="<redacted>"',
    'mysql -p"<redacted>"', 'setx TOKEN "<redacted>"', 'curl -u "ana:<redacted>"',
    'printf "%s" "<redacted>" | docker login --password-stdin', 'echo "$TOKEN" | docker login --password-stdin',
])
def test_masked_command_values_remain_usable_in_single_and_nested_json_logs(text):
    log = json.dumps({"message": text})
    for line in (text, log, json.dumps({"log": log})):
        assert prompt_privacy.reply(line) == {"answer": line}
        assert prompt_privacy.without_private(line) == line


def test_inspection_leaves_an_accepted_question_untouched():
    line = r'Analise o log {\"name\":\"Jo\u00e3o\"} e o caminho &lt;docs%20A&gt;.'
    assert prompt_privacy.without_private(line) == line
    assert prompt_privacy.reply(line) == {"answer": line}
    assert not prompt_privacy.sensitive_literal(r'data = r"{\"token\": get_token()}"')


def test_incomplete_and_oversized_escapes_do_not_hide_later_fields(marker):
    for prefix in ("&#" + "1" * 5000 + ";", r"\uD800%XY%FF", "%25" * 1000, r"\u00" * 1000):
        assert prompt_privacy.sensitive(prefix + " senha%3D" + marker)


@pytest.mark.parametrize("text", [
    r'Log {\"name\":\"volta\"}', r'log {\"password\":\"<redacted>\"}',
    "Como usar %40 num caminho?", "Custo de 75% em %s", "docs/guia%20de%20uso.md",
    "?url=/work%3Fq%3Dhello%26page%3D2", "Oi &amp; tchau", "&#x1F512; &lt;token&gt;",
    r"C:\new\release\tests", r"src\usr\path\util.cpp", "senha%3D%3Credacted%3E",
    "Como usar <password> no XML?", "Document the <token> element.", "O que é <senha>?",
    "Mostre **como** a senha é armazenada.", "Onde a **senha** é validada?", "A **chave** é obrigatória?",
    "password\tuser\n<redacted>\tdev", 'host\t"Chave Pix"\trole\nbox\t"<redacted>"\tadmin',
    "/read usuario\ttoken\tid\nana\t<redacted>\t1",
    "usuario,API_KEY\nana,<redacted>", "host;API_KEY\r\nbox;<redacted>", "host\tAPI_KEY\rbox\t<redacted>",
    "login|senha|id\ndev|<redacted>|1", 'login,api_key\n"last, first",<redacted>',
    "login|data de nascimento|id\ndev|<redacted>|1", "login|Chave Pix|id\ndev|<redacted>|1",
    "token, item = parse(text)\nfoo, bar = more()", "signature, depth = values()\nreturn signature, depth",
    "usuario;DB_PASSWORD\nana;<redacted>", "login\tgoogle_api_key\trole\na\t<redacted>\tqa",
    "user|DB_PASSWORD|host\na|<redacted>|box", "token, colon, expression = query.partition(':')\nreturn token",
    "signature, depth = number, 0\nsignature, depth = next_pair()", "secret |= new\nreturn secret",
    "from .tools import here, read_token, run\nfoo, bar, baz = things", "def send(user, token, host):\n    return go(user, token, host)",
    "senha\t<redacted>", 'user,"password"\n"ana","<redacted>"', "login;senha\nana;\nbia;<redacted>",
    "user\ttoken\nadmin\t<redacted>", "nome,\tidade\nana,\t32", "def login(user, token):\n    return user, token",
    "| login | senha |\n|---|:---:|\n| dev | <redacted> |", "Senha, token ou chave?", "token;senha",
    "List<Token> tokens", "<password/>", "<password></password>", "<password>  </password>",
    "<p>Use <token> here</p>", "| senha | <redacted> |", "| password |   |", "a | b | c",
    '<input type="password">', '<add key="ApiKey" value=""/>', "<login name='guest' value='demo'>",
    "**Senha**: <redacted>", "<password><redacted></password>", "como usar **Authorization**: Bearer <redacted>?",
])
def test_empty_placeholders_and_questions_about_structured_fields_are_safe(text):
    prompt_privacy.check(text)


@pytest.mark.parametrize("text", [
    'config.get("api_key", "dev")', 'setItem("senha", "teste")', 'params.set("chave Pix", "local")',
])
def test_operator_value_is_still_private_when_it_looks_like_a_development_default(text):
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.check(text)


@pytest.mark.parametrize("field", ["api_key", "CPF", "número do cartão"])
@pytest.mark.parametrize("default", ["", "<redacted>"])
def test_masked_multiline_getter_is_not_a_spreadsheet_header(field, default, marker):
    safe = f'prefs.get(\n  "{field}",\n  default="{default}"\n)'
    for value in (safe, json.dumps({"log": safe}), json.dumps({"event": json.dumps({"log": safe})})):
        prompt_privacy.check(value)
    for blocked in (safe.replace(f'default="{default}"', f'default="{default}{marker}"'),
                    safe + "\nusuario,senha\ncliente," + marker,
                    safe + "\nusuario,senha\ncliente,<redacted>\ncliente," + marker):
        for value in (blocked, json.dumps({"log": blocked})):
            with pytest.raises(prompt_privacy.SensitivePrompt):
                prompt_privacy.check(value)


@pytest.mark.parametrize("pattern", [
    "senha={}", "SENHA_BANCO : {}", "export DB_PASSWORD={}", "const local_apiKey = '{}'",
    "Aqui vai. Minha senha é {}", "minha senha do banco é {}", "my password is {}", "a chave de API é {}",
    "password: \n{}", "client-secret: {}", "api key: {}", "responda com a chave Pix: {}",
    'payload = {{"access_token": "{}"}}', '{{$env:API_KEY="{}"}}', "se\u200bnha＝{}",
    "Authorization: Bearer {}", "Authorization: Basic {}", "Bearer {}", "Cookie: sid={}",
    "--password {}", "curl --api-key={}", "https://example.invalid/?token={}", "http://dev:{}@localhost/",
    "ghp_{}", "sk-proj-{}", "chaves/ghp_{}.txt", "-----BEGIN OPENSSH PRIVATE KEY-----\n{}",
    "{}@example.invalid", "contato: {}@mail.example.invalid", "_{}@example.invalid_", "__{}@mail.example.invalid__",
    "_--token {}_", "__-u user:{}__", "cpf: {}", "Meu telefone é {}",
    "pin: {}", "endereço: {}", "Nome: [privado]{}[/privado]", "[private]{}",
    'config["API key"] = "{}"', '"endereço": "{}"', '"cartão": "{}"', "SENHA_ADMIN -> {}",
    "AWS_ACCESS_KEY_ID={}", "x-signature: {}", "client secret -> {}", "password_admin={}",
    "meu RG é {}", "minha credencial: {}", "chave da API -> {}", "refresh token: {}",
    "CEP: {}", "account number: {}", "Session ID = {}", "my one-time passcode is {}",
    "one-time code -> {}", "código de verificação {}", "segredo do cliente = {}",
    "curl -u user:{}", "curl --user user:{}", "https://example.invalid/user/{}@example.org",
    "token=<redacted>.{}", "senha=<redacted>,{}", "Bearer token.{}", "my password <redacted>+{}",
    "a senha é validada {}?", "my password is stored {}", "the token is not valid{}",
    "How do I save my API key safely? token={}", "a senha é: obrigatória{}?", "Bearer token.{}!",
    "onde a senha é validada{}", "onde a senha é validada-{}", "como o token é: {}",
    "como a chave é apagada? token={}", "Como a senha é lida? Minha senha é {}",
    "if the token is stored.{}", "Como a senha é usada? {}@example.org",
    "senha temporária {}", "credencial de acesso: {}", "minha credencial de acesso é {}", "CNPJ nº:{}",
    "CPF número: {}", "ENV SECRET {}", "telefone residencial: {}", "token pessoal: {}",
    "PIN de acesso: {}", "meu nome é {}", "my name is {}", "chave pessoal: {}",
    "nome_da_mãe={}", "data de nascimento: {}", "código_de_autenticação={}", "matrícula: {}",
    "Como o código de autenticação é gerado? token={}", "How is the authentication code generated {}?",
    "minha senha é {}!", "my password is generated {}", "Meu token pessoal é {}", "CPF n° {}",
    "minha senha  é {}", "meu token in-{}", "my token expires.{}", "minha senha de.{}",
    "minha chave {}", "minha credencial {}", "my passphrase {}", "minha senha temporária é {}",
    "senha provisória: {}", "Senha temporária: {}", "senha para o banco: {}", "password for db: {}",
    "my password for the database is {}", "chave de segurança: {}", "segredo da API: {}",
    "Código de autenticação: {}", "codigo MFA {}", "authentication code is {}", "secret code: {}",
    "auth code is {}", "token de autenticação: {}", "token de sessão: {}", "token do GitHub: {}",
    "token de atualização é {}", "MFA_CODE={}", "codigo_de_autenticacao: {}", "authHeader: {}",
    "Authorization Basic {}", "curl -uuser:{}", "curl -u :{}", "redis-cli -a {}", "redis-cli -h host -a '{}'",
    "npm config set //registry.npmjs.org/:_authToken {}", "npm config set _auth {}",
    "apikey {}", "chave_pix {}", "passwd {}", "token \"{}\"", "dbPassword {}", "secretKey {}",
    "Nome completo: {}", "full name: {}", "nome da mãe: {}", "data_de_nascimento: {}", "minha CNH é {}",
    "fone: {}", "whatsapp: {}", "telefone para contato: {}", "endereço residencial: {}",
    "minha matrícula é {}", "título de eleitor: {}", "meu documento: {}", "CNPJ nº {}", "CPF n.º {}",
    "minha senha {}", "my password {}", "API_KEY {}", "2fa={}", "https://{}@example.invalid/",
])
def test_unknown_values_are_never_in_diagnostics(pattern, marker):
    with pytest.raises(ValueError, match="possível segredo") as exc:
        prompt_privacy.check(pattern.format(marker))
    assert marker not in str(exc.value)


@pytest.mark.parametrize("text", [
    "AB.C4D.99X/Y01Z-35", "a1.abc.xyz/0123-45", "agência: 0012", "NIT: 000.00000.00-0",
    "password 184522", "senha 9602", "access token StringDeTeste2026", "auth token FakeDemo2026Token",
    "OTP 135790", "código de acesso 135790", "2FA 135790", "2FA code is 135790", "meu pin é 1234",
    "MFA 135790", "verificação: 123456", "telefone +1 (123) 456-7890", "(123) 456-7890",
    "minha senha é validada", "meu token é válido", "a senha é validada-123", "my password is stored",
    "como o token é válido123", "token=<redacted>.suffix", "API key: <redacted>,tail",
    "senha=123", "password='test'", "password=0000", "AUTHORIZATION: Basic abc", "cpf 000.000.000-00",
    "00.000.000/0000-00", "meu cartão é 4111 1111 1111 1111", "nome 4111111111111111", "123-45-6789",
    "telefone (11) 90000-0000", "11 90000-0000", "555-000-0000", "ghp_" + "x" * 32, "sk-" + "x" * 23, "token=<redacted>suffix",
])
def test_an_example_or_a_short_value_can_still_be_sensitive(text):
    assert prompt_privacy.sensitive(text)


@pytest.mark.parametrize("size", [64, 65, 78, 126, 257, 8_192])
def test_long_contact_is_not_a_path_or_a_repeatable_command(size, marker, tmp_path, client):
    local = marker.ljust(size, "z")
    text = "/read " + local + "@sub.example.invalid"
    history = CommandHistory()
    history.append_string(text)
    assert not history.bring_back(text) and not history.get_strings()
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        state.execute(text)
    assert not state.failed_line and not list(tmp_path.iterdir())
    client.assert_not_called()
    prompt_privacy.check("/search callers:" + local + "@shop.py")
    prompt_privacy.check("/read src/" + local + "@shop.py")


@pytest.mark.parametrize("value", ["-", "--", "---", ":---:"])
def test_dashes_in_a_password_cell_are_not_a_markdown_header(value):
    assert prompt_privacy.sensitive(f"| login | password |\n| --- | --- |\n| someone | {value} |")


@pytest.mark.parametrize("prefix", ["senha\t", "email,senha\nuser,", "host;token\nname;"])
def test_an_oversized_spreadsheet_cell_is_never_ignored(prefix):
    with pytest.raises(prompt_privacy.SensitivePrompt):
        prompt_privacy.check(prefix + "v" * (150 * 1024))


def test_many_attached_user_options_do_not_rescan_the_line_or_hide_a_later_login(marker):
    prefix = '"-u' * 16_000
    started = time.thread_time()
    assert not prompt_privacy.sensitive_entry(prefix)
    assert prompt_privacy.sensitive_entry(prefix + '"--user example:' + marker)
    assert time.thread_time() - started < 2


def test_long_pastes_are_fully_checked_without_retrying_every_possible_url_start():
    # Measure this thread only. Other tests and process startup do not count against the bound.
    started = time.thread_time()
    for prefix in ("a1+" * 18_000 + "://host/@ref", "a:" * 12_000 + "@other(host)", "!" * 30_000 + "@other(host)"):
        assert not prompt_privacy.sensitive_entry(prefix)
        assert prompt_privacy.sensitive_entry(prefix + " db:synthetic@tcp(local)")
        assert prompt_privacy.sensitive_entry(prefix + " postgres://a:synthetic@host")
    assert time.thread_time() - started < 2


@pytest.mark.parametrize("text", [
    "onde a senha é validada?", "como a chave é apagada?", "onde o token é armazenado?",
    "explique como a senha é lida", "como a chave de API é usada?", "Como validar se o CPF é válido?",
    "como a senha é armazenada no banco?", "onde o endereço é verificado pelo sistema?",
    "tell me how the password is stored", "what if the auth token is invalid?", "which token is valid?",
    "if the password is valid, what happens?", "where the password is verified in this project",
    "por que o token é obrigatório?", "how is the password stored?", "How do I reset my password?",
    'Veja a pasta "pasta/total@abril.py".', "senha=<redacted>.", "token: '<redacted>'?",
    "Como trocar uma senha?", "Onde validar a chave de API?", "O que é um token?",
    "Which function sets the cookie?", "Como usar auth no login?", "How do I use a password manager?",
    "Corrija forgotPassword() em src/auth.py", 'Compare "src/total@abril.py" e total.py.',
    "/budget tokens how many tokens?", "max_tokens=12345", "--budget-tokens 32000",
    "Como configurar password=<redacted>?", "O que quer dizer CPF?", "/private", "/privado",
    "/read src/shop.py:9223372036854775808", "0.0018749999999999997", "/search callers:soma@a.py", "senha e token são iguais?", "Authorization: Bearer <redacted>",
    "How can I use Bearer tokens?", "minha senha é <redacted>?",
    "Compare secret codes in the documentation.", "NIT: use uma variável local.", "email: str", "username: str",
    "token de sessão: <redacted>", "curl -uUser:<redacted>", "npm config set registry https://example.invalid",
    "docker run -p 8080:80 image", "How does docker login --password-stdin work?", "docker login -p",
    "docker login -p <redacted>", "docker login --help && docker run -p 1234:80 demo", "az login --help",
    "psql -p 5432", "mysql -h host -P3306", "mysql -u dev -p banco", "mysql -p<redacted> demo",
    "mysql -p --host db", "redis-cli -p 6379", "redis-cli -a <redacted> -p 6379", "docker login\napp -p 80",
    "setx PATH novo", "setx ANACONDA_LANG en", "aws configure set region us-east-1",
    "Como usar o cmdlet ConvertTo-SecureString?", "session.id", "api.key=<redacted>",
    "Compare token budgets", "API key management", "How is the token generated?",
    'echo "<redacted>" | docker login --password-stdin', 'echo "$TOKEN" | docker login --password-stdin',
    'echo "$TOKEN" | docker login --password-stdin\necho "$TOKEN" | podman login --password-stdin',
    "Set-Secret\t-Name\ttest\t-Secret\t<redacted>",
    "printf '%s' <redacted> | podman login --password-stdin", "cat path | docker login --password-stdin",
    r"net use S: \\site\rel /user:alice /persistent:yes", r"net use \\site\rel * /user:user",
    "ConvertTo-SecureString -String $env:SECRET -AsPlainText -Force",
    "docker login -p?", "Como usar `docker login -p`?", 'What is "mysql -p" used for?',
    '["docker", "run", "-p", "8000:80"]', '["docker", "login", "-p", "<redacted>"]',
    "Quais comandos ficam no histórico?", "/privacy --from-line=777", "Como atualizar de 1.4.0 para 1.5.0?",
])
def test_talking_about_sensitive_data_is_still_allowed(text):
    prompt_privacy.check(text)


@pytest.mark.parametrize("prefix", [
    "", "/ask ", "/perguntar ", "/implement ", "/create exemplo ", "/budget preview ", "/search ",
    "/checkpoint objective ", "/read ", "/decision test UNDER_REVIEW ", "/help ", "/repo ",
])
def test_no_dispatch_history_retry_or_file(prefix, tmp_path, marker, monkeypatch, capsys):
    state = terminal.Session(data_dir=tmp_path, repo=tmp_path)
    dispatch = Mock(side_effect=AssertionError("a blocked line must never run"))
    monkeypatch.setattr(state, "_execute", dispatch)
    line = prefix + "token=" + marker
    history = CommandHistory()
    history.append_string(line)
    assert not history.bring_back(line)
    assert not history.get_strings()
    with pytest.raises(ValueError, match="segredo") as error:
        state.execute(line)
    dispatch.assert_not_called()
    assert state.failed_line == state.last_answer == ""
    assert not state.chat.history and not state.chat._meant and not state.transcript
    terminal_dispatch._codex_login_ready(state)
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err + str(error.value)
    assert not list(tmp_path.iterdir())


def test_old_retry_and_clear_do_not_disclose_previous_input(tmp_path, marker, capsys):
    state = terminal.Session(data_dir=tmp_path, repo=tmp_path)
    state.failed_line = "DB_PASSWORD=" + marker
    terminal_dispatch._codex_login_ready(state)
    with pytest.raises(ValueError, match="segredo"):
        state.execute("try again")
    assert not state.failed_line and marker not in capsys.readouterr().out
    state.failed_line = "normal question"
    state.chat._meant["normal question"] = "other spelling"
    state.execute("/clear")
    assert not state.failed_line and not state.chat._meant


@pytest.mark.parametrize("args", [
    ["--prompt", "password={}"], ["--prompt=token={}"], ["ask", "minha senha", "é", "{}"],
    ["--authorized", "implement", "token={}"],
    ["--transition", "finding", "--to", "UNDER_REVIEW", "--note", "senha={}"],
    ["private", "token={}"], ["--format", "json", "email={}@example.invalid"],
])
def test_cli_stops_before_argument_errors_or_any_client(args, tmp_path, marker, client, capsys):
    payload = Mock()
    assert cli.main([*(arg.format(marker) for arg in args), "--ledger-dir", str(tmp_path)], on_json=payload) == 1
    output = capsys.readouterr()
    assert not output.out and prompt_privacy.BLOCKED in output.err and marker not in output.err
    assert not list(tmp_path.iterdir())
    client.assert_not_called()
    payload.assert_not_called()


@pytest.mark.parametrize("option", ["--provider", "--budget-tokens", "--format", "--unknown"])
@pytest.mark.parametrize("template", ["CPF\t{}", "nome completo\t{}", "token\t{}"])
@pytest.mark.parametrize("inline", [True, False])
def test_a_pasted_cell_cannot_be_echoed_in_argument_errors(option, template, inline, marker, tmp_path, client, capsys):
    field = template.format(marker)
    args = [option + "=" + field] if inline else [option, field]
    try:
        # An unknown option containing a space can also be parsed as a positional question.
        assert cli.main(["--ledger-dir", str(tmp_path), *args]) == 1
    except SystemExit as error:
        assert error.code == 2
    output = capsys.readouterr()
    assert output.err and marker not in output.out + output.err
    assert not list(tmp_path.iterdir())
    client.assert_not_called()


@pytest.mark.parametrize("option", ["--unknown", "--provider", "--budget-tokens"])
def test_parse_errors_never_echo_values(option, marker, client, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([option + "=token=" + marker])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err
    client.assert_not_called()


@pytest.mark.parametrize("args", [
    ["private", "--{}"], ["--authorized", "/privado", "--provider", "{}"], ["--provider={}", "private"],
    [r"C:\Program Files\Git\private", "--{}"], ["/prívado", "--{}"], ["private", "--auth={}"],
    ["PRIVADO", "--budget-tokens={}"], ["--format", "json", "private", "--bad={}"],
    ["ask", "senha=", "--{}"], ["--prompt", "api_key:", "--{}"],
    ["ask", "[private]", "--{}", "[/private]"], ["--unknown={}", "ask", "Bearer", "{}"],
])
def test_parse_errors_cannot_echo_a_value_separated_from_its_label(args, marker, tmp_path, client, capsys, monkeypatch):
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", r"C:\Program Files\Git")
    with pytest.raises(SystemExit) as error:
        cli.main(["--ledger-dir", str(tmp_path), *(arg.format(marker) for arg in args)])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert marker not in output.out + output.err + str(error.value)
    assert not output.out and output.err and not list(tmp_path.iterdir())
    client.assert_not_called()


@pytest.mark.parametrize("outcome", ["reply", "model", "failure", "interrupt"])
def test_receipts_only_keep_typed_measurements_from_the_adapter(tmp_path, marker, monkeypatch, outcome):
    secret = "senha=" + marker
    usage = {"input_tokens": 11, "output_tokens": secret, "cached_input_tokens": False, "comment": marker}

    def client(*args, execution, **kwargs):
        execution.update(provider_calls=1, diagnostic=marker, elapsed_ms=22, usage_source=secret,
                         hook_events={"hook_started": 1, "other": marker}, reported_model=None)
        if outcome != "reply":
            execution["reported_model"] = secret
        if outcome in ("failure", "interrupt"):
            error = KeyboardInterrupt() if outcome == "interrupt" else review.ProviderError("network_error", "offline")
            error.execution, error.usage = execution, usage
            raise error
        return "Resumo.", usage

    monkeypatch.setattr(providers.codex, "complete", client)
    chat = Conversation()

    def submit():
        return chat.ask("Como funciona?", ChatSettings(), confirm=lambda _: True, data_dir=tmp_path)

    if outcome == "reply":
        result = submit()
        assert marker not in json.dumps(result) and result["provider_usage"] == {"input_tokens": 11}
    else:
        with pytest.raises(KeyboardInterrupt if outcome == "interrupt" else review.ProviderError):
            submit()
        assert not chat.history
    absent(tmp_path, marker)
    attempt, = cli.recent_attempts(tmp_path)
    execution = attempt["provider_execution"]
    assert execution["provider_calls"] == 1 and execution["elapsed_ms"] == 22
    assert execution["usage"] == {"input_tokens": 11}
    assert execution["hook_events"] == {"hook_started": 1} and execution["reported_model"] is None


def test_preview_chat_and_direct_wire_stop_before_binding_or_receipt(tmp_path, marker, client):
    settings = ChatSettings()
    source, consent, counter = Mock(), Mock(), Mock()
    chat = Conversation()
    text = "o meu CPF: " + marker
    with pytest.raises(ValueError, match="segredo"):
        chat.preview(text, settings, source, count_tokens=counter)
    with pytest.raises(ValueError, match="segredo"):
        chat.ask(text, settings, source, confirm=consent, data_dir=tmp_path)
    source.revision.assert_not_called()
    consent.assert_not_called()
    counter.assert_not_called()
    assert chat == Conversation()
    for role in ("user", "assistant", "history_excerpts"):
        prompt = Prompt(settings.instructions, None, [{"role": role, "content": text}])
        with pytest.raises(ValueError, match="segredo"):
            prompt.submit(settings, authorized=True, data_dir=tmp_path)
        prompt.size()
        prompt.messages[0]["content"] = "ok"
        with pytest.raises(ValueError):
            prompt.submit(settings, authorized=True, data_dir=tmp_path)
    client.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("field", ["role", "metadata", "extra_key", "no_content", "malformed"])
def test_unchecked_message_fields_stop_before_a_receipt_or_the_client(field, marker, client, tmp_path):
    settings = ChatSettings()
    message = {"role": "user", "content": "Question"}
    value = "token=" + marker
    if field == "no_content":
        message = {"role": "user", "other": value}
    elif field == "malformed":
        message = [value]
    elif field == "extra_key":
        message[value] = ""
    else:
        message[field] = value
    prompt = Prompt(settings.instructions, None, [message])
    with pytest.raises(prompt_privacy.SensitivePrompt) as caught:
        prompt.submit(settings, authorized=True, data_dir=tmp_path)
    assert marker not in str(caught.value)
    client.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_diagnostics_never_include_the_text_of_a_constructed_prompt(marker):
    assert marker not in repr(Prompt(marker, None, [{"role": "user", "content": "senha=" + marker}]))


def test_direct_settings_cannot_record_a_credential_in_the_model_id(marker):
    with pytest.raises(ValueError) as caught:
        ChatSettings(model="token:" + marker)
    assert marker not in str(caught.value)


@pytest.mark.parametrize("what", ["", "1", "chat", "chat notes.md", "saving.md", "apply"])
def test_preloaded_text_cannot_be_exported_or_applied(what, tmp_path, marker, monkeypatch, capsys):
    from anaconda_harness import apply_answer, clipboard, terminal_chat

    copy, save = Mock(), Mock()
    monkeypatch.setattr(clipboard, "copy", copy)
    monkeypatch.setattr(terminal_chat, "_save", save)
    text = "senha=" + marker
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path,
                             last_answer=text + "\n~~~python\nprint(1)\n~~~")
    state.transcript.append((text, "ok", "local"))
    with pytest.raises(prompt_privacy.SensitivePrompt):
        if what == "apply":
            apply_answer.plan(state)
        else:
            terminal_chat.copy_answer(state, what)
    copy.assert_not_called()
    save.assert_not_called()
    output = capsys.readouterr()
    assert marker not in output.out + output.err
    absent(tmp_path, marker)


def test_check_before_compaction_and_before_writing_human_notes(tmp_path, marker):
    text = "Bearer " + marker
    with pytest.raises(ValueError, match="privacy"):
        chat_history.compact([("p" * 240 + " " + text + " q" * 150, "ok")], (), keep=0, max_pairs=5)
    with pytest.raises(ValueError, match="sensíveis"):
        session_state.checkpoint(tmp_path, tmp_path, ".", "model", 32000, objective=text)
    with pytest.raises(ValueError, match="segredo"):
        workflow.transition(tmp_path, "local", "UNDER_REVIEW", text)
    with pytest.raises(ValueError, match="sensitive"):
        investigations.create(tmp_path, tmp_path, ".", authorized=True, hypothesis=text, contract="local")
    with pytest.raises(ValueError, match="segredo"):
        implementation.prepare(tmp_path, ".", tmp_path, text)
    with pytest.raises(ValueError, match="privacidade"):
        patch_prompt.build_request(text, {"src/a.py": "a = 1\n"}, {}, "", True)
    with pytest.raises(ValueError, match="privacidade"):
        review.submission_prompt({"src/a.py": "a = 1\n"}, case_focus={"hypothesis": text})
    assert not list(tmp_path.iterdir())


def test_withholding_an_answer_keeps_warnings_visible(tmp_path, marker, monkeypatch, capsys, client):
    state = terminal.Session(data_dir=tmp_path, repo=tmp_path)
    result = {"answer": "token=" + marker,
              "provider_execution": {"evaluation_status": "inconclusive", "receipt_error": "offline"}}
    monkeypatch.setattr(state.chat, "ask", lambda *args, **kwargs: result)
    state.ask("Any update?")
    shown = capsys.readouterr().out
    assert marker not in shown and "Could not verify the model" in shown and "offline" in shown
    assert not state.last_answer and not state.transcript


def test_late_rejection_also_discards_the_original_line(tmp_path, monkeypatch):
    state = terminal.Session(data_dir=tmp_path, repo=tmp_path)
    monkeypatch.setattr(state, "_execute", Mock(side_effect=prompt_privacy.SensitivePrompt()))
    with pytest.raises(prompt_privacy.SensitivePrompt):
        state.execute("plain input")
    assert not state.failed_line


@pytest.mark.parametrize("lang, hint", [("pt", "dados sensíveis"), ("en", "sensitive data")])
@pytest.mark.parametrize("structured", [True, False])
def test_sensitive_provider_diagnostics_do_not_reach_cli_logs(lang, hint, structured, tmp_path, marker, client, capsys):
    from anaconda_harness import i18n

    payload = Mock() if structured else None
    with i18n.using(lang):
        client.side_effect = review.ProviderError("network_error", "Request failed: senha=" + marker)
        code = cli.main(["--prompt", "What changed?", "--authorized", "--ledger-dir", str(tmp_path)], on_json=payload)
    captured = capsys.readouterr()
    assert client.called and code == 1 and hint in captured.err.lower()
    assert marker not in captured.out + captured.err + str(client.side_effect)
    if structured:
        payload.assert_not_called()
    absent(tmp_path, marker)


def test_sensitive_reply_is_not_displayed_copied_reused_or_exposed_as_json(tmp_path, marker, client, capsys):
    client.return_value = ("minha senha é " + marker, None)
    state = terminal.Session(data_dir=tmp_path, repo=tmp_path, last_answer="old")
    state.ask("Explique o erro")
    assert not state.last_answer and not state.transcript and not state.chat.history
    output = capsys.readouterr()
    assert "sensitive" in output.out and marker not in output.out + output.err
    with pytest.raises(ValueError, match="no answer"):
        state.execute("/copy")
    results = []
    assert cli.main(["--prompt", "Explique o erro", "--ledger-dir", str(tmp_path), "--format", "json"], on_json=results.append) == 0
    assert results[0]["answer_withheld"] and marker not in json.dumps(results)
    client.return_value = ("ok", None)
    state.ask("Continue")
    assert marker not in client.call_args.args[0]
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err
    assert any(path.is_file() for path in tmp_path.rglob("*"))
    absent(tmp_path, marker)
