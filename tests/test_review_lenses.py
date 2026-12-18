import json

import pytest

from anaconda_harness.review import render_prompt, submission_prompt

FILES = {"a.py": "x = 1\n"}
MARKER = "(a verificar): "


def test_lenses_separate_from_operator_hypothesis_as_plain_text():
    focus = {"hypothesis": "h", "contract": "c", "lentes": "L1\nL2"}
    prompt = render_prompt(FILES, case_focus=focus)
    before, after = prompt.rsplit(MARKER, 1)
    assert "L1\nL2" in before
    assert "Orientação de lentes do harness" in before
    assert json.loads(after) == {"hypothesis": "h", "contract": "c"}
    assert focus == {"hypothesis": "h", "contract": "c", "lentes": "L1\nL2"}


def test_lenses_alone_omit_operator_line():
    prompt = render_prompt(FILES, case_focus={"lentes": "L1\nL2"})
    assert "L1\nL2" in prompt
    assert "Hipótese e contrato" not in prompt


def test_privacy_still_blocks_secret_in_lenses():
    secret = "AKIA" + "ABCDEFGHIJKLMNOP"
    with pytest.raises(ValueError, match="privacidade"):
        submission_prompt(FILES, case_focus={"lentes": "L1\n" + secret})
