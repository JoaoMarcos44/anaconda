"""An indirect value should keep public configuration and documented examples usable."""
from __future__ import annotations

import json
from uuid import uuid4

import pytest

from anaconda_harness import privacy, review


REFERENCES = (
    "<redacted>", "$env:FIELD", "%FIELD%", "${FIELD}",
    "${LOCAL:-${BACKUP}}", "${{ secrets.APP_FIELD }}",
)


def _log(message):
    return json.dumps({"log": message})


def _docs(language, body):
    return f"## Reference\n~~~{language}\n{body}\n~~~"


CASES = {
    "phone.yaml": ('phone_number:\n- "<redacted>"\n- "@M"\nstatus: active', 3),
    "list.yml": ('contact:\n  chave_pix:\n  - "${FIRST}"\n  - "@M"\n  level: high', 4),
    "flow.yml": ('phone_number: [\n  "${FIRST}", # public\n  "@M"\n]\nunused: blue', 3),
    "wrapped.yaml": ('chave_pix: ["<redacted>",\n             "${NEXT}" , "@M"]\ncolor: blue', 2),
    "record.yaml": ('- name: PHONE_NUMBER\n  value: ["<redacted>", "@M"]', 2),
    "reverse.yml": ('- valor: ["@M", "${FIRST}"]\n  campo: phone_number', 1),
    "name.yml": ('- name: PHONE_NUMBER\n  value: "@M" # label', 2),
    "reference.json": ('{"field":"phone_number","value":"@M"}', 1),
    "reference.toml": ('release=2032-03-05T12:12:05Z\njobs=[{field="phone_number",value="@M"}]', 2),
    "facts.toml": ('release=2032-03-05\n[[contacts]]\nphone_number=[["${REF}"],["<redacted>", "@M"]]', None),
    "docs/requests.md": ('| Route | **Authorization** |\n| :-- | --: |\n| local | \x60Bearer @M\x60 |', 3),
    "docs/fields.md": ('Campo | Valor\n---|---\nAuthorization | Bearer @M', 3),
    "docs/list.md": (_docs("yaml", 'phone_number:\n- "<redacted>"\n- "@M"'), 5),
    "docs/notes.md": (_docs("toml", 'created=2032-03-05\n[profile]\nphone_number=[["${REF}", "@M"]]'), None),
    "start.json": (_log('| id | Phone number |\n---|---\n1 | @M'), None),
    "end.json": (_log('ID | Chave Pix\n|---|---|\n| 1 | @M |'), None),
    "first.json": (_log('ID|Phone number\n---|---\n1|@M\n\nID|Status\n---|---\n1|ok'), None),
    "last.json": (_log('ID|Status\n---|---\n1|ok\n\nID|Phone number\n---|---\n1|@M'), None),
    "escape.json": (_log('ID|Phone number|Role\n---|---|---\na\\|b|@M|dev'), None),
}


@pytest.mark.parametrize("path", CASES)
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_source_records_and_markdown_tables_retain_only_complete_references(path, ending):
    template, line = CASES[path]
    body = template.replace("\n", ending)
    for reference in REFERENCES:
        files = {path: body.replace("@M", reference)}
        assert privacy.privacy_flags(files) == []
        assert review.submission_prompt(files) == review.render_prompt(files)
    marker = "M8" + uuid4().hex
    for value in (marker, "${FIELD}-" + marker, "${LOCAL:-" + marker + "}", "${{ secrets.APP_FIELD }}-" + marker):
        files = {path: body.replace("@M", value)}
        assert privacy.privacy_flags(files) == [
            {"path": path, "line": line, "rule": "sensitive_assignment"}]
        with pytest.raises(ValueError, match="privacidade") as error:
            review.submission_prompt(files)
        assert marker not in str(error.value)


@pytest.mark.parametrize("path, source", [
    ("app.yml", 'phone_number:\n- "${PHONE}"\n- "<redacted>"\nnotes:\n- active'),
    ("app.yaml", 'phone_number: [\n  "${PHONE}"\n]\nnotes:\n  - active'),
    ("app.yaml", '- name: phone_number\n- value: [blue, green]\n  name: theme'),
    ("app.toml", '[[configs]]\nname="phone_number"\n[[configs]]\nvalue=["blue","green"]'),
    ("report.toml", 'created=2039-07-31\nstatuses=[{name="queued"},{name="done"}]'),
    ("report.toml", '[dates]\nreleases=[2032-04-12, 2032-06-23]\n[view]\nfields=["phone_number","cpf"]'),
    ("report.json", _log("ID|Phone\n---|---\n1|<redacted>\n\nA short paragraph with | separators.")),
])
def test_a_public_sibling_or_later_section_is_not_part_of_the_sensitive_field(path, source):
    files = {path: source}
    assert privacy.privacy_flags(files) == []
    assert review.submission_prompt(files) == review.render_prompt(files)


@pytest.mark.parametrize("value", ["test", "x", "development", "${ENV:-body}", "${ENV}x", "${{ secrets.PHONE }} suffix"])
@pytest.mark.parametrize("path, pattern", [
    ("entry.yaml", '- name: PHONE_NUMBER\n  value: ["@M"]'),
    ("entry.yml", '- campo: phone_number\n  valor: "@M"'),
    ("entry.json", '{"name":"phone_number","value":"@M"}'),
    ("entry.toml", '[[form]]\nname="phone_number"\nvalue="@M"'),
])
def test_filled_records_cannot_pass_as_indirect_references(path, pattern, value):
    files = {path: pattern.replace("@M", value)}
    assert privacy.privacy_flags(files) == [
        {"path": path, "line": pattern.count("\n") + 1, "rule": "sensitive_assignment"}]
    with pytest.raises(ValueError, match="privacidade"):
        review.submission_prompt(files)


@pytest.mark.parametrize("value", ["test", "example", "00000000", "x", "${FALLBACK:-test}", "${FIELD}-suffix"])
@pytest.mark.parametrize("path", ["docs/fields.md", "docs/requests.md"])
def test_explicit_authorization_values_never_become_public_placeholders(path, value):
    template, line = CASES[path]
    files = {path: template.replace("@M", value)}
    assert privacy.privacy_flags(files) == [
        {"path": path, "line": line, "rule": "sensitive_assignment"}]
    with pytest.raises(ValueError, match="privacidade"):
        review.submission_prompt(files)


def test_an_empty_mapping_member_does_not_capture_the_next_yaml_list_item():
    files = {"contact.yaml": "display:\n  - phone_number:\n  - public"}
    assert review.submission_prompt(files) == review.render_prompt(files)


def test_a_second_yaml_field_after_a_wrapped_sequence_is_checked_independently():
    marker = uuid4().hex
    pattern = 'contact: {phone_number: [\n  "${PHONE}",\n  "<redacted>"], chave_pix: "@M"}'
    assert privacy.privacy_flags({"data.yaml": pattern.replace("@M", "${PIX}")}) == []
    assert privacy.privacy_flags({"data.yaml": pattern.replace("@M", marker)}) == [
        {"path": "data.yaml", "line": 3, "rule": "sensitive_assignment"}]
