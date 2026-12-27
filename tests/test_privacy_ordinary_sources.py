"""Comments and code that talk about a credential do not supply one. The line next to each of them does."""
from __future__ import annotations

import pytest

from anaconda_harness import patch_prompt, privacy
from anaconda_harness.chat_context import ChatSettings, GitScope
from anaconda_harness.conversation import Conversation
from anaconda_harness.experiment_data import fixture_repository

SECRET = "R8" + "2e44cA71b9"
WORD = "caixa" + "azul"


def flagged(path, text):
    return privacy.privacy_flags({path: text}) != []


def refused(path, text):
    lines = text.split("\n")
    return patch_prompt.sensitive_diff(f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
                                       + "".join(f"+{line}\n" for line in lines))


# The sentences are of the kinds found in Flask, Gin, Django, Gson, Newtonsoft.Json, Alamofire and ripgrep.
SENTENCES = [
    "If the token is valid, continue", "If a secret key is set, the session can be signed", "the next token is not the beginning of an array.",
    "The user credentials was found, set the id of the user", "Check that the current password is correct", "Check if the given password is correct.",
    "the token is missing because of a cookie", "only in cases where the secret is already getting", "If the secret was originally",
    "The runtime type of the token is determined", "the next token is null.", "This token is a number, so read it as text", "the token is neither a number nor a string.",
    "the generated password is exactly 12 characters", "The credential was last updated by the server", "the token is stored as base64",
    "The bearer token is attached per-request, not here", "the password is not ``None``, encrypt the key", "The API key was created", "an invalid token is not an error",
    "if the password is >= 28 characters", "the token is valid for 60 minutes, as in RFC 7519", "the private key is extractable.",
    "no cached token -> from the provider again", "the token is expired - must refresh.",
    "Se o token é inválido, peça outro", "A senha é obrigatória.", "A senha era verificada no servidor", "o token foi criado, a senha é lida do cofre",
]
OPENINGS = [("app.py", "# "), ("app.py", '    """'), ("main.ts", "// "), ("A.java", "   * "), ("A.cs", "/// "), ("m.go", "// "), ("job.sh", "# "), ("q.sql", "-- "), ("guide.md", "")]


@pytest.mark.parametrize("path, opening", OPENINGS)
@pytest.mark.parametrize("sentence", SENTENCES)
def test_a_sentence_about_a_credential_is_sent(path, opening, sentence):
    assert not flagged(path, opening + sentence)
    assert not refused(path, opening + sentence)


@pytest.mark.parametrize("path, opening", OPENINGS)
@pytest.mark.parametrize("sentence", [
    "the token is {S}", "the token is not {S}", "the password is {W}", "the password is {W} for the database", "the password is always {W}", "the password is the {W}",
    "the password is set to {W}", "the password was changed to {W} yesterday", "the token is stored as {S}", "the password is as follows: {W}", "the token is valid: {S}",
    "my password is correct horse battery", "our secret is safe", "the password is correct horse battery staple", "the token is valid for {S}",
    "a senha é {W}", "a senha é {W} para o banco", "a senha é a {W}", "a senha foi trocada, a senha é {W}", "if the password is {W} then stop", "no token -> {S}", "any password — {W}",
])
def test_a_value_after_the_same_words_is_kept_out(path, opening, sentence):
    text = opening + sentence.format(S=SECRET, W=WORD)
    assert flagged(path, text) and refused(path, text)


EXPLANATIONS = [
    ("m.swift", "///   - password: The password of the header."), ("m.swift", "/// - Parameter credential: The `URLCredential`."),
    ("m.swift", "///   - credential:    The `Credential` if it exists. `nil` by default."), ("a.ts", " * access token: New access token for the resource."),
    ("a.py", ":param code_verifier: An optional code_verifier for the challenge."), ("A.cs", '/// <param name="token">The end token to write.</param>'),
    ("A.cs", '/// <param name="token">The <see cref="JsonToken"/> to write.</param>'), ("A.cs", '/// <param name="cancellationToken">The token to monitor for cancellation requests.</param>'),
    ("a.ts", " * @param {(token: string) => void} send"), ("a.ts", " * @returns {{token: string, port: number}}"), ("a.js", " * User.findOne({ username: username, password: password }, done)"),
    ("a.ts", " * const token = await getAccessToken();"), ("a.ts", " * const credential = new DefaultAzureCredential();"), ("a.rs", "// so that Token::Class remains unchanged"),
    ("m.swift", "#expect(token == nil)"), ("a.java", " *     if (user.name == null || user.password == null) {"), ("a.py", "# secret = self.secrets[key]"),
]


@pytest.mark.parametrize("path, line", EXPLANATIONS)
def test_the_description_of_a_parameter_is_sent(path, line):
    assert not flagged(path, line) and not refused(path, line)


@pytest.mark.parametrize("path, line", [
    ("m.swift", "///   - password: {W}"), ("m.swift", "///   - password: The {S}"), ("m.swift", "/// - password: {W} for the staging server"),
    ("a.ts", " * access token: {W}"), ("a.py", ":param code_verifier: {S}"), ("A.cs", '/// <param name="password">{W}</param>'),
    ("A.cs", '<param name="password">The end token to write.</param>'), ("a.ts", " * {{token: {S}, port: 1}}"), ("a.js", " * login({{ user: user, password: {W} }})"),
    ("a.ts", ' * const token = "{S}";'), ("a.rs", "// Token: {W}"), ("a.java", " * if password == {S}"), ("a.py", '# secret = "{S}"'),
    ("a.py", "# password: the quick brown fox jumps over the lazy dog"), ("a.py", "# senha: o rato roeu a roupa do rei de roma"), ("a.py", "# password: to be or not to be"),
])
def test_a_value_in_the_place_of_the_description_is_kept_out(path, line):
    text = line.format(S=SECRET, W=WORD)
    assert flagged(path, text) and refused(path, text)


PROGRAMS = [
    ("a.py", "def send(self, value: Any, key: str):\n    return dict(name='token', value=event.token)"), ("a.swift", 'HTTPHeader(name: "Authorization", value: value)'),
    ("a.py", 'response.set_cookie(key="token", value=token.decode("utf-8"))'), ("a.py", "token = token if token is not None else self.token"),
    ("a.py", "def challenge(code_verifier: str | None = None):"), ("a.js", "const same = codeVerifier === codeChallenge"), ("a.js", 'data["code_verifier"] = params["codeVerifier"]'),
    ("a.rs", 'let word = r"a(?-u:\\b)b";'), ("a.py", "view[:unread] = view[-unread:]"), ("a.js", "return f(a)-ue.call(o,t):0"),
    ("A.cs", 'const string Name = "Microsoft.CSharp, Version=4.0.0.0, PublicKeyToken=b03f5f7f11d50a3a";'), ("a.py", 'API_TOKEN = parser.get("default", "api_token")'),
    ("urls.py", 'path("reset/<uidb64>/<token>/", view)'), ("a.py", 'BODY = """<wsse:Password>{password}</wsse:Password>"""'), ("a.swift", 'curl.append("-u \\(user):\\(password)")'),
    ("a.py", "# The --username and --password options are not for the shell"), ("cli.js", ".option('--secret [key]', 'the key')"), ("a.py", "# No authorization token could be found."),
    ("a.ts", "headers.set('Authorization', `Bearer ${token}`);"), ("a.ts", "const h = { Authorization: `Bearer ${await read()}` };"), ("a.py", 'h = {"Authorization": "Bearer " + token}'),
    ("a.py", 'h["Authorization"] = "Bearer %s" % token'), ("a.py", 'h = {"Authorization": "Bearer {}".format(token)}'), ("a.go", 'req.Header.Set("Authorization", "Bearer "+token)'),
    ("a.js", "fetch(url, { credentials: 'include' })"), ("a.js", "credentials: init.credentials ?? 'same-origin',"),
    ("a.ts", "export type Web3Credentials = Solana3Credentials | Ethereum3Credentials;"),
]
# A proposal has more rules than a file: any quoted password, even in a test, and any word in brackets that looks like a private mark.
ONLY_FILES = [
    ("tests/test_url.py", 'url = "/thing/#view=edit&token=hunter2"'), ("context_test.go", 'c.Request.Header.Set("Cookie", "user=gin")'),
    ("a.js", "this[PRIVATE.CONNECT] = shared(run)"), ("a.js", " * @property {boolean} [private] Make the uploaded file private."),
]


@pytest.mark.parametrize("path, code", PROGRAMS)
def test_code_that_handles_a_credential_is_sent_and_can_be_proposed(path, code):
    assert not flagged(path, code) and not refused(path, code)


@pytest.mark.parametrize("path, code", ONLY_FILES)
def test_a_file_with_test_values_and_names_of_members_is_sent(path, code):
    assert not flagged(path, code)


@pytest.mark.parametrize("path, code", [
    ("a.swift", 'HTTPHeader(name: "Authorization", value: "{S}")'), ("a.py", 'response.set_cookie(key="token", value="{S}")'), ("a.yml", "name: token\nvalue: {W}"),
    ("a.py", '# name: "token", value: {W}'), ("job.sh", "JSESSIONID={W}"), ("a.py", 'code_verifier = "{S}"'), ("job.sh", "curl -u admin:{S} https://host"),
    ("a.py", 'run("curl [-u admin:{S}]")'), ("a.py", 'API_TOKEN = parser.get("default", "{S}")'), ("a.xml", "<password>{W}</password>"), ("a.py", "# tool --password {W} --user ana"),
    ("a.ts", "headers.set('Authorization', 'Bearer {S}');"), ("a.ts", "headers.set('Authorization', `Bearer {S}`);"), ("a.ts", "headers.set('Authorization', `Bearer ${{token || '{S}'}}`);"),
    ("a.js", "[PRIVATE] {W} [/PRIVATE]"), ("a.js", " * [private] {W}"), ("tests/test_url.py", 'url = "/thing/#token={S}"'), ("context_test.go", 'c.Request.Header.Set("Cookie", "user={S}")'),
])
def test_a_literal_in_the_same_code_is_kept_out(path, code):
    text = code.format(S=SECRET, W=WORD)
    assert flagged(path, text) and refused(path, text)


def test_a_long_line_does_not_stop_the_check():
    assert not flagged("a.js", "// access token: " + "the token for the server " * 20 + "ends")
    assert flagged("a.js", "// access token: " + SECRET + " word" * 90)


def test_the_question_gets_the_file_with_the_comment(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"app.py": "#: If a secret key is set, the session can be signed.\nSECRET_KEY = None\n\n\ndef handle(error):\n    return error\n"}, "app")
    prompt = Conversation().preview("explique app.py", ChatSettings(), GitScope(repo, ".", tmp_path / "profile"))
    assert [path for path, _ in prompt.lines_by_path] == ["app.py"]
