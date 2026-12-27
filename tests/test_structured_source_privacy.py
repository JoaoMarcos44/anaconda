"""Files selected from Git must keep private records out of chat, including documented examples."""
from __future__ import annotations

from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import privacy, providers, review
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


# Each complete value may instead be an indirect reference. Keep the rest of the file identical.
EXAMPLES = {
    "dados.json": ('{"items":[{"chave_pix":"@M"}]}', None),
    "people.json": (r'{"nome comple\u0074o":[["<redacted>","@M"]]}', None),
    "contas.toml": ('[[records]]\nphone_number = [["@M"]]', None),
    "local.yml": ('entries:\n  - "data de nascimento": "@M"', 2),
    "jobs.yaml": ('rows:\n  - phone_number: @M', 2),
    "tela.properties": ('# Dados\nnome_completo=@M', 2),
    "docs/guia.md": ('# Guia\n~~~json\n{"rows":[{"chave_pix":["@M"]}]}\n~~~', None),
    "docs/model.md": ('# Config\n````toml\n[profile]\nphone_number = ["@M"]\n````', None),
    "docs/steps.md": ('# Uso\n```yaml\nchave_pix: @M\n```', 3),
    "README.md": ('# Guia\n\n| region | Nome completo | perfil |\n| --- | --- | --- |\n'
                  '| sul | <redacted> | qa |\n| leste | @M | dev |', 6),
    "docs/roles.md": ('ID | **Phone number**\n:--- | ---:\n| 2 | `@M` |', 3),
    "docs/rows.md": ('|Campo|Valor|Origem|\n|---|---|---|\n|Chave Pix|@M|local|', 3),
    "docs/folha.md": ('# CSV\n\n~~~csv\n"id";"chave pix"\n"caixa;2";"@M"\n~~~', 5),
    "docs/build.md": ('```csv\n"region, zone","API\nkey"\n"east, a","@M"\n```', 4),
    "dados_extra.json": ('{"rows":[{"field":"chave pix","value":["<redacted>","@M"]}]}', None),
    "log.json": (r'{"log":"item,phone_number\n1,<redacted>\n2,@M"}', None),
    "tabelas.yaml": ('rows:\n  phone_number:\n    - "<redacted>"\n    - "@M"', 4),
    "inline.yml": ('phone_number: ["<redacted>", "@M"] # source', 1),
    "forms.yaml": ('data: {phone_number: "@M", color: blue}', 1),
    "contact.properties": ('contact.phone_number=@M', 1),
    "docs/line.md": ('Use `{"phone_number":"@M"}` aqui.', 1),
    "docs/example.md": ('~~~json\n{"chave_pix":"@M", ...}\n~~~', 2),
    "docs/job.md": ('~~~yaml\napi_key: @M\n~~~', 2),
    "docs/status.md": ('~~~\nid,phone_number\n2,@M\n~~~', 3),
    "docs/log.md": ('~~~\n{"chave_pix":"@M"}\n~~~', None),
    "form.yml": ('phone_number: ["${ENV}" , "@M"]', 1),
    "docs/columns.md": ('| Account | dbPass |\n| --- | --- |\n| local | @M |', 3),
    "docs/relato.md": ('```tsv\nstatus\tfull name\nok\t@M\n```', 3),
}


@pytest.mark.parametrize("path", EXAMPLES)
@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_structured_files_refuse_literals_and_preserve_complete_references(path, ending):
    template, line = EXAMPLES[path]
    template = template.replace("\n", ending) + ending
    references = ("<redacted>", "${ENV}", "%FIELD%", "$env:FIELD")
    if ending == "\r" and path.endswith(".toml"):
        # A standalone carriage return invalidates TOML even when all fields are public.
        for value in (*references, uuid4().hex):
            files = {path: template.replace("@M", value)}
            assert privacy.privacy_flags(files) == [
                {"path": path, "line": None, "rule": "invalid_configuration"}]
            with pytest.raises(ValueError, match="privacidade"):
                review.submission_prompt(files)
        return
    for reference in references:
        files = {path: template.replace("@M", reference)}
        assert privacy.privacy_flags(files) == []
        assert review.submission_prompt(files) == review.render_prompt(files)
    marker = "M7" + uuid4().hex
    for value in (marker, "${ENV}-" + marker):
        files = {path: template.replace("@M", value)}
        assert privacy.privacy_flags(files) == [
            {"path": path, "line": line, "rule": "sensitive_assignment"}]
        with pytest.raises(ValueError, match="privacidade") as error:
            review.submission_prompt(files)
        assert marker not in str(error.value)


@pytest.mark.parametrize(("path", "body"), [
    ("fields.json", '{"cpf":1274}'), ("settings.toml", "pin = 7391"),
    ("event.json", '{"date_of_birth":["2031-01-07"]}'), ("event.toml", "date_of_birth=2031-01-07"),
    ("fields.json", '{"cpf":"00000000000"}'),
    ("sample.json", '{"nome_completo":"Rótulo Fictício"}'),
])
def test_numeric_and_non_ascii_personal_fields_are_not_missing_or_interface_labels(path, body):
    assert privacy.privacy_flags({path: body}) == [
        {"path": path, "line": None, "rule": "sensitive_assignment"}]


@pytest.mark.parametrize(("path", "body"), [
    ("schema.json", '{"cpf":{"type":"string"},"phone_number":"phoneNumber","fields":["CPF","login"]}'),
    ("labels.json", '{"nome_completo":"Nome completo","phone":"Phone","senha":"Digite sua senha"}'),
    ("local.toml", '[[columns]]\nname="chave_pix"\nlabel="Chave Pix"'),
    ("app.yaml", 'phone_number: "${PHONE}"\nmeta:\n  name: CPF\n  description: Código'),
    ("app.yaml", 'phone_number: "${PHONE}" # Configure a variável'),
    ("app.yaml", 'phone_number: |\n  ${PHONE}'),
    ("app.yaml", 'phone_number:\n  - <redacted>\n  - "${ENV}"\nitems:\n  - public'),
    ("app.yaml", 'phone_number: ["<redacted>", "${PHONE}"] # data'),
    ("project.json", '{"dependencies":{"cookie":"^3.0.0","passport":"^1.0.0"}}'),
    ("local.json", '{"auth":"oauth2","address":"127.0.0.1:8080","authorization":"Bearer ${TOKEN}"}'),
    ("logs.json", r'{"log":"item,phone_number\n1,<redacted>\n2,${FIELD}"}'),
    ("logs.json", r'{"log":"| id | phone |\n| :--- | ---: |\n| 1 | <redacted> |"}'),
    ("app.yaml", 'chave_pix: ${LOCAL:-${BACKUP}}'),
    ("labels.properties", 'contact.phone_number=${ITEM:-${ENV}}'),
    ("docs/fields.md", "Campo | Tipo | Uso\n---|---|---\nCPF|string|Obrigatório\nPassword|string|Required"),
    ("docs/two.md", "ID|CPF\n---|---\n1|<redacted>\n\nID|Status\n---|---\n1|ativo"),
    ("docs/uso.md", "~~~csv\nid,phone\n1,${PHONE}\n~~~\n~~~csv\nid,color\n1,green\n~~~"),
    ("docs/key.md", '```json\n{"chave_pix":"<redacted>", ...}\n```'),
])
def test_public_schema_headers_and_independent_tables_are_preserved(path, body):
    assert privacy.privacy_flags({path: body}) == []


@pytest.mark.parametrize(("path", "template", "line"), [
    ("docs/log.md", '~~~csv\nid,phone\n1,"<redacted>\n@M"\n~~~', 4),
    ("docs/list.md", '~~~csv\nid,CPF\n1,00000000000\n~~~', 3),
    ("docs/list.md", 'ID|Chave Pix|Conta\n---|---|---\nx\\|y|@M|ativo', 3),
    ("rows.tsv", 'id\tphone\n1\t<redacted>\n2\t@M', 3),
    ("logs.json", r'{"log":"| id | phone |\n| :--- | ---: |\n| 1 | @M |"}', None),
])
def test_escaped_separators_and_wrapped_values_keep_the_original_data_row(path, template, line):
    files = {path: template.replace("@M", uuid4().hex)}
    assert privacy.privacy_flags(files) == [
        {"path": path, "line": line, "rule": "sensitive_assignment"}]


@pytest.fixture(scope="module")
def repository(tmp_path_factory):
    folder = tmp_path_factory.mktemp("records")
    marker = "M7" + uuid4().hex
    files = {path: text.replace("@M", marker) for path, (text, _) in EXAMPLES.items()}
    files.update({
        "main.py": 'DATA = "dados.json"\nLABELS = "labels.json"\n',
        "labels.json": '{"phone_number":"${PUBLIC_FIELD}"}',
        "docs/public.md": "ID | Phone number\n--- | ---\n1 | `${PUBLIC_FIELD}`",
    })
    fixture_repository(folder / "repo", files, "Synthetic records")
    return folder / "repo", marker


@pytest.fixture
def send(monkeypatch):
    transport = Mock(return_value=("OK", None))
    monkeypatch.setattr(providers.codex, "complete", transport)
    return transport


@pytest.mark.parametrize("path", EXAMPLES)
def test_private_file_stops_before_preview_confirmation_receipt_and_send(path, repository, tmp_path, send, capsys):
    repo, marker = repository
    scope = GitScope(repo, ".", tmp_path)
    question = ("Summarize " if path.endswith(".md") else "Explique ") + path
    chat, confirm, count = Conversation(), Mock(return_value=True), Mock(return_value=5)
    for action in (lambda: chat.preview(question, ChatSettings(), scope, count_tokens=count),
                   lambda: chat.ask(question, ChatSettings(), scope, confirm=confirm)):
        with pytest.raises(ValueError, match="privacidade") as error:
            action()
        assert path in str(error.value) and marker not in str(error.value)
        count.assert_not_called()
        confirm.assert_not_called()
        send.assert_not_called()
        assert not chat.history and chat.context is None
        assert not list(tmp_path.iterdir())
        output = capsys.readouterr()
        assert marker not in output.out + output.err


@pytest.mark.parametrize(("question", "paths"), [
    (r"Resuma Docs\PUBLIC.md", ["docs/public.md"]),
    ("Explain labels.json", ["labels.json"]),
    ("Explique main.py", ["main.py", "labels.json"]),
])
def test_public_files_stay_on_the_wire_and_only_private_optional_data_is_omitted(
        question, paths, repository, tmp_path, send):
    repo, marker = repository
    scope = GitScope(repo, ".", tmp_path, include_config=True)
    chat, confirm = Conversation(), Mock(return_value=True)
    reply = chat.ask(question, ChatSettings(), scope, confirm=confirm)
    confirm.assert_called_once()
    send.assert_called_once()
    wire = send.call_args.args[0]
    assert reply["answer"] == "OK" and reply["selected"] == paths
    assert chat.history == [(question, "OK")]
    assert "${PUBLIC_FIELD}" in wire and marker not in wire
    assert marker not in repr((chat.context, reply, confirm.call_args))
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files
    for path in files:
        data = path.read_bytes()
        assert all(marker.encode(encoding) not in data for encoding in ("utf-8", "utf-16le", "utf-16be"))


@pytest.mark.parametrize("path,template,line", [
    ("ledger.yaml", 'users:\n - phone_number: [  "${FIRST}"  , "${SECOND}"  , "@M" ]', 2),
    ("ledger.yaml", 'users:\n - phone_number: ["<redacted>"\t,\t"@M"]', 2),
    ("docs/local.md", '~~~yaml\nphone_number: ["<redacted>" , "@M"]\n~~~', 2),
    ("docs/data.md", 'usuario | dbPass\n--- | ---\nloja | @M', 3),
    ("docs/exemplo.md", '| Nome | **emailPass** |\n|:--|--:|\n| loja | @M |', 3),
    ("local.csv", 'id,dbPass\n1,@M', 2),
    ("local.tsv", 'id\tdbPass\n1\t@M', 2),
    ("fields.json", r'{"log":"| id | dbPass |\n| :--- | ---: |\n| 1 | @M |"}', None),
    ("props.json", r'{"log":"id|phone\n---|---\n1|@M"}', None),
])
def test_reference_does_not_hide_a_later_value_and_separator_is_not_data(path, template, line):
    for substitute in ("<redacted>", "$env:FIRST", "${CONTACT}"):
        public = {path: template.replace("@M", substitute)}
        assert privacy.privacy_flags(public) == []
        assert review.submission_prompt(public) == review.render_prompt(public)
    for marker in ("2" * 11, "demo-" + uuid4().hex):
        data = {path: template.replace("@M", marker)}
        assert privacy.privacy_flags(data) == [{"path": path, "line": line, "rule": "sensitive_assignment"}]
        with pytest.raises(ValueError, match="privacidade") as caught:
            review.submission_prompt(data)
        assert marker not in str(caught.value)


@pytest.mark.parametrize(("path", "template", "bare_line", "quoted_line"), [
    ("fields.json", '{"password":@N}', None, 1),
    ("fields.json", '{"senha":@N}', None, 1),
    ("fields.json", '{"token":[null,[null,@N]]}', None, None),
    ("fields.json", '{"settings":[{"nome":"senha","valor":@N}]}', 1, 1),
    ("fields.json", '{"dbPass":@N}', None, 1),
    ("settings.toml", 'api_key = @N', 1, 1),
    ("settings.toml", '[[fields]]\nname="accessToken"\nvalue=[@N]', 3, 3),
    ("settings.toml", 'password = [[@N]]', None, None),
    ("docs/fields.md", '~~~json\n{"password":@N}\n~~~', 2, 2),
    ("docs/fields.md", '~~~toml\nsenha=@N\n~~~', 2, 2),
])
def test_numeric_credentials_are_withheld_even_without_quotes(path, template, bare_line, quoted_line):
    number = str(100000 + uuid4().int % 900000)
    for literal, line in ((number, bare_line), ('"' + number + '"', quoted_line)):
        files = {path: template.replace("@N", literal)}
        assert privacy.privacy_flags(files) == [
            {"path": path, "line": line, "rule": "sensitive_assignment"}]
        with pytest.raises(ValueError, match="privacidade") as error:
            review.submission_prompt(files)
        assert number not in str(error.value)


@pytest.mark.parametrize(("path", "body"), [
    ("limits.json", '{"max_tokens":512,"ttl":7240,"password_required":true}'),
    ("fields.json", '{"password":false,"token":null,"api_key":[]}'),
    ("fields.json", '{"type":"token","value":false,"count":72}'),
    ("fields.json", '{\n  "value":true,\n  "nome":"senha"\n}'),
    ("options.toml", 'password=false\n[limits]\nmax_tokens=512'),
    ("docs/schema.md", '~~~json\n{"password":{"minLength":10,"maxLength":72}}\n~~~'),
    ("docs/schema.md", '~~~json\n{"senha":{"type":"string", "minLength":8}}\n~~~'),
])
def test_counts_and_switches_without_values_stay_usable(path, body):
    files = {path: body}
    assert privacy.privacy_flags(files) == []
    assert review.submission_prompt(files) == review.render_prompt(files)


@pytest.mark.parametrize(("path", "template", "line"), [
    ("fields.json", '{"type":"token","value":"false","count":72}', 1),
    ("fields.json", '{\n  "value":"true",\n  "nome":"senha"\n}', 2),
    ("fields.json", '{"type":"token","value":false,"name":"senha","valor":"@M"}', 1),
    ("docs/schema.md", '~~~json\n{"password":{"minLength":10,"default":"@M"}}\n~~~', 2),
    ("docs/schema.md", '~~~json\n{"password":{"value":"@M","minLength":10}}\n~~~', 2),
    ("docs/schema.md", '~~~json\n{"password":{"type":"@M","minLength":10}}\n~~~', 2),
    ("docs/schema.md", '~~~json\n{"password":{"minLength":10},"token":"@M"}\n~~~', 2),
])
def test_a_boolean_string_or_schema_with_a_literal_still_blocks_the_request(path, template, line):
    files = {path: template.replace("@M", uuid4().hex)}
    assert privacy.privacy_flags(files) == [
        {"path": path, "line": line, "rule": "sensitive_assignment"}]
    with pytest.raises(ValueError, match="privacidade"):
        review.submission_prompt(files)


@pytest.mark.parametrize(("path", "template", "line"), [
    ("app.json", '{"password":@N}', None),
    ("app.json", '{"accessToken":[[null,@N]]}', None),
    ("app.toml", 'senha=[[@N]]', None),
    ("app.toml", '[[fields]]\nname="api_key"\nvalue=[@N]', 3),
])
def test_four_digit_or_longer_numeric_credentials_in_configuration(path, template, line):
    for number in ("1000", "9172", "99999", "18181818"):
        files = {path: template.replace("@N", number)}
        assert privacy.privacy_flags(files) == [
            {"path": path, "line": line, "rule": "sensitive_assignment"}]
        with pytest.raises(ValueError, match="privacidade"):
            review.submission_prompt(files)


@pytest.mark.parametrize(("path", "body", "line"), [
    ("app.json", '{"pin":7}', None),
    ("app.toml", 'pin=82', None),
    ("app.json", '{"password":"0"}', 1),
    ("app.json", '{"api_key":["17"]}', None),
])
def test_explicit_pin_or_numeric_text_is_not_a_configuration_switch(path, body, line):
    files = {path: body}
    assert privacy.privacy_flags(files) == [
        {"path": path, "line": line, "rule": "sensitive_assignment"}]
