"""Secrets used as literal configuration defaults must stay out of both sides of a diff."""
import json
from uuid import uuid4

import pytest

from anaconda_harness import patch_prompt, privacy, prompt_privacy, review


EXPOSED = [
    ("deploy.yml", "TOKEN: ${{ secrets.API_KEY || 'MARK' }}"),
    ("deploy.yml", 'TOKEN: ${{ vars.FALLBACK || "MARK" }}'),
    ("build.yml", "  - run: echo ${{ secrets['APP_KEY'] || 'MARK' }}"),
    ("activity.log", "${{ secrets.OTHER || 'MARK' }}"),
    ("build.yml", "TOKEN: ${{ secrets.PRIMARY || secrets.SECONDARY || 'MARK' }}"),
    ("deploy.yml", "TOKEN: ${{\n  vars.DEFAULT ||\n  'MARK'\n}}"),
    ("cfg.json", "{\"api_key\": \"${{ vars.KEY || 'MARK' }}\"}"),
    ("config.env", "DB_PASSWORD=${{ vars.PASSWORD || 'MARK' }}"),
    ("app.py", "# export API_KEY=${{ secrets.KEY || 'MARK' }}"),
    ("cmd.md", "use TOKEN=\"${{ secrets.KEY || 'MARK' }}\""),
    ("deploy.yml", "password: \"{{ my_pass | default('MARK') }}\""),
    ("deploy.yml", "password: \"{{ my_pass | d('MARK', true) }}\""),
    ("deploy.yml", "password: \"{{ my_pass or 'MARK' }}\""),
    ("deploy.yml", "password: \"{{ my_pass | default('MARK') | trim }}\""),
    ("deploy.yml", "token: \"{{ default 'MARK' .Values.recovery }}\""),
    ("deploy.yml", "password: \"{{ .Values.other | default 'MARK' | quote }}\""),
    ("config.ini", "credential=\"{{ other | default('MARK', true) }}\""),
    ("tmpl.j2", "{{ db.password | default(\"MARK\") }}"),
    ("tmpl.j2", "{{ db.password | default(\n'MARK'\n) }}"),
    ("tmpl.j2", "{{ person.cpf | d('MARK') }}"),
    ("tmpl.j2", "{{ csrf_token or 'MARK' }}"),
    ("app.properties", "spring.datasource.password=${DB_PASSWORD:MARK}"),
    ("app.properties", "spring.datasource.password=${DB_VALUE:MARK}"),
    ("app.properties", "db.value=${database.password:MARK}"),
    ("app.yaml", "  password: ${DB_PASS:MARK}"),
    ("app.yaml", "  secret: ${KEY:-MARK}"),
    ("app.yaml", "  token: '${OLD:-MARK}'"),
    ("app.yaml", "  key: ${DB_PASSWORD:=MARK}"),
    ("app.py", "cmd = '${DB_PASSWORD:-MARK}'"),
    ("app.env", 'DB_PASSWORD="${LOCAL_KEY:-MARK}"'),
    ("run.sh", 'export DB_PASSWORD="${OTHER-MARK}"'),
    ("run.sh", 'export API_KEY="${KEY:-${BACKUP}-MARK}"'),
]


def change(path, before, after):
    old = before.splitlines()
    new = after.splitlines()
    lines = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}",
             f"@@ -1,{len(old)} +1,{len(new)} @@"]
    return "\n".join(lines + ["-" + line for line in old] + ["+" + line for line in new]) + "\n"


@pytest.mark.parametrize("path, template", EXPOSED)
def test_source_marks_only_the_line_holding_the_default(path, template):
    value = "Demo26" + uuid4().hex
    source = template.replace("MARK", value)
    expected = source.count("\n", 0, source.index(value)) + 1
    for newline in ("\n", "\r\n", "\r"):
        assert privacy.privacy_flags({path: source.replace("\n", newline)}) == [
            {"path": path, "line": expected, "rule": "sensitive_assignment"}]


@pytest.mark.parametrize("path, template", EXPOSED)
def test_replacing_or_deleting_the_default_must_not_export_it(path, template):
    value = "Demo26" + uuid4().hex
    source = template.replace("MARK", value)
    clean = "{}" if path.endswith(".json") else "# omitted"
    for diff in (change(path, clean, source), change(path, source, clean)):
        assert patch_prompt.sensitive_diff(diff)
    for text in (source, json.dumps(source), json.dumps({"log": json.dumps(source)})):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            review.input_bytes(text)
        answer = prompt_privacy.reply(text)
        assert answer["answer_withheld"] is True and value not in repr(answer)


@pytest.mark.parametrize("path, template", [
    ("deploy.yml", "TOKEN: ${{ secrets.API_KEY }}"),
    ("deploy.yml", "TOKEN: ${{ secrets.API_KEY || secrets.SPARE }}"),
    ("deploy.yml", "TOKEN: ${{ secrets.API_KEY || '' }}"),
    ("deploy.yml", "TOKEN: ${{ secrets.API_KEY || '<redacted>' }}"),
    ("deploy.yml", "THEME: ${{ vars.THEME || 'dark' }}"),
    ("deploy.yml", "SECRET: ${OTHER:-${BACKUP}}"),
    ("deploy.yml", "SECRET: ${OTHER:-<redacted>}"),
    ("app.properties", "spring.datasource.password=${DB_PASSWORD}"),
    ("app.properties", "spring.datasource.password=${DB_PASSWORD:}"),
    ("app.properties", "spring.datasource.password=${DB_PASSWORD:${BACKUP}}"),
    ("app.properties", "spring.datasource.password=${DB_PASSWORD:<redacted>}"),
    ("app.properties", "server.port=${SERVER_PORT:8080}"),
    ("app.properties", "spring.application.name=${APP_NAME:anaconda}"),
    ("tmpl.j2", "{{ db.password | default('') }}"),
    ("tmpl.j2", "{{ db.password | default('<redacted>') }}"),
    ("tmpl.j2", "{{ db.password | default(backup) }}"),
    ("tmpl.j2", "{{ config.name | default('demo') }}"),
    ("tmpl.j2", "{{ config.name or 'demo' }}"),
    ("deploy.yml", "theme: \"{{ default 'dark' .Values.theme }}\""),
    ("scripts.sh", 'printf "%s" "${DB_PASSWORD:?required}"'),
    ("scripts.sh", 'printf "%s" "${DB_PASSWORD:0:4}"'),
    ("scripts.sh", 'printf "%s" "${DB_PASSWORD:+present}"'),
])
def test_references_and_non_sensitive_defaults_remain_available(path, template):
    source = template
    assert privacy.privacy_flags({path: source}) == []
    assert not patch_prompt.sensitive_diff(change(path, "# old", source))


@pytest.mark.parametrize("template", [
    "${{ vars.X || 'MARK' }}", "{{ my_pass | default('MARK') }}", "{{ my_pass | d('MARK', true) }}",
    "{{ my_pass or 'MARK' }}", "{{ my_pass | default('MARK') | trim }}",
    "{{ default 'MARK' .Values.recovery }}", "{{ .Values.other | default 'MARK' | quote }}",
    "${LOCAL_KEY:-MARK}", "${LOCAL_KEY:MARK}",
])
@pytest.mark.parametrize("field", ["API_KEY", "TOKEN", "DB_PASSWORD", "GITHUB_TOKEN"])
def test_only_whole_references_and_masked_template_defaults_are_safe(template, field):
    path = "app.yml"
    marker = "Test26" + uuid4().hex
    for quote in ("", '"'):
        for fallback in ("", "<redacted>", "${BACKUP}"):
            masked = template.replace("MARK", fallback)
            safe = f"{field}: {quote}{masked}{quote}"
            assert not privacy.privacy_flags({path: safe})
            assert not patch_prompt.sensitive_diff(change(path, "# old", safe))
            for exposed in (masked + marker, template.replace("MARK", fallback + marker)):
                value = f"{field}: {quote}{exposed}{quote}"
                assert privacy.privacy_flags({path: value}) == [
                    {"path": path, "line": 1, "rule": "sensitive_assignment"}]
                assert patch_prompt.sensitive_diff(change(path, safe, value))
                assert patch_prompt.sensitive_diff(change(path, value, safe))


@pytest.mark.parametrize("reference", [
    "'${OLD:-<redacted>}'", "'${OLD:-}'", '"${OLD:-${BACKUP}-<redacted>}"', '"${OLD:-${BACKUP}-}"',
])
def test_indirect_fallback_with_a_joiner_or_yaml_quotes(reference):
    source = "token: " + reference
    assert not privacy.privacy_flags({"app.yaml": source})
    assert not patch_prompt.sensitive_diff(change("app.yaml", "old", source))
    for marker in ("-private9", uuid4().hex):
        line = source[:-2] + marker + source[-2:]
        assert privacy.privacy_flags({"app.yaml": line}) == [
            {"path": "app.yaml", "line": 1, "rule": "sensitive_assignment"}]
        assert patch_prompt.sensitive_diff(change("app.yaml", source, line))
