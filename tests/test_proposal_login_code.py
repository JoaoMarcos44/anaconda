"""A proposal can write the messages, the names and the tests of a sign-in screen. Since 26/12 each of them refused the whole answer."""
from __future__ import annotations

import pytest

from anaconda_harness import patch_prompt, privacy, prompt_privacy
from tests.test_implementation import console, environment as environment, response, unique_patch

SECRET = "R8" + "2e44cA71b9"
WORD = "caixa" + "azul"


def refused(path, line):
    return patch_prompt.sensitive_diff(f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-x = 0\n+{line}\n")


@pytest.mark.parametrize("line", [
    'errors["password"] = "Password is required"', 'errors.password = "Senha inválida";', '{ password: "Informe a sua senha" }', 'password: "Forgot your password?",',
    'label_password = "Senha"', 'AUTH_HEADER = "Authorization"', 'SESSION_COOKIE = "session_id"', 'TOKEN_PARAM = "access_token"', 'pin = input("PIN: ")', 'senha = getpass("Senha: ")',
    "const pin = prompt('PIN: ');", 'print("Password: ", end="")', "started = 1735300000000", "LIMIT = 1000000000000", "LARGEST = 9223372036854775806",
    'token_url = "https://api.example.com/oauth/token"', 'password = Column(String(128), nullable=False)', 'const [password, setPassword] = useState("");',
])
@pytest.mark.parametrize("path", ["app.py", "web/login.ts"])
def test_the_code_of_a_sign_in_screen_can_be_proposed(path, line):
    assert not refused(path, line)


@pytest.mark.parametrize("line", [
    'errors["password"] = "{S}"', 'errors.password = "{W}";', '{{ password: "{W}" }}', 'label_password = "{S}"', 'AUTH_HEADER = "Bearer {S}"', 'AUTH_HEADER = "{S}"', 'SESSION_COOKIE = "{S}"',
    'pin = "PIN: {W}"', "senha: '{W}'", "card = 4111111111111111", "company = 11222333000181", "cpf = 52998224725",
    'nome_completo = "José Silva"', 'nome_completo = "Ana Pessoa"', 'phone = "+55 11 99999-9999"', 'password = "secret"', 'login("ana", password="wrong")', 'SECRET_KEY = "{S}"',
])
@pytest.mark.parametrize("path", ["app.py", "web/login.ts"])
def test_a_value_in_the_same_code_is_still_refused(path, line):
    assert refused(path, line.format(S=SECRET, W=WORD))


INVENTED = ['login("ana", password="wrong")', 'client.post("/login", json={"password": "secret"})', 'user = User(password="password123")', 'token = "abc"', "headers['Cookie'] = 'user=ana'"]


@pytest.mark.parametrize("path", ["tests/test_login.py", "src/login.test.ts", "login_test.go"])
@pytest.mark.parametrize("line", INVENTED)
def test_an_invented_password_can_be_in_a_proposed_test(path, line):
    assert not refused(path, line)


@pytest.mark.parametrize("path, line", [
    *(("app.py", line) for line in INVENTED[:3]), ("tests/test_login.py", f'login("ana", password="{SECRET}")'), ("tests/test_login.py", f"# password: {WORD}"),
    ("tests/test_login.py", "card = 4111111111111111"), ("tests/test_login.py", f"curl -u ana:{SECRET} https://host"),
])
def test_the_same_password_in_a_program_and_a_real_one_in_a_test_are_refused(path, line):
    assert refused(path, line)


def test_a_test_next_to_a_program_does_not_lend_it_the_exception():
    test, program = (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-x = 0\n+login(password=\"wrong\")\n" for path in ("tests/test_a.py", "a.py"))
    assert not patch_prompt.sensitive_diff(test + test.replace("test_a", "test_b"))
    assert patch_prompt.sensitive_diff(test + program) and patch_prompt.sensitive_diff(program + test)
    moved = 'diff --git a/tests/test_a.py b/a.py\nsimilarity index 90%\nrename from tests/test_a.py\nrename to a.py\n--- a/tests/test_a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 0\n+login(password="wrong")\n'
    assert patch_prompt.sensitive_diff(moved)


@pytest.mark.parametrize("line", [
    'print("Password: ", end="")', 'print("Password: ", end="", flush=True)', "print('Senha:', end=' ')", 'printf("Password: "); scanf("%s", typed);',
    '{ label: "Password: ", type: "text" }', 'x = [{"label": "Password: "}, {"a": "b"}]', "print(f'Token: ', file=out, end='')",
])
@pytest.mark.parametrize("path", ["app.py", "main.c", "web/login.ts"])
def test_the_quote_that_ends_a_label_starts_no_value(path, line):
    # The value of `Password:` was taken to be `, end=`, and the whole file was hidden.
    assert not privacy.privacy_flags({path: line}) and not refused(path, line)


@pytest.mark.parametrize("line", [
    'print("Password: "); password = "{S}"', '{{"label": "Password: ", "value": "{S}"}}', '{{name: "password: ", value: "{S}"}}', "{{ label: 'Senha: ', name: 'pw', password: '{S}' }}",
    'print("password: ", "{S}")', 'print("Password: ", end=""); login(password="{S}")', 'password: ",{S}"', '{{"a": "b", password: ");{S}"}}', 'k="a" password=")){S}"', 'password = ", end="',
    "// don't use password: ',{S}'",
])
@pytest.mark.parametrize("path", ["app.py", "main.c", "web/login.ts"])
def test_a_value_after_a_label_is_still_seen(path, line):
    assert privacy.privacy_flags({path: line.format(S=SECRET)}) and refused(path, line.format(S=SECRET))


def test_the_chat_keeps_its_own_rules():
    for text in ('password = "Password is required"', "1735300000000", 'login(password="wrong")'):
        assert prompt_privacy.sensitive(text)


def test_the_answer_with_a_message_and_a_test_is_validated(environment):
    repo, profile = environment
    diff = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,4 @@\n def soma(a, b):\n-    return a - b\n+    if a is None:\n"
            "+        raise ValueError({\"password\": \"Password is required\"})\n+    return a + b\n"
            "diff --git a/tests/test_nova.py b/tests/test_nova.py\nnew file mode 100644\n--- /dev/null\n+++ b/tests/test_nova.py\n"
            "@@ -0,0 +1,6 @@\n+from calc import soma\n+\n+\n+def test_nova():\n+    login = dict(password=\"secret\")\n+    assert login and soma(2, 3) == 5\n")
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"], text=response(diff))
    assert unique_patch(profile)["estado"] == "VALIDADO"
