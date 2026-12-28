"""A smaller context must not introduce new lines through a later import restoration."""
from dataclasses import replace

import pytest

from anaconda_harness import chat_context, chat_prompt
from anaconda_harness.policy import ScopePolicy


PATH = "shop/app.py"
LINES = {1: "from shop import invoice", 2: "def report():", 3: "    return invoice()",
         4: "# " + "notes " * 50, 5: "# " + "padding " * 50}


def _block(revision, numbers, **options):
    data = {"path": PATH, "lines": [(n, LINES[n]) for n in numbers]}
    return chat_context.SourceContext(revision, (PATH,), chat_context._numbered_source("alvo", data),
                                      numbers, **options)


@pytest.mark.parametrize("factory", [False, True], ids=["chain", "refit"])
@pytest.mark.parametrize("approved", [False, True], ids=["not-confirmed", "listed-import"])
def test_a_second_reduction_cannot_add_a_previously_unconfirmed_import(tmp_path, factory, approved):
    revision = chat_context.Revision(tmp_path, tmp_path, "1" * 40, ".", tmp_path / "profile", ScopePolicy())
    imports = ((PATH, (1,)),)
    small = _block(revision, (1, 2, 3))
    middle = _block(revision, (2, 3, 4), base_context=small, restorable=imports)
    full = _block(revision, (2, 3, 4, 5), restorable=imports if approved else ())
    full = replace(full, fit_factory=lambda _: middle) if factory else replace(full, base_context=middle)
    assert small.size_bytes < middle.size_bytes < full.size_bytes
    assert chat_prompt._within_confirmed(small, middle)

    messages = chat_prompt._messages([], "Explain report()")
    prompt = chat_prompt.Prompt("rules", full, messages)
    budget = chat_prompt.Prompt("rules", small, messages).size()
    used = prompt.fit_history([], budget)
    assert used == len(prompt.text.encode("utf-8"))
    assert (LINES[1] in prompt.text) is approved
    assert chat_prompt._within_confirmed(prompt.sources, full)
    assert (used <= budget) is approved
    assert chat_prompt._within_confirmed(middle, full) is approved
    if approved:
        assert prompt.sources is small and used == budget
    else:
        assert prompt.sources is full
        assert prompt.fit_history([], budget) > budget
        assert LINES[1] not in prompt.text
