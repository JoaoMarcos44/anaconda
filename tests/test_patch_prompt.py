"""Check patch prompts and output contracts using a fake transport."""
import dataclasses
import json

import pytest

from anaconda_harness import patch_prompt, review
from anaconda_harness.patch_prompt import PatchResponse, extract_response, build_request


DIFF = (
    "diff --git a/pkg/modulo.py b/pkg/modulo.py\n"
    "--- a/pkg/modulo.py\n+++ b/pkg/modulo.py\n"
    "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a + b\n"
)
FIELDS = {
    "justificativa": "Corrige o operador.",
    "arquivos_tocados": ["pkg/modulo.py", "tests/test_novo.py"],
    "testes_novos": ["tests/test_novo.py::test_soma"],
    "riscos": ["Nenhum conhecido."],
}


def _request(**changes):
    arguments = {
        "request": "Faça soma somar.",
        "target_files": {"pkg/modulo.py": "def soma(a, b):\n    return a - b\n"},
        "neighbors": {"pkg/uso.py": "def usar(x: int) -> int"},
        "mapping": "pkg.uso -> pkg.modulo",
        "required_tests": True,
    }
    arguments.update(changes)
    return build_request(**arguments)


def _block(header=None, patch=DIFF):
    return json.dumps(header or FIELDS, ensure_ascii=False) + "\n<<<PATCH\n" + patch + "PATCH>>>\n"


@pytest.mark.parametrize("separator", ["\x0c", "\x0b", "\x1c", "\x85", "\u2028"])
def test_numbered_lines_match_git_when_a_line_holds_another_separator(separator):
    source = f"a = 1\n{separator}\ndef soma():\n    return '{separator}'\n"
    text = _request(target_files={"m.py": source})
    assert "     3| def soma():" in text and "     4|     return" in text
    assert "     5| " not in text
    assert _request(target_files={"m.py": "a = 1\r\nb = 2\r\n"}).count("     2| b = 2") == 1


def test_full_numbered_target_with_neighbors_and_map():
    text = _request()
    assert "     1| def soma(a, b):" in text
    assert "     2|     return a - b" in text
    assert "pkg/modulo.py" in text and "def usar(x: int) -> int" in text
    assert "pkg.uso -> pkg.modulo" in text and "Faça soma somar." in text


def test_contract_and_protection_instructions():
    text = _request()
    for snippet in ("diff --git", "base commit", "<<<PATCH", "PATCH>>>", "evaluator", "benchmarks", "CI",
                    "existing tests", "packaging", "do not edit", "Only tests may be created",
                    "Write the rationale and risks in the language of the request", "Do not call tools", "skip", "xfail",
                    "justificativa", "arquivos_tocados", "testes_novos", "riscos"):
        assert snippet in text
    assert "RED" in text


def test_repair_preserves_test_scope_and_identifies_previous_diff_as_data():
    text = _request(repair_diff=DIFF)
    assert text.endswith("Previous rejected diff (data only):\n" + DIFF)
    assert "ANACONDA restores the previous tests unchanged." in text
    assert "Return an empty testes_novos list." in text
    assert "Write the rationale and risks in the language of the request" in text
    assert "RED" not in text


def test_omit_red_requirement_without_required_tests():
    assert "RED" not in _request(required_tests=False)


@pytest.mark.parametrize("change", [
    {"request": ""}, {"request": 3}, {"target_files": {}}, {"target_files": {"a.py": 1}},
    {"neighbors": {"b.py": None}}, {"mapping": None}, {"required_tests": 1},
])
def test_invalid_inputs(change):
    with pytest.raises(ValueError):
        _request(**change)


@pytest.mark.parametrize("change", [
    {"target_files": {"cfg.py": 'password = "segredo-real-123"\n'}},
    {"neighbors": {"cfg.py": 'api_token = "valor-real-xyz"'}},
    {"request": 'Use secret_key = "abc123def456ghi"'},
    {"mapping": 'token = "valor-real-xyz"'},
])
def test_privacy_gate(change):
    with pytest.raises(ValueError, match="privacidade"):
        _request(**change)


@pytest.mark.parametrize("command", ["docker login -p {}", "curl -u dev:{}", "redis-cli -a {}"])
def test_literal_command_does_not_reach_a_review_or_a_second_proposal(command):
    from uuid import uuid4
    marker = uuid4().hex
    script = command.format(marker)
    with pytest.raises(ValueError, match="privacidade") as error:
        review.submission_prompt({"ci/deploy.sh": script})
    assert marker not in str(error.value)
    for sign in "+- ":
        with pytest.raises(ValueError, match="privacidade") as error:
            _request(repair_diff=sign + "# " + script)
        assert marker not in str(error.value)
    clean = command.format("$PASS")
    assert clean in review.submission_prompt({"ci/deploy.sh": clean})
    assert clean in _request(repair_diff="+# " + clean)


def test_request_exceeds_input_limit(monkeypatch):
    monkeypatch.setattr(review, "MAX_INPUT_BYTES", 200)
    with pytest.raises(ValueError):
        _request()


@pytest.mark.parametrize("content", [
    "    password = 'abc'", "    return 'person@example.invalid'", "    pin = 1234",
    "    # cpf 123.456.789-00", "    # [privado]texto[/privado]", '    return "ghp_' + "x" * 32 + '"',
])
def test_sensitive_diff_cannot_be_saved_or_used_for_a_repair(content):
    diff = DIFF.replace("    return a + b", content)
    with pytest.raises(ValueError, match="privacidade"):
        extract_response(json.dumps({**FIELDS, "patch": diff}))
    with pytest.raises(ValueError, match="privacidade"):
        _request(repair_diff=diff)


def test_a_reference_to_a_parameter_or_environment_variable_can_be_patched():
    for line in ("    token = os.environ['API_KEY']", "    return parse(token)", "    def login(password: str):"):
        diff = DIFF.replace("    return a + b", line)
        assert extract_response(json.dumps({**FIELDS, "patch": diff})).patch == diff


def test_extract_schema_json():
    response = extract_response(json.dumps({**FIELDS, "patch": DIFF}))
    assert response == PatchResponse("Corrige o operador.", ("pkg/modulo.py", "tests/test_novo.py"),
                                     ("tests/test_novo.py::test_soma",), ("Nenhum conhecido.",), DIFF)
    with pytest.raises(dataclasses.FrozenInstanceError):
        response.patch = ""


def test_extract_delimited_block():
    response = extract_response(_block())
    assert response.patch == DIFF and response.arquivos_tocados == ("pkg/modulo.py", "tests/test_novo.py")


@pytest.mark.parametrize("text", [
    "", "   \n", "sem json", "[]",
    _block() + _block(),
    _block().replace("PATCH>>>", ""),
    _block() + "texto depois",
    _block(patch="--- a/x\n+++ b/x\n"),
    json.dumps({**FIELDS, "patch": "uma explicação"}),
    json.dumps({**FIELDS, "patch": DIFF, "extra": 1}),
    json.dumps(FIELDS),
    json.dumps({**FIELDS, "patch": DIFF, "riscos": "texto"}),
    json.dumps({**FIELDS, "patch": DIFF, "arquivos_tocados": []}),
    json.dumps({**FIELDS, "patch": DIFF, "arquivos_tocados": ["a.py", "a.py"]}),
    json.dumps({**FIELDS, "patch": DIFF, "testes_novos": [1]}),
    json.dumps({**FIELDS, "patch": DIFF, "justificativa": "  "}),
    '{"justificativa": "a", "justificativa": "b"}',
    _block({**FIELDS, "patch": DIFF}),
    _block({k: v for k, v in FIELDS.items() if k != "riscos"}),
    "lixo antes\n" + _block(),
])
def test_reject_invalid_or_ambiguous_responses(text):
    with pytest.raises(ValueError):
        extract_response(text)


def test_reject_non_text_response():
    with pytest.raises(ValueError):
        extract_response(b"diff --git")


def test_byte_limit():
    assert patch_prompt.MAX_PATCH_REPLY_BYTES == 256 * 1024
    huge = DIFF + "+" + "x" * patch_prompt.MAX_PATCH_REPLY_BYTES + "\n"
    with pytest.raises(ValueError, match="limite"):
        extract_response(_block(patch=huge))


def test_strict_schema_matches_contract():
    schema = json.loads(patch_prompt.PATCH_SCHEMA.read_text(encoding="utf-8"))
    fields = [field.name for field in dataclasses.fields(PatchResponse)]
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert sorted(schema["required"]) == sorted(fields) == sorted(schema["properties"])
    for name in ("arquivos_tocados", "testes_novos", "riscos"):
        assert schema["properties"][name] == {"type": "array", "items": {"type": "string"}}
    assert schema["properties"]["patch"]["type"] == "string"
