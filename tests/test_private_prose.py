"""Operator disclosures in prose remain private when copied into a source or a patch."""
from uuid import uuid4

import pytest

from anaconda_harness import ledger_patches, patch_prompt, privacy, prompt_privacy


FORMS = [
    ("notes.md", ""), ("guide.rst", ""), ("notes.txt", ""),
    ("app.py", "# "), ("main.ts", "// "), ("main.cpp", "    return value; // "),
    ("Config.java", "  /* "), ("backup.sh", "# "), ("query.sql", "-- "),
]
LABELS = [
    "Senha atual: {}", "Senha do banco de dados: {}", "Senha Wi-Fi: {}",
    "Palavra-passe: {}", "Chave PIX aleatória: {}", "Chave de recuperação: {}",
    "Token de acesso da conta: {}", "Nome completo do titular: {}", "Endereço de entrega: {}",
    "JSESSIONID={}", "PHPSESSID={}", "ASP.NET_SessionId={}", "connect.sid={}",
    "X-Session-ID: {}", "X-Session-Key: {}", "code_verifier={}", "X-Goog-Signature={}",
    "Código de login: {}", "Login code: {}", "Access code: {}", "Código de uso único: {}",
    "Código recebido por SMS: {}", "A senha atual é {}", "Your login code is {}",
    "Code 2FA: {}", "Code MFA: {}", "Session ID: {}", "TOTP: {}",
    "A senha era {}", "Chave de assinatura — {}", "PIN do aplicativo: {}",
]
MARKERS = {
    "Nome completo do titular: {}": "Ana Pessoa Simulada",
    "Endereço de entrega: {}": "Rua Simulada 42",
    "Senha atual: {}": "caixaazul",
    "Senha Wi-Fi: {}": "1234",
    "Código de login: {}": "838327",
    "Your login code is {}": "827493",
    "PIN do aplicativo: {}": "2853",
}


def patch(path, line, side):
    header = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
    if side == " ":
        return header + f"@@ -1,2 +1,2 @@\n {line}\n-old\n+new\n"
    before, after = (line, "after") if side == "-" else ("before", line)
    return header + f"@@ -1 +1 @@\n-{before}\n+{after}\n"


@pytest.mark.parametrize("path, prefix", FORMS)
@pytest.mark.parametrize("template", LABELS)
def test_disclosures_in_docs_and_comments_stay_off_the_wire(path, prefix, template):
    marker = MARKERS.get(template, "R8" + uuid4().hex[:14])
    text = template.format(marker)
    assert prompt_privacy.sensitive(text)
    line = prefix + text + (" */" if "/*" in prefix else "")
    assert privacy.privacy_flags({path: "first\r\n" + line + "\r\nlast"}) == [
        {"path": path, "line": 2, "rule": "sensitive_assignment"}]
    for side in "+- ":
        assert patch_prompt.sensitive_diff(patch(path, line, side))


@pytest.mark.parametrize("path, prefix", FORMS)
@pytest.mark.parametrize("line", [
    "Como trocar minha senha atual?", "Onde o código de login é validado?", "How does the login code expire?",
    "A senha atual é válida?", "A senha era inválida", "Onde a senha do banco de dados é validada?",
    "Senha atual: <redacted>", "Código de login: <redacted>", "JSESSIONID=<redacted>",
    'senha = os.getenv("PIN")', 'JSESSIONID = os.getenv("JSESSIONID")',
    'session_id = request.session.id', "Chave de recuperação: <redacted>", "code_verifier = read_value()",
    "Token de acesso da conta: <redacted>", "const status = validateLoginCode(code);",
])
def test_references_and_masked_prose_are_still_usable(path, prefix, line):
    text = prefix + line + (" */" if "/*" in prefix else "")
    assert privacy.privacy_flags({path: text}) == []
    for side in "+- ":
        assert not patch_prompt.sensitive_diff(patch(path, text, side))


@pytest.mark.parametrize("template", ["Senha atual: {}", "Código de login: {}", "JSESSIONID={}"])
@pytest.mark.parametrize("side", ["+", "-", " "])
def test_prose_cannot_reach_a_patch_receipt_even_on_the_removed_side(tmp_path, template, side):
    path = "app.py"
    marker = "R8" + uuid4().hex[:14]
    diff = patch(path, "# " + template.format(marker), side)
    patch_id = ledger_patches.record_patch(tmp_path, commit_base="a" * 40, request_sha256="b" * 64, files=[path])
    before = ledger_patches.patch_record(tmp_path, patch_id)
    with pytest.raises(patch_prompt.SensitivePatch):
        ledger_patches.transition_patch(tmp_path, patch_id, "VALIDADO", outcomes={"diff": diff})
    assert ledger_patches.patch_record(tmp_path, patch_id) == before
    for entry in tmp_path.rglob("*"):
        if entry.is_file():
            raw = entry.read_bytes()
            assert all(marker.encode(encoding) not in raw for encoding in ("utf-8", "utf-16-le", "utf-16-be"))


@pytest.mark.parametrize("path, line", [
    ("lexer.py", 'if token is not None and token.text in (name.encode(), b"r#" + name.encode()):'),
    ("lexer.ts", 'if (token is Token) location = "https://example.invalid";'),
    ("sample.py", '    # A webhook address is a secret, and its steps look like one.'),
    ("sample.py", '    """A description of where the token is."""'),
    ("sample.ts", 'const answer = 42; // Check where the token is.'),
    ("samples.md", 'Por exemplo, \x60onde a senha é validada?\x60, o console mostra o código.'),
    ("samples.md", 'Exemplo de pergunta: "Onde a senha é validada?"'),
    ("samples.md", 'Ask "Where is the code?" or "How the token is stored?"'),
    ("sample.py", '# "Onde a senha é validada?" asks about the code.'),
    ("sample.py", "JSESSIONID = request.session.id"),
    ("sample.py", "PHPSESSID = request.session_id"),
    ("sample.ts", "const code_verifier = challenge.value;"),
    ("sample.ts", 'const jsessionid = response.headers.get("set-cookie");'),
])
def test_programming_expressions_and_embedded_questions_remain_usable(path, line):
    assert privacy.privacy_flags({path: line}) == []
    for side in "+- ":
        assert not patch_prompt.sensitive_diff(patch(path, line, side))


@pytest.mark.parametrize("path, template", [
    ("app.py", "print(1)#Senha atual: {}"),
    ("app.py", '# "Minha senha é {}"'),
    ("app.py", "jsessionid = 'request.{}'"),
    ("app.js", "value++;//Login code: {}"),
    ("app.js", "/*Senha atual: {}*/"),
    ("app.java", "   * Your login code is {}"),
    ("app.sh", 'echo "#" # Código recebido por SMS: {}'),
    ("app.md", "X-Session-ID: request.{}"),
    ("app.txt", "JSESSIONID=foo.{}"),
    ("app.txt", 'Use "A senha atual é {}"'),
    ("app.txt", "A senha é validada-{}"),
    ("app.txt", "Onde a senha é validada{}?"),
])
def test_comment_boundaries_and_similar_literals_are_still_detected(path, template):
    line = template.format("V4" + uuid4().hex[:13])
    assert privacy.privacy_flags({path: line}) == [
        {"path": path, "line": 1, "rule": "sensitive_assignment"}]
    for side in "+- ":
        assert patch_prompt.sensitive_diff(patch(path, line, side))


@pytest.mark.parametrize("template", [
    "Senha atual: {}",
    "diff --git a/partial.py b/partial.py\nSenha atual: {}",
    "diff --git a/partial.py b/partial.py\n@@ -1 +1 @@ Login code: {}\n-1\n+2",
    "diff --git a/partial.py b/partial.py\n--- Senha atual: {}\n+++ b/partial.py\n@@ -1 +1 @@\n-1\n+2",
    "diff --git a/partial.py b/partial.py\n@@ -1 +1 @@\n-x\n+Código de login: {}",
    "diff --git a/partial.py b/partial.py\n@@ -1 +1 @@\n-x\n+JSESSIONID=example.{}",
    "diff --git a/partial.py b/partial.py\n@@ -1 +1 @@\n-x\n+API_TOKEN={}",
])
def test_rejected_and_partial_changes_still_protect_metadata_and_literals(template):
    assert patch_prompt.sensitive_diff(template.format("V4" + uuid4().hex[:13]))


@pytest.mark.parametrize("path,prefix", [("guide.md", ""), ("web.js", "// "), ("job.py", "# ")])
@pytest.mark.parametrize("line", [
    "CPF: R82e44cA", "RG: R82e44cA", "CNPJ: 19704284000134", "PIN: 1212", "CEP: 69488990",
    "Cartão: 4242424242424242", "Telefone: 11966667777", "Matrícula: 123456789",
    "Credencial: chaveinterna", "Senha: abc1234", "Token: MinhaChave", "Código de login: 11111111",
    "Senha atual: test", "Senha atual: example", "Senha atual: M(abcD)", "Senha atual: \x60teste\x60",
    "Código recebido por SMS: 000000", "Senha atual: a secret-123", "OTP: 838327",
    "Passaporte: RA020000", "Data de nascimento: 31/12/2001", "Telefone residencial: 1133334444",
])
def test_declared_fields_do_not_require_entropy_or_a_long_value(path, prefix, line):
    assert prompt_privacy.sensitive(line)
    text = prefix + line
    assert privacy.privacy_flags({path: text}) == [
        {"path": path, "line": 1, "rule": "sensitive_assignment"}]
    for side in "+- ":
        assert patch_prompt.sensitive_diff(patch(path, text, side))


@pytest.mark.parametrize("breaks", ["\r-\n", "\r_\n", "\r\n--\r\n", "\n-\r", "\n_", "\r\r"])
@pytest.mark.parametrize("field", ["Senha atual", "Código de login", "JSESSIONID", "PHPSESSID"])
def test_hints_do_not_change_physical_line_numbers(field, breaks):
    marker = "V4" + uuid4().hex[:14]
    sep = breaks + "\v"
    text = sep.join(["first", "# " + field + ": " + marker, "# Senha atual: " + marker])
    distance = breaks.count("\n") + breaks.count("\r") - breaks.count("\r\n")
    assert privacy.privacy_flags({"app.py": text}) == [
        {"path": "app.py", "line": 1 + n * distance, "rule": "sensitive_assignment"} for n in (1, 2)]


@pytest.mark.parametrize("path, line", [
    ("help.py", '# A known route is \x60token: "https://api.example.com/oauth/token"\x60.'),
    ("help.py", '# Text such as senha: "Digite sua senha" describes a field.'),
    ("notes.md", 'Um campo vazio como \x60senha=\x60 aguarda entrada.'),
    ("notes.md", 'A mensagem \x60"senha": "Digite sua senha"\x60 descreve a tela.'),
    ("help.py", '# "TOKEN=..." documents syntax'),
    ("help.py", '# \x60token: "access_token"\x60 is a mapping.'),
    ("help.py", '# The fetch call takes {credentials: ...} as its options.'),
    ("help.py", '# \x60Palavra-passe:\x60 is a field.'),
    ("help.py", '# Look after a token: no overlap with this option.'),
    ("help.py", '# Examples of a \x60password=<name|attribute|call>\x60 keyword.'),
    ("help.py", '# Code like \x60", senha=" + senha + "]"\x60 is not a password.'),
    ("help.py", '# The command \x60run: TOKEN="..."\x60 is a placeholder.'),
    ("help.py", "# JSESSIONID=$SESSION"),
    ("help.py", "# Senha atual: $PASSWORD"),
])
def test_code_examples_with_no_supplied_value_do_not_block_changes(path, line):
    assert privacy.privacy_flags({path: line}) == []
    for side in "+- ":
        assert not patch_prompt.sensitive_diff(patch(path, line, side))


@pytest.mark.parametrize("line", [
    "doc-RG: R822", "doc-CEP: 20231090", "doc-PIN=1974", "doc-CEL: 11966667777", "NÚMERO DO CARTÃO: 427591234",
    "Senha atual: $USER+literal", "Senha atual: \x60$USER+literal\x60", "JSESSIONID=$USER+literal",
    "CPF: 00199988877", "Meu RG: 19.999.999-1", 'Token: "a12"', 'Token: "abcdefg"',
    'Senha atual: "teste"', "Senha atual: \x60...\x60literal", "Use a senha: caixaazul", "Chave: M(abcD)",
])
def test_field_delimiters_and_partial_masks_cannot_hide_a_value(line):
    for path, text in [("docs.md", line), ("source.py", "# " + line)]:
        assert privacy.privacy_flags({path: text}) == [
            {"path": path, "line": 1, "rule": "sensitive_assignment"}]
        for side in "+- ":
            assert patch_prompt.sensitive_diff(patch(path, text, side))


@pytest.mark.parametrize("line", [
    '\x60token: "https://server.invalid/auth?token=V4e598a7"\x60',
    'Senha: "Digite sua senha"', 'Senha: "Enter your password"',
    'Senha atual: "Secret Password"', 'Senha atual: "Chave Provisoria"', 'Token: "Ana Simulada"',
    'Token: "Totally Secret"', 'Nome completo do titular: "Secret Password"',
    '\x60token: "My Secret"\x60', '\x60senha="Chave Provisoria"\x60', '\x60senha="Secret Password"\x60',
    '\x60senha="Digite sua senha-abc"\x60', '\x60token: "access_token"\x60 e Senha atual: real',
    '\x60token: "access_token" + extra\x60', '\x60exemplo\x60 senha=\x60chave\x60',
    '\x60senha=\x60chave\x60', 'Senha: "..."literal', 'TOKEN="..."123', 'Token: "password"',
])
def test_quoted_prose_and_nonempty_examples_still_count_as_disclosures(line):
    for path, text in [("docs.md", line), ("source.py", "# " + line)]:
        assert privacy.privacy_flags({path: text}) == [
            {"path": path, "line": 1, "rule": "sensitive_assignment"}]
        for side in "+- ":
            assert patch_prompt.sensitive_diff(patch(path, text, side))


@pytest.mark.parametrize("listed,detail,extra,accepted", [
    (True, "loja/b.py", "", True),
    (True, "loja/b.py, z/c.py e mais 5", "", True),
    (True, "[caminho oculto]", "", True),
    (False, "V4e598a7A7", "", False),
    (True, "loja/b.py, Senha atual: V4e598a7A7", "", False),
    (True, "Código de login: 195787", "", False),
    (True, "loja/b.py", "\n# Senha atual: V4e598a7A7", False),
    (True, "loja/b.py", "\narquivos fora das fontes por possível segredo: V4e598a7A7", False),
])
def test_omission_notice_is_not_an_assignment_and_its_contents_are_checked(
        tmp_path, monkeypatch, listed, detail, extra, accepted):
    from unittest.mock import Mock

    from anaconda_harness import chat_context, chat_prompt, policy

    notice = "arquivos fora das fontes por possível segredo: " + detail
    notes = (notice,) if listed else ()
    rev = chat_context.Revision(tmp_path, tmp_path, "a" * 40, ".", tmp_path, policy.ScopePolicy())
    sources = chat_context.SourceContext(rev, (), notice + extra, notes=notes)
    request = chat_prompt.Prompt("Analise o contexto.", sources, [{"role": "user", "content": "Qual foi a mudança?"}])
    before = request.text
    client = Mock()
    client.needs_consent, client.label = True, "cliente de teste"
    get = Mock(return_value=client)
    monkeypatch.setattr(chat_prompt.providers, "get", get)
    reason = "Autorize explicitamente" if accepted else "Envio das fontes bloqueado"
    with pytest.raises(ValueError, match=reason):
        request.submit(chat_context.ChatSettings(), data_dir=tmp_path)
    assert request.text == before and notice + extra in before
    if accepted:
        get.assert_called_once_with("codex")
    else:
        get.assert_not_called()
    assert not client.method_calls
    assert list(tmp_path.iterdir()) == []
