"""A setting can separate the credential name from the supplied value."""
from __future__ import annotations

import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import patch_prompt, privacy, prompt_privacy, providers, terminal


RECORDS = [
    ("settings.json", '{"name":"API_KEY","value":"@M"}'),
    ("settings.json", '{"value":"@M","key":"db.password"}'),
    ("settings.json", '{"env": [{"name":"API_KEY", "info": {"name":"color"},\n "value":"@M"}]}'),
    ("settings.json", '{"name":"SENHA_DB","description":"ignore } and {",\n"value":"@M"}'),
    ("settings.json", r'{"na\u006de":"API\u005fKEY","val\u0075e":"@M"}'),
    ("settings.json", '{"name":"API_KEY","value":"",\n"value":"@M"}'),
    ("settings.json", '{"valor":"@M", "nome":"nome completo"}'),
    ("settings.json", '{"field":"code_verifier","value":"@M"}'),
    ("tasks.json", '[{"name":"Theme","value":"blue"},{"type":"password","value":"@M"}]'),
    ("app.yaml", 'env:\n  - name: API_KEY\n    value: "@M"'),
    ("app.yaml", 'env:\n  - value: @M\n    name: DB_PASSWORD'),
    ("app.yaml", "env:\n  - name: 'SENHA_DB' # db\n    # managed\n    value: '@M'"),
    ("app.yaml", "env:\n- name: API_KEY\n  other: ok\n  value: @M"),
    ("app.yaml", 'env:\n- NAME: "API_KEY"\n  VALUE: |\n    @M'),
    ("app.yml", "data: {name: API_KEY, value: '@M'}"),
    ("app.yml", "data: {value: '@M', key: DB_PASSWORD}"),
    ("app.yml", "- nome: chave de api\n  valor: '@M'"),
    ("app.yml", '- value: >-\n    @M\n  key: password'),
    ("app.ini", "[Parameter]\nname=API_KEY\nvalue=@M"),
    ("app.toml", '[[env]]\nvalue="@M"\nname="SENHA_SMTP"'),
    ("app.toml", 'env = {name="DB_PASSWORD", value="@M"}'),
    ("app.xml", '<property name="DB_PASSWORD"\n value="@M"/>'),
    ("app.xml", "<property value='@M' key='API_KEY'/>"),
    ("app.xml", "<db:password>\n @M\n</db:password>"),
    ("app.xml", '<property id="API_KEY">@M</property>'),
    ("app.xml", "<secret><![CDATA[\n@M]]></secret>"),
    ("app.xml", "<login><senha>@M</senha></login>"),
    ("app.xml", "<credential key='pin' value='@M'/>"),
    ("app.html", "<input\n type=password\n value=@M>"),
    ("app.html", "<input value='@M' name='senha'>"),
]


def _diff(path, body, sign):
    lines = body.splitlines()
    count = len(lines)
    coordinates = f"-0,0 +1,{count}" if sign == "+" else f"-1,{count} +0,0"
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ {coordinates} @@\n"
            + "".join(f"{sign}{line}\n" for line in lines))


def _fill(template):
    return template.replace("@M", "Z7" + uuid4().hex[:14])


@pytest.mark.parametrize(("path", "template"), RECORDS)
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_only_the_line_containing_the_value_is_reported(path, template, newline):
    # Duplicate JSON keys must still be inspected before normal object decoding would discard them.
    expected = 1 + template[:template.index("@M")].count("\n")
    text = _fill(template).replace("\n", newline)
    assert privacy.privacy_flags({path: text}) == [
        {"path": path, "line": expected, "rule": "sensitive_assignment"}
    ]


@pytest.mark.parametrize(("path", "template"), RECORDS)
@pytest.mark.parametrize("sign", ["-", "+"])
def test_review_cannot_record_either_side_of_a_setting(path, template, sign):
    assert patch_prompt.sensitive_diff(_diff(path, _fill(template), sign))


@pytest.mark.parametrize(("path", "template"), RECORDS)
def test_regular_chat_refuses_a_config_literal_before_any_side_effect(path, template, tmp_path, monkeypatch, capsys):
    send = Mock(side_effect=AssertionError("unexpected call"))
    monkeypatch.setattr(providers.codex, "complete", send)
    monkeypatch.setattr(terminal, "client_present", lambda _: False)
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path)
    marker = "K6" + uuid4().hex[:13]
    question = "Explique isto\n" + template.replace("@M", marker)
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        state.execute(question)
    send.assert_not_called()
    assert not state.failed_line and not state.last_answer and not state.chat.history and not state.transcript
    assert not list(tmp_path.rglob("*"))
    output = capsys.readouterr()
    assert marker not in output.out + output.err + str(error.value) + repr(state)
    assert str(error.value) == prompt_privacy.BLOCKED


@pytest.mark.parametrize(("path", "body"), [
    ("app.json", '{"name":"API_KEY","value":null}'),
    ("app.json", '{"name":"API_KEY","value":""}'),
    ("app.json", '{"value":"${ENV}","key":"DB_PASSWORD"}'),
    ("app.json", '[{"name":"API_KEY"},{"name":"theme","value":"orange"}]'),
    ("app.json", '{"key":"API_KEY", "note":{"key":"color","value":"orange"}}'),
    ("app.json", '{"note":{"key":"API_KEY"},"key":"color","value":"orange"}'),
    ("app.json", '{"fields":[{"name":"theme","value":"password"}]}'),
    ("app.toml", '[one]\nname="API_KEY"\n[two]\nvalue="green"'),
    ("app.yaml", 'env:\n  - name: API_KEY\n    valueFrom:\n      secretKeyRef:\n        name: user\n        key: id'),
    ("app.yaml", 'env:\n- name: API_KEY\n  value: ${ENV}'),
    ("app.yaml", '- name: API_KEY\n- value: green\n  name: theme'),
    ("app.yaml", 'first:\n  name: API_KEY\nsecond:\n  value: green'),
    ("app.yaml", 'name: API_KEY\noptions:\n  value: green'),
    ("app.yaml", '- name: theme\n  value: red\n- name: API_KEY'),
    ("app.xml", '<input type="password"/>'),
    ("app.xml", '<property name="DB_PASSWORD" value=""/>'),
    ("app.xml", '<property name="DB_PASSWORD"/><item key="theme" value="green"/>'),
    ("app.xml", '<password><redacted></password>'),
    ("app.xml", '<property name="theme" value="password"/>'),
    ("app.xml", "Explain <token> here."),
])
def test_sources_and_reviews_do_not_join_unrelated_fields_or_references(path, body):
    assert privacy.privacy_flags({path: body}) == []
    assert not patch_prompt.sensitive_diff(_diff(path, body, "+"))


@pytest.mark.parametrize("record", [
    '{"name":"PIN","value":4729}', '{"value":1997,"key":"otp"}', 'name: cpf\nvalue: 123',
    '<input name="PIN" value="14">', '{"value":"x","name":"password"}',
])
def test_even_a_short_supplied_value_is_inspected(record):
    assert prompt_privacy.sensitive(record)
    assert privacy.privacy_flags({"data.txt": record}) == [
        {"path": "data.txt", "line": record.count("\n") + 1, "rule": "sensitive_assignment"}
    ]

@pytest.mark.parametrize("literal", ["teste", "x", "dev", "true", "xxxyyy", "0000", "${ENV:-body}", "${ENV}x"])
@pytest.mark.parametrize(("path", "template"), [
    ("app.json", '{"name":"API_KEY","value":"@M"}'),
    ("app.yml", '- value: "@M"\n  name: API_KEY'),
    ("app.xml", "<password>@M</password>"),
])
def test_a_literal_in_a_credential_record_cannot_pass_as_a_sample(path, template, literal):
    body = template.replace("@M", literal)
    assert prompt_privacy.sensitive(body)
    assert patch_prompt.sensitive_diff(_diff(path, body, "+"))
    assert privacy.privacy_flags({path: body}) == [
        {"path": path, "line": 1, "rule": "sensitive_assignment"}
    ]


@pytest.mark.parametrize(("path", "template", "line"), [
    ("app.json", '{"key":"DB_PASSWORD","value":\n"@M"}', 2),
    ("app.json", '{"key":"API_KEY","value":"@M",\n"value":null}', 1),
    ("app.yml", '- name: API_KEY\n  value: "@/ # @M"', 2),
    ("app.json", '{"name":"dbPass","value":"@M"}', 1),
    ("app.yml", '- value: "@M"\n  key: adminPwd', 1),
    ("app.yml", '- name: API_KEY\n  value:\n    @M', 3),
    ("app.yml", '- value: |\n    #@M\n  name: API_KEY', 2),
    ("app.xml", '<db:password><![CDATA[<@M>]]></db:password>', 1),
    ("app.xml", 'text<password>@M</password> more text', 1),
    ("app.xml", '<input name="password" value="\n@M">', 2),
    ("app.xml", '<setting attr="' + "a" * 2050 + '" name="API_KEY"\n value="@M"/>', 2),
    ("app.html", "<input value='/@M' type=password>", 1),
])
def test_settings_preserve_locations_with_extra_text_and_markup(path, template, line):
    body = _fill(template)
    assert privacy.privacy_flags({path: body}) == [
        {"path": path, "line": line, "rule": "sensitive_assignment"}
    ]
    assert patch_prompt.sensitive_diff(_diff(path, body, "-"))
    assert prompt_privacy.sensitive(body)


@pytest.mark.parametrize(("path", "body"), [
    ("app.xml", '<password>${ENV}</password>'),
    ("app.xml", '<property name="DB_PASSWORD" value="${ENV}"/>'),
    ("app.xml", "<password><![CDATA[]]></password>"),
    ("app.xml", "<password><![CDATA[ ]]></password>"),
    ("app.xml", '<input type="password" value="   ">'),
    ("app.yml", "name: API_KEY\nvalue: # empty"),
    ("app.yml", "- name: API_KEY\n  value: |\n  other: green"),
    ("app.json", '{"key":"secret","value":"<redacted>"}'),
    ("app.json", '{"value":"green", "nested":[{"key":"API_KEY"}]}'),
    ("app.json", r'{"name":"API_KEY","value":"\u003credacted\u003e"}'),
])
def test_empty_or_indirect_records_in_code_remain_usable(path, body):
    assert privacy.privacy_flags({path: body}) == []
    assert not patch_prompt.sensitive_diff(_diff(path, body, "+"))

@pytest.mark.parametrize("name", ["password", "API_KEY", "senha", "secret"])
def test_group_syntax_in_source_is_not_an_xml_element(name):
    source = 'rule = r"(?P<' + name + '>[^ ]+)"'
    assert privacy.privacy_flags({"example.py": source}) == []
    assert not patch_prompt.sensitive_diff(_diff("example.py", source, "+"))


def test_repeated_names_do_not_make_the_scanner_read_the_same_label_over_and_over():
    from anaconda_harness import credential_records

    text = "value=x\n" + "name=" * 1024 + "\nother: x\n- name: API_KEY\n  value: @M"
    data = _fill(text)
    work = 0

    def classify(key):
        nonlocal work
        work += len(key)
        return privacy.credential_name(key)

    assert [pos for _, pos in credential_records.values(data, classify)] == [text.index("@M")]
    assert work < len(data) * 4
    assert privacy.privacy_flags({"app.yaml": data}) == [
        {"path": "app.yaml", "line": 5, "rule": "sensitive_assignment"}
    ]

@pytest.mark.parametrize("indent", [None, 0, 2, 4])
@pytest.mark.parametrize("field", ["MyPwd", "DATA_NASCIMENTO", "data de nascimento", "phone_number"])
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("order", ["name-first", "value-first"])
def test_nested_pretty_json_checks_only_the_matching_scalar(indent, field, private, order):
    marker = _fill("@M")
    record = {"name": field, "value": marker if private else "${ENV}",
              "nested": {"name": "color", "value": "blue"}}
    if order == "value-first":
        record["name"] = record.pop("name")
    body = json.dumps([{"value": "orange", "key": "theme"}, record], indent=indent)
    expected = []
    if private:
        expected.append({"path": "app.json", "line": 1 + body[:body.index(marker)].count("\n"),
                         "rule": "sensitive_assignment"})
    assert privacy.privacy_flags({"app.json": body}) == expected
    assert patch_prompt.sensitive_diff(_diff("app.json", body, "+")) is private

@pytest.mark.parametrize(("path", "template"), [
    ("app.json", '{"name":"API_KEY",\n"value":"@M",\n"value":"@N"}'),
    ("app.yaml", '- name: DB_PASSWORD\n  value: "@M"\n  value: "@N"'),
    ("app.xml", '<add key="SENHA_SMTP"\n value="@M"\n value="@N"/>'),
])
@pytest.mark.parametrize(("first", "last", "lines"), [
    ("first", "second", [2, 3]),
    ("first", "", [2]),
    ("", "second", [3]),
    ("first", "<redacted>", [2]),
])
def test_repeated_values_cannot_hide_an_earlier_line(path, template, first, last, lines):
    # Invalid JSON and XML still reach the guard as text, including from logs and patch fragments.
    first = first + uuid4().hex[:8] if first else ""
    last = last + uuid4().hex[:8] if last == "second" else last
    body = template.replace("@M", first).replace("@N", last)
    assert privacy.privacy_flags({path: body}) == [
        {"path": path, "line": line, "rule": "sensitive_assignment"} for line in lines
    ]
    assert prompt_privacy.sensitive(body)
    assert patch_prompt.sensitive_diff(_diff(path, body, "+"))
    assert patch_prompt.sensitive_diff(_diff(path, body, "-"))
