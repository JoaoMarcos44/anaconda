"""Credential checks follow the languages and token formats that can reach a provider."""
import json
import time

import pytest

from anaconda_harness.languages import _EXTENSION_LANGUAGES, _FILENAME_LANGUAGES, language_for
from anaconda_harness.privacy import privacy_flags

VALUE = "Zk4" + "tQ9wLx2"  # Synthetic. Joined here so scanners do not take the file for a leak.
BODY = "aB3dE5gH7jK9mN1pQ3rS5tU7vW9xY1zA3bC5dE7fG9hJ1kL3mN5pQ7rS9tU1vW3xY5z"
HEX = "0123456789abcdef" * 8


def rules(source: str, path: str = "app.py") -> set[str]:
    return {flag["rule"] for flag in privacy_flags({path: source + "\n"})}


@pytest.mark.parametrize("line", [
    "settings.get('api_key', '{}')", 'config("SECRET_KEY", default="{}")',
    "env('TOKEN', default='{}')", 'localStorage.setItem("access_token", "{}")',
    "sessionStorage.setItem('user_token','{}')", "params.set('access_token', '{}')",
    "headers.append('Authorization', '{}')", "put('password', '{}')", "prefs.get('PASSWORD', '{}')",
    "config.setProperty('DB_PASS','{}')", 'System.getProperty("db.password", "{}")',
    'Environment.SetEnvironmentVariable("API_TOKEN", "{}");', "cache.put('accessToken','{}')",
    "config.get('database', 'password', fallback='{}')", "config.get('smtp', 'senha', fallback='{}')",
    "settings.get(\n 'api_key',\n '{}')", "settings.get('api_key', 'a\"b{}')",
    "fetch('password', '{}')", "store('API_KEY', '{}')", "setenv('APP_SECRET', '{}', 1)",
    "TOKEN = os.getenv('KEY', '{}')", "apiKey = config.get('key', default='{}')",
    "credentials['token'] = config.get('other', '{}')", "value = os.getenv('DB_PASSWORD') or '{}'",
    "token = settings.get('TOKEN') or '{}'", "token = env.get('KEY') || '{}'", "token = ENV['KEY'] || '{}'",
    "token = process.env.API_KEY ?? '{}'", "token = key ?? '{}'", "TOKEN = value or '{}'",
    "credential = get_value() or '{}'", "value = config('app.token', fallback='{}')",
    """("app.py", 'os.getenv("DB_PASSWORD", "{}")')""", "api_key = fallback\tor\t'{}'",
])
def test_literal_options_and_defaults_are_private(line):
    source = line.format(VALUE)
    expected = source.count("\n", 0, source.index(VALUE)) + 1
    assert privacy_flags({"src/app.py": source}) == [
        {"path": "src/app.py", "line": expected, "rule": "sensitive_assignment"}]


@pytest.mark.parametrize("field", ["cpf", "CNPJ", "ssn", "passaporte", "chave_pix", "nome completo", "cvv"])
def test_configuration_fields_also_protect_personal_data_in_sources(field):
    assert rules(f"params.set('{field}', '{VALUE}')") == {"sensitive_assignment"}
    assert not rules(f"params.set('{field}', value)")


@pytest.mark.parametrize("line", [
    "settings.get('api_key')", "settings.get('api_key', None)", "env('TOKEN', default='')",
    "settings.get('api_key', os.getenv('API_KEY'))", "config.get('db', 'password', fallback=None)",
    'localStorage.setItem("access_token", token)', "headers.append('Authorization', build_token())",
    'System.getProperty("db.password", "$TOKEN")', "params.set('access_token', '<redacted>')",
    "TOKEN = os.getenv('NAME') or read_password()", "token = value or None", "key = value or 'normal'",
    'config.get("password_policy", "require-strong-pass-1")', 'log("password", "missing value")',
    'assertEqual("api_key", "changed")', 'fields = ("password", "name")', "os.getenv('DB_PASSWORD', 'dev')",
    "const token = process.env.API_KEY ?? getToken()", "credentials = cfg.get('names', [])",
    'db.query("password", "user_name")', 'print("token", "help with tokenizer")',
])
def test_references_and_unrelated_calls_are_not_stored_values(line):
    assert not rules(line)


@pytest.mark.parametrize("path, template", [
    ("run.sh", "# export DB_PASSWORD={}"), ("run.sh", "export KIND=prod DB_PASSWORD={}"),
    ("message.txt", "cmd = DB_PASSWORD={}"), ("readme.md", "cmd=token={}"),
    ("run.sh", "start; DB_PASSWORD={} ./deploy"), ("app.py", 'cmd = "DB_PASSWORD={} ./open"'),
    ("README.md", "DB_PASSWORD={}"), ("README.md", "Use `API_TOKEN={}` aqui"),
    ("deploy.yaml", "run: env access_token={} ./run"), ("worker.js", "// SENHA_DB={}"),
    ("container.js", "const cmd = ['docker', 'run', '-e', 'API_TOKEN={}']"),
    ("events.log", "DEBUG module=x token={} status=ok"), ("app.py", "# set DB_PASSWORD={}"),
    ("before.sh", "token=$TOKEN-{}"), ("setup.bat", 'set "API_KEY=%PREFIX%-{}"'),
    ("worker.ps1", "$env:API_KEY=$env:API_KEY-{}"), ("job.py", "# env API_TOKEN=$env:KEY-{}"),
    ("set.cmd", "set DB_PASSWORD=!FORMAT!-{}"), ("setup.bat", "set API_TOKEN=!{}"),
    (".env", "SECRET=$ENV-{}"), ("app.py", '# export DB_PASSWORD=${{FALLBACK:-{}}}'),
    ("cli.sh", ': "${{DB_PASSWORD:={}}}"'), ("settings.sh", "use ${{API_TOKEN:-{}}}"),
    ("deploy.yml", 'data: ${{MY_PASSWORD:-{}}}'), ("entry.sh", 'SECRET="${{MY_VALUE:-{}}}"'),
])
def test_command_fragments_and_environment_defaults_do_not_expose_secrets(path, template):
    source = template.format(VALUE)
    assert privacy_flags({path: "# note\r\n" + source}) == [
        {"path": path, "line": 2, "rule": "sensitive_assignment"}]


@pytest.mark.parametrize("path, template", [
    ("run.sh", "# export MODE=prod DB_PASSWORD={}"), ("deploy.yml", "run: TOKEN={} deploy"),
    ("tool.ps1", "$env:DB_PASSWORD={}"), ("run.py", 'cmd = "API_KEY={} ./run"'),
    ("README.md", "Use `API_TOKEN={}` aqui"), ("app.js", "// SENHA_DB={}"),
    ("test.py", "# docker run -e API_TOKEN={} db"), ("receipt.log", "debug secret={} ok"),
])
def test_command_values_need_not_contain_digits(path, template):
    assert rules(template.format("BrisaPlaneta"), path) == {"sensitive_assignment"}
    assert not rules(template.format("$TOKEN"), path)


@pytest.mark.parametrize("path, template", [
    ("run.sh", "DB_PASSWORD={}"), ("run.cmd", 'set "DB_PASSWORD={}"'),
    ("app.py", "# env DB_PASSWORD={} deploy"), ("deploy.yaml", "DB_PASSWORD: {}"),
    ("deploy.yaml", 'run: DB_PASSWORD="{}" deploy'),
])
@pytest.mark.parametrize("reference", [
    "${CURRENT:-$TOKEN}", "${DB_PASSWORD:-}", "${CURRENT:=${OTHER}}", "${{ secrets.API_KEY }}",
])
def test_environment_expansion_does_not_hide_a_literal_suffix(path, template, reference):
    assert not rules(template.format(reference), path)
    assert rules(template.format(reference + "-" + VALUE), path) == {"sensitive_assignment"}


@pytest.mark.parametrize("line", [
    "# export DB_PASSWORD=$PASSWORD", "export MODE=prod DB_PASSWORD=${DB_PASSWORD}",
    "start; DB_PASSWORD=$env:DB_PASSWORD ./deploy", 'cmd = "DB_PASSWORD=${DB_KEY} ./open"',
    "run: env access_token=${{ secrets.ACCESS_TOKEN }} ./run", "// SENHA_DB=<redacted>",
    "set DB_PASSWORD=!MY_SECRET!", "set DB_PASSWORD=%DB_KEY%", "set DB_PASSWORD=%1",
    'token=os.getenv("TOKEN_12345678")', "token = tokenizer.v2.next()", "password = secret_provider()",
    "if token==USER_TOKEN_12345:", "call(token=token, value=12345678)", "token = user.v2.token",
    "cmd = ['docker', 'run', '-e', 'API_TOKEN=$TOKEN']", "# env API_TOKEN=$(get_token)",
    'show "${DB_PASSWORD:-$OTHER}"', "API_KEY=${KEY:-<redacted>}", "token=${TOKEN:-}",
    'API_KEY="${CURRENT:-${NEXT}}"', 'API_KEY="${CURRENT:-$TOKEN}"',
    "use ${API_TOKEN:0:12}", "token = os.environ['TOKEN']", "DEBUG token=<redacted> id=12345678",
    "set DB_PASSWORD=********", "anotação sobre SENHA_DB=... e LOG_ID=14738290",
])
def test_commands_in_text_can_reference_variables_and_placeholders(line):
    assert not rules(line)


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


@pytest.mark.parametrize("path, command", [
    ("deploy.sh", "docker login -u dev -p {}"),
    ("build.ps1", 'az.cmd login -u demo -p "{}"'),
    ("build.ps1", "Set-Secret -Name demo -Secret '{}'"),
    ("config.cmd", 'net use Z: \\\\server\\share /user:demo {}'),
    ("actions.yml", 'run: printf "%s" "{}" | podman login --password-stdin'),
    ("README.md", "redis-cli -h dev -a{}"),
    ("run.py", 'run(["sshpass", "-p", "{}", "ssh", "dev"])'),
    ("deploy.json", '["docker", "login", "-p", "{}"]'),
    ("ci.yaml", "run: mysql -P3306 -u demo -p{} db"),
    ("demo.py", 'cmd = "curl --user demo:{}"'),
    ("README.md", "tool --api-key '{}'"),
    ("run.sh", "tool --token={}"),
    ("deploy.ps1", 'setx DB_PASSWORD "{}"'),
    ("deploy.sh", 'aws configure set default.aws_access_key_id "{}"'),
    ("db.py", 'query = "CREATE USER demo IDENTIFIED BY \'{}\'"'),
    ("config.py", 'client.api.key = "{}"'),
])
def test_literal_command_values_are_private_even_outside_shell_files(path, command):
    line = command.format(VALUE)
    assert privacy_flags({path: "\r\n" + line}) == [
        {"path": path, "line": 2, "rule": "sensitive_assignment"}]


@pytest.mark.parametrize("line", [
    'docker login -u demo -p "$PASSWORD"', 'echo "$PASS" | docker login --password-stdin',
    'curl -u "demo:$PASS"', 'curl --user demo:${TOKEN}', "psql -p 5432", "mysql -P3306",
    "mysql -p banco", "docker run -p 8090:80 demo", "redis-cli -p 6379", "sshpass -p <redacted>",
    'az login -p $env:PASSWORD', "tool --password %PASSWORD%", "setx TOKEN !TOKEN!",
    'run(["docker", "login", "-p", password])', 'run(["tool", "--token", os.getenv("TOKEN")])',
    'parser.add_argument("--token", required=True)', 'client.api.key = os.getenv("API_KEY")',
    'session.id = user.id', "if session.id == data.id:", 'session.id = make_id()',
])
def test_command_references_and_non_password_options_are_safe(line):
    assert rules(line) == set()


@pytest.mark.parametrize("line", [
    'docker login -p "{}"', 'curl -u "demo:{}"', 'header.session.key: "{}"', 'aws configure set aws_secret_access_key "{}"'
])
@pytest.mark.parametrize("form", ["message", "args"])
def test_json_commands_distinguish_values_masks_and_escaped_variables(line, form):
    def flags_for(value):
        command = line.format(value)
        text = json.dumps({form: command if form == "message" else command.split()})
        return rules(text, "logs.json")

    assert flags_for(VALUE) == {"sensitive_assignment"}
    assert not flags_for("<redacted>")
    assert not flags_for("$TOKEN")
    assert flags_for("$TOKEN" + "-" + VALUE) == {"sensitive_assignment"}


def test_flags_do_not_turn_code_and_help_examples_into_logins():
    assert not rules('pattern = r"(-u|--(?:proxy-)?user)"')
    assert not rules('# "--auth" -> "--authorized"')
    assert not rules('argv = ["--auth", "/ajuda"]')
    assert not rules('# use an env secret\nNAME = "sample"')
    assert rules('curl -u "name|group:' + VALUE + '"') == {"sensitive_assignment"}


@pytest.mark.parametrize("continuation", ["\\\n", "^\r\n", "\x60\n"])
def test_report_points_to_the_option_value_after_a_continuation(continuation):
    source = f"# build\n  docker login {continuation}    -u demo -p {VALUE}\n"
    assert privacy_flags({"run.sh": source}) == [
        {"path": "run.sh", "line": 3, "rule": "sensitive_assignment"}]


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
