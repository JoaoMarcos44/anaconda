import json

import pytest

from anaconda_harness.review import render_prompt, submission_prompt

FILES = {"a.py": "x = 1\n"}
MARCA = "(a verificar): "


def test_lentes_saem_da_hipotese_do_operador_como_texto_puro():
    focus = {"hypothesis": "h", "contract": "c", "lentes": "L1\nL2"}
    prompt = render_prompt(FILES, case_focus=focus)
    antes, depois = prompt.rsplit(MARCA, 1)
    assert "L1\nL2" in antes
    assert "Orientação de lentes do harness" in antes
    assert json.loads(depois) == {"hypothesis": "h", "contract": "c"}
    assert focus == {"hypothesis": "h", "contract": "c", "lentes": "L1\nL2"}


def test_so_lentes_nao_emite_linha_do_operador():
    prompt = render_prompt(FILES, case_focus={"lentes": "L1\nL2"})
    assert "L1\nL2" in prompt
    assert "Hipótese e contrato" not in prompt


def test_segredo_nas_lentes_continua_barrado_pela_privacidade():
    segredo = "AKIA" + "ABCDEFGHIJKLMNOP"
    with pytest.raises(ValueError, match="privacidade"):
        submission_prompt(FILES, case_focus={"lentes": "L1\n" + segredo})
