"""Masked Markdown is safe to discuss. An actual value still blocks the entire message."""
from uuid import uuid4

import pytest

from anaconda_harness import prompt_privacy


@pytest.mark.parametrize("label", ["**Senha**", "**Password:**", "### API key", "- `DB_PASSWORD`", "__Senha__"])
@pytest.mark.parametrize("fence", ["```", "~~~~"])
@pytest.mark.parametrize("content", ["{}", "<redacted>\n{}", "{}\n<redacted>"])
@pytest.mark.parametrize("closed", [True, False])
def test_named_fences_reject_each_value_including_text_after_a_mask(label, fence, content, closed):
    marker = uuid4().hex
    body = content.format(marker)
    suffix = "\n" + fence if closed else ""
    text = f"Here\n{label}\n\n{fence}text\n{body}{suffix}"
    result = prompt_privacy.reply(text)
    assert result.get("answer_withheld") is True and marker not in repr(result)
    with pytest.raises(prompt_privacy.SensitivePrompt) as exc:
        prompt_privacy.check(text)
    assert marker not in str(exc.value)


@pytest.mark.parametrize("label", ["**Senha:**", "*Password:*", "**`Password`:**", "___API key:___", "**Senha**:"])
@pytest.mark.parametrize("mask", ["<redacted>", "`<redacted>`"])
def test_an_entirely_hidden_field_does_not_block_the_original_answer(label, mask):
    text = f"Example\n{label} {mask}\nDone."
    assert prompt_privacy.reply(text) == {"answer": text}
    prompt_privacy.check(text)
    marker = uuid4().hex
    for unsafe in (f"{label} {marker}", f"{label} {mask}{marker}", f"{text}\nsenha={marker}"):
        assert prompt_privacy.sensitive(unsafe) and marker not in repr(prompt_privacy.reply(unsafe))


@pytest.mark.parametrize("text", [
    "### Password reset\n```text\nPress Enter\n```",
    "### Exemplos\n~~~python\nprint('Hello')\n~~~",
    "## Senha\n```\n<redacted>\n```",
    "## Password\n~~~text\n<redacted>\n~~~\n\nOrdinary notes.",
    "### API key\n\nRotate the key every month.",
    "How do I change my **password**?\n```text\nDocumentation\n```",
])
def test_unrelated_examples_and_completely_redacted_blocks_remain_visible(text):
    assert prompt_privacy.reply(text) == {"answer": text}
