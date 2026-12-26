"""Interface texts, addresses and names are not credentials, and a credential in any of the same places still is."""
import random
import string
import time

import pytest

from anaconda_harness import credential_text
from anaconda_harness.privacy import privacy_flags


def flagged(path, line):
    return bool(privacy_flags({path: line + "\n"}))


@pytest.mark.parametrize("path, line", [
    ("src/i18n/en.ts", '  password: "Enter your password",'), ("src/i18n/en.ts", '  forgotPassword: "Forgot your password?",'), ("a.dart", "'password': 'Password must have at least 8 characters',"),
    ("src/en.json", '{"password": "Password", "forgotPassword": "Forgot?"}'), ("src/pt.json", '{"senha": "Digite sua senha", "password": "Senha"}'), ("src/es.ts", 'password: "Contraseña",'),
    ("src/ru.ts", 'password: "Пароль:",'), ("src/zh.ts", 'doForgotPassword: "忘記密碼？",'), ("src/ar.properties", "currentPassword=كلمة المرور الحالية"), ("messages_es.properties", "password=Contrase\\u00F1a"),
    ("messages_en.properties", "login.password=Enter your password"), ("en.yaml", "password: Enter your password"), ("a.h", '#define ERR_INVALID_TOKEN "invalid token"'),
    ("a.py", 'ERROR_INVALID_TOKEN = "Invalid token"'), ("a.go", 'const errMissingToken = "missing bearer token"'), ("a.ts", 'invalidToken: "Your token has expired. Please sign in again.",'),
    ("a.ts", 'token: "https://api.example.com/v1/oauth/token",'), ("a.ts", "token: `${issuer}/services/oauth2/token`,"), ("a.ts", 'resetPassword: "/reset-password/:token",'), ("a.ts", 'forgotPassword: "forgot-password",'),
    ("a.ts", 'fetch(url, { credentials: "include" })'), ("a.ts", 'fetch(url, { credentials: "same-origin" })'), ("a.tsx", 'aria-label={text(shown ? "hidePassword" : "showPassword")}'), ("a.ts", "copyToken: 'didCopyApiToken'"),
    ("package.json", '{"dependencies": {"jsonwebtoken": "^9.0.2"}}'), ("a.py", 'token = "not in"'), ("a.py", 'log("%s token: \\"%s...\\"" % (a, b))'), ("a.js", 'sync_token: "*",'),
    ("tests/test_login.py", 'client.login(username="ana", password="password123")'), ("src/login.spec.ts", 'password: "swordfish",'),
])
def test_a_text_about_a_credential_is_not_one(path, line):
    assert not flagged(path, line)


@pytest.mark.parametrize("path, line", [
    ("app.py", 'password = "password123"'), ("app.py", 'password = "correct horse battery staple"'), ("app.py", 'password = "correct-horse-battery-staple"'), ("tests/test_a.py", 'password = "Tr0ub4dor&3"'),
    ("tests/test_a.py", 'api_key = "50fe39c839958dfad797000f33e2ec17"'), ("app.py", 'forgot_password = "Summer2024!"'), ("app.py", 'reset_token = "hunter"'), ("a.ts", 'token: "https://hooks.example.com/aB3dE5gH7jK9/LmN0pQ2rS4tU",'),
    ("a.ts", 'token: "https://ana:hunter2@example.com/oauth",'), ("a.json", '{"api_key": "synthetic-value"}'), ("a.properties", "db.password=hunter2"), ("a.yaml", "password: hunter2"), ("a.env", "API_TOKEN=abcdef123456"),
    ("a.py", 'SECRET_KEY = "my-app-secret-value"'), ("a.py", 'credentials = "ana:hunter2"'), ("a.py", 'access_token = "prodSecretToken"'), ("a.ts", 'createToken: "zxcvbnmasdf"'), ("a.ts", 'token: "https://example.com/oauth/token?key=abc123def",'),
])
def test_a_credential_is_still_one(path, line):
    assert flagged(path, line)


def test_random_credentials_never_pass():
    choose = random.Random(5)
    names = ("password", "DB_PASSWORD", "senha", "api_key", "token", "client_secret", "resetPassword", "createToken", "credentials")
    words = "summer winter dragon monkey master shadow football casa carro gato feliz natal".split()
    letters = string.ascii_letters + string.digits
    for _ in range(4_000):
        value = choose.choice((
            lambda: "".join(choose.choice(letters) for _ in range(choose.randint(12, 40))), lambda: "-".join(choose.choice(words) for _ in range(4)),
            lambda: choose.choice(words).title() + str(choose.randint(10, 9999)) + choose.choice("!@#&*"), lambda: choose.choice(words) + str(choose.randint(10, 9999)),
            lambda: " ".join(choose.choice(words) for _ in range(4)), lambda: f"https://hooks.example.com/{choose.getrandbits(96):x}/{choose.getrandbits(96):x}"))()
        name = choose.choice(names)
        for path, line in (("a.py", f'{name} = "{value}"'), ("a.ts", f'  {name}: "{value}",'), ("a.json", f'{{"{name}": "{value}"}}')):
            assert flagged(path, line), (path, line)


def test_a_long_or_odd_value_takes_no_time():
    started = time.perf_counter()
    for text in ("a " * 150, "a-" * 150, "/a.b" * 75, "{x}" * 100, "a''" * 100, "%s" * 150, "\\(a" * 100, "Aa" * 150, "é " * 150, "x" * 200_000, "\\u00e9" * 50):
        for name in ("resetPassword", "token", "credentials"):
            for end in ("", "!", "9", "\0"):
                assert credential_text.describes(name, text + end) in (True, False)
    assert time.perf_counter() - started < 2
