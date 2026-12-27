"""A name that has only spaces is ordinary data. It used to end the console with IndexError."""
from __future__ import annotations

import pytest

from anaconda_harness import patch_prompt, privacy, prompt_privacy
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import console

BLANKS = [" ", "   ", "\t", "\u00a0", "\u3000", "\x1c", "\u2028"]
SHAPES = ['{{"name": "{}", "value": 3}}', "dict(name='{}', value=field)", '<input name="{}" value="x">',
          'message = ("type: {}" "url")\nvalue = 1', "- key: '{}'\n  value: blue", 'id = "{}"\nvalor = "azul"']


@pytest.mark.parametrize("blank", BLANKS)
@pytest.mark.parametrize("shape", SHAPES)
def test_a_blank_name_is_not_a_credential_and_does_not_stop_the_check(shape, blank):
    text = shape.format(blank)
    assert privacy.privacy_flags({"form.py": text}) == []
    assert not prompt_privacy.sensitive(text)
    assert not patch_prompt.sensitive_diff(text)


@pytest.mark.parametrize("blank", BLANKS)
@pytest.mark.parametrize("record", ['{"name":"API_KEY","value":"R82e44cA71"}', '{"name":" API_KEY ","value":"R82e44cA71"}',
                                    '{"value":"R82e44cA71","key":"\tdb password "}'])
def test_a_blank_name_does_not_hide_the_credential_after_it(blank, record):
    text = f'{{"name": "{blank}", "value": 3}}\n{record}'
    assert privacy.privacy_flags({"form.py": text}) == [{"path": "form.py", "line": 2, "rule": "sensitive_assignment"}]
    assert prompt_privacy.sensitive(text)


@pytest.mark.parametrize("command", ["/analisar", "/privacidade", "/buscar form", "o que faz form()?"])
def test_the_console_stays_open_in_a_project_with_a_blank_name(tmp_path, monkeypatch, command):
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "repo"
    fixture_repository(repo, {"form.py": 'def form(field):\n    return dict(name=" ", value=field)\n'}, "form")
    _, out, err, _ = console(repo, tmp_path / "profile", [command, "/versao", "/sair"])
    assert "Goodbye." in out and "Traceback" not in out + err and "index out of range" not in out + err
