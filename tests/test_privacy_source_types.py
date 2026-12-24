"""Credential checks follow the languages and token formats that can reach a provider."""
import time

import pytest

from anaconda_harness.languages import _EXTENSION_LANGUAGES, _FILENAME_LANGUAGES, language_for
from anaconda_harness.privacy import privacy_flags

VALUE = "Zk4" + "tQ9wLx2"  # Synthetic. Joined here so scanners do not take the file for a leak.
BODY = "aB3dE5gH7jK9mN1pQ3rS5tU7vW9xY1zA3bC5dE7fG9hJ1kL3mN5pQ7rS9tU1vW3xY5z"
HEX = "0123456789abcdef" * 8


def rules(source: str, path: str = "app.py") -> set[str]:
    return {flag["rule"] for flag in privacy_flags({path: source + "\n"})}


@pytest.mark.parametrize("path, line", [
    ("Dockerfile", "ENV DB_PASSWORD={v}"), ("Dockerfile", "ENV DB_PASSWORD {v}"),
    ("Dockerfile", 'ENV MODE=prod API_TOKEN="{v}"'), ("infra/Containerfile", "ARG API_TOKEN={v}"),
    ("deploy.bat", "set DB_PASSWORD={v}"), ("deploy.cmd", '@set "DB_PASSWORD={v}"'), ("deploy.bat", "setx API_KEY {v}"),
    ("Makefile", "DB_PASSWORD={v}"), ("Makefile", "export API_TOKEN ?= {v}"), ("GNUmakefile", "API_KEY := {v}"),
    ("env.zsh", "DB_PASSWORD={v}"), ("env.zsh", "export API_TOKEN={v}"), ("env.fish", "set -gx DB_PASSWORD {v}"),
    ("Jenkinsfile", "withEnv(['DB_PASSWORD={v}']) {{"), ("build.gradle", 'storePassword "{v}"'),
    ("deploy.ps1", '$env:DB_PASSWORD = "{v}"'), ("run.sh", "tool --api-key={v} --verbose"),
    ("schema.sql", "CREATE USER app IDENTIFIED BY '{v}';"), ("schema.sql", "ALTER USER app WITH PASSWORD '{v}';"),
    ("main.go", 'password := "{v}"'), ("main.rs", 'let password: &str = "{v}";'),
    ("main.rs", 'const API_KEY: &\'static str = "{v}";'), ("app.rb", ":password => '{v}'"),
    ("app.php", "'password' => '{v}',"), ("form.vb", 'Dim password As String = "{v}"'),
    ("main.c", '#define API_TOKEN "{v}"'), ("User.cs", 'string Password {{ get; set; }} = "{v}";'),
    ("model.r", 'password <- "{v}"'), ("login.html", '<input value="{v}" type="password">'),
    ("app.py", 'os.environ["DB_PASSWORD"] = "{v}"'), ("app.py", 'os.getenv("DB_PASSWORD", "{v}")'),
    ("app.py", 'password = """{v}"""'), ("app.py", "consulta['texto'] = \"password = '{v}'\""),
])
def test_assignments_are_found_in_each_source_syntax(path, line):
    assert language_for(path) is not None, "the file has to be eligible for this check to matter"
    assert rules(line.format(v=VALUE), path) == {"sensitive_assignment"}


@pytest.mark.parametrize("path, line", [
    ("Dockerfile", "ENV DB_PASSWORD=$DB_PASSWORD"), ("Dockerfile", "ARG API_TOKEN"), ("Dockerfile", "ENV API_TOKEN="),
    ("Dockerfile", "RUN echo password"), ("deploy.bat", "set DB_PASSWORD=%1"), ("deploy.bat", "set DB_PASSWORD=!SENHA!"),
    ("Makefile", "DB_PASSWORD ?= $(shell pass show db)"), ("env.fish", "set -gx DB_PASSWORD $argv[1]"),
    ("run.sh", 'tool --token="$TOKEN" --password-stdin'), ("schema.sql", "password VARCHAR(64) NOT NULL,"),
    ("login.html", '<input type="password" value="" name="senha">'), ("main.go", "password := os.Getenv(name)"),
    ("app.py", 'os.getenv("DB_PASSWORD", "")'), ("app.py", 'monkeypatch.setenv("API_TOKEN", "testing")'),
    ("app.py", '{"api_key": "apiKey"}'), ("Job.java", 'return "Job[nome=" + nome + ", senha=" + senha + "]";'),
    ("app.py", 'def carregar(token: "Token") -> str:'), ("app.py", 'os.getenv("DB_PASSWORD", "...")'),
])
def test_references_and_declarations_stay_allowed(path, line):
    assert rules(line, path) == set()


@pytest.mark.parametrize("name", [
    "senha", "SENHA", "db_senha", "senha_banco", "SENHA_SMTP", "senhaDoBanco", "senha_admin", "chave_api", "chaveApi",
    "chave_secreta", "CHAVE_PRIVADA", "chave_de_acesso", "segredo", "credencial", "credenciais",
])
def test_portuguese_credential_names_are_sensitive(name):
    assert rules(f'{name} = "{VALUE}"') == {"sensitive_assignment"}
    assert rules(f"{name}: {VALUE}", "app.yaml") == {"sensitive_assignment"}
    assert rules(f'{name} = "sua-senha-aqui"') == set()
    assert rules(f"{name} = obter_valor()") == set()


@pytest.mark.parametrize("line", [
    'rotulos = {"senha": "Senha"}', 'rotulos = {"senha": "Digite sua senha"}', 'senha_minima = "oito"',
    'mensagem_senha_invalida = "Senha inválida."', 'chave_primaria = "id_usuario"', 'chave = "nome"',
    'resenha = obra.titulo',
])
def test_portuguese_interface_text_is_not_a_credential(line):
    assert rules(line) == set()


@pytest.mark.parametrize("token", [
    "AIza" + BODY[:35], "ya29." + BODY[:60], "eyJ" + BODY[:20] + ".eyJ" + BODY[:24] + "." + BODY[:43],
    "npm_" + BODY[:36], "pypi-" + "AgE" + BODY, "hf_" + BODY[:34], "SG." + BODY[:22] + "." + BODY[:43],
    "whsec_" + BODY[:32], "xapp-" + "1-A" + BODY[:40], "gldt-" + BODY[:20], "dop_v1_" + HEX[:64], "shpat_" + HEX[:32],
    "hvs." + BODY[:40], "dapi" + HEX[:32], "lin_api_" + BODY[:40], "ATATT3x" + BODY[:60],
    "AGE-SECRET-KEY-1" + BODY[:58].upper(), "APP_USR-" + "1234567890123456-010203-" + HEX[:32] + "-123456789",
    "https://hooks.slack.com/services/" + "T0ABCDEF1/B0ABCDEF2/" + BODY[:24],
    "https://discord.com/api/webhooks/" + "123456789012345678/" + BODY[:64], "1234567890" + ":AA" + BODY[:33],
])
def test_published_token_formats_are_recognized_in_any_file(token):
    for path in ("app.py", "README.md", "Dockerfile"):
        assert "recognized_token" in rules(f"# {token}", path)
    assert token not in str(privacy_flags({"app.py": f"# {token}\n"}))


@pytest.mark.parametrize("line", [
    'headers = {"Authorization": "Bearer ' + BODY[:40] + '"}', "curl -H 'Authorization: Basic " + BODY[:32] + "=='",
    "authorization: token " + BODY[:40],
])
def test_literal_authorization_headers_are_recognized(line):
    assert "recognized_token" in rules(line)


@pytest.mark.parametrize("line", [
    'headers = {"Authorization": f"Bearer {token}"}', "Authorization: Basic authentication is required",
    'curl -H "Authorization: Bearer $TOKEN"', 'h = {"Authorization": "Bearer <token>"}', "o prefixo AIza identifica a chave",
    "uuid = 'eyJ'", "shpat_ e npm_ são prefixos",
])
def test_authorization_text_without_a_credential_stays_allowed(line):
    assert rules(line) == set()


def test_every_eligible_language_flags_a_quoted_password():
    names = [f"arquivo{extension}" for extension in _EXTENSION_LANGUAGES] + list(_FILENAME_LANGUAGES)
    missed = [name for name in names if not rules(f'password = "{VALUE}"', name)]
    assert missed == []


@pytest.mark.parametrize("path", ["app.py", "Dockerfile", "deploy.bat", "Makefile", "env.fish", "build.gradle", "schema.sql"])
def test_adversarial_lines_finish_within_the_capture_budget(path):
    started = time.perf_counter()
    for seed in ("password", "password='", "password: &a", "a]=", 'a="', "<input type=password ", "eyJaaaaaaaa.eyJ",
                 "getenv('password','", "set password ", "user a password ", "senha de ", "ENV password=", "$env:"):
        privacy_flags({path: seed * (48_000 // len(seed))})
    assert time.perf_counter() - started < 5
