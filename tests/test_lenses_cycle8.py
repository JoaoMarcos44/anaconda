"""Cycle 8 lens selection (ssrf_xxe_redirect / desserializacao / segredos): P9, P13 and the cycle-8 classes.

Every class has credited probes (the lens is dropped) and kept-probes (near-misses, the BROKEN twin's flaw in other
syntax, adversarial variants: the lens stays). Synthetic code only; secrets are fake sentinels, hosts example.test.
"""
import time

import pytest

from anaconda_harness import lenses

from tests._lens_cases.cycle8 import CREDITED, JSON_OUTSIDE, KEPT, _GO_LT, _GO_REBUILT


SUFFIXES = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}


def _ids(language: str, code: str, extra: dict[str, str] | None = None) -> list[str]:
    texts = {f"src/caso.{SUFFIXES[language]}": code, **(extra or {})}
    return [l.id for l in lenses.select(texts).lenses]


def _cases(table):
    return [pytest.param(lens, lang, code, id=f"{lens}-{lang}-{n}")
            for (lens, lang), codes in table.items() for n, code in enumerate(codes)]


def test_p9_validated_public_redirect_for_new_sinks():
    """`_redirect_validated` judges any target expression: F-139 (gin) is credited, F-140 is not."""
    def proof(code: str, target: str, line: str) -> bool:
        path = "src/caso.go"
        lines = code.splitlines()
        index = lenses._Index({path: ("go", lines)})
        ctx = lenses._Context("go", lines, [lenses._logic(lines, i) for i in range(len(lines))], code,
                               lenses.lens("ssrf_xxe_redirect"), index, index.code(path), path)
        i = next(n for n, l in enumerate(lines) if line in l)
        return lenses._redirect_validated(ctx, target, i)
    gin = ("\nfunc Register(r *gin.Engine) {\n\tr.POST(\"/logout\", func(c *gin.Context) {\n"
           "\t\tdest, ok := localTarget(c.PostForm(\"next\"))\n\t\tif !ok {\n\t\t\tdest = \"/\"\n\t\t}\n"
           "\t\tc.Redirect(http.StatusSeeOther, dest)\n\t})\n}\n")
    f139 = _GO_LT.replace("{bs}", " || strings.Contains(u.Path, \"\\\\\")").replace("{ret}", _GO_REBUILT) + gin
    f140 = _GO_LT.replace("{bs}", "").replace("{ret}", "\treturn raw, true\n") + gin
    assert proof(f139, "dest", "c.Redirect(")
    assert not proof(f140, "dest", "c.Redirect(")
    assert proof(f139, "localTarget(c.PostForm(\"x\"))", "c.Redirect(")
    assert not proof(f139, "c.PostForm(\"next\")", "c.Redirect(")


# ---------------------------------------------------------------- scale: cycle-8 scans stay inside the budget
def test_cycle8_scales_within_budget():
    blocks = [c for codes in CREDITED.values() for c in codes] + [c for codes in KEPT.values() for c in codes]
    texts = {}
    for n in range(4):
        for (lens, lang), codes in list(CREDITED.items()) + list(KEPT.items()):
            for m, c in enumerate(codes):
                texts[f"src/r{n}/{lens}_{m}_{len(texts)}.{SUFFIXES[lang]}"] = c * 6
    t0 = time.perf_counter()
    choice = lenses.select(texts)
    dt = time.perf_counter() - t0
    assert blocks and not choice.exhausted
    assert dt < 60, dt


# ---------------------------------------------------------------- parametrized runners (keep last)

@pytest.mark.parametrize("lens,language,code", _cases(CREDITED))
def test_cycle8_credit_suppresses(lens, language, code):
    assert lens not in _ids(language, code)


@pytest.mark.parametrize("lens,language,code", _cases(KEPT))
def test_cycle8_near_match_retained(lens, language, code):
    assert lens in _ids(language, code)


@pytest.mark.parametrize("lens,language,code", _cases(JSON_OUTSIDE))
def test_plain_json_outside_deserialization(lens, language, code):
    """Former D1b kept-probes (F-099/100, F-117/118 shapes, decode on the verification-failure path): plain JSON
    decoding is no desserializacao sink after the integration decision above."""
    assert lens not in _ids(language, code)
