"""Exercise real chat, receipts and copy with synthetic text returned by either adapter."""
from hashlib import sha256
from uuid import uuid4

import pytest

from anaconda_harness import cli, clipboard, i18n, ledger, prompt_privacy, providers, terminal
from anaconda_harness.provenance import Reply
from anaconda_harness.review import DEFAULT_MODELS


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("lang, heading, field, warning, copy, chat", [
    ("pt", "Campo | Valor", "Senha", "dados sensíveis", "/copiar", "conversa"),
    ("en", "Field | Value", "Password", "sensitive data", "/copy", "chat"),
])
@pytest.mark.parametrize("style", ["plain", "table", "quoted", "inline"])
def test_sensitive_answer_never_reaches_a_second_turn_or_export(
        provider, lang, heading, field, warning, copy, chat, style, monkeypatch, tmp_path, capsys):
    secret, public = ("sample" + uuid4().hex for _ in range(2))
    template = {
        "plain": f"{field}: {{}}",
        "table": f"{heading}\n--- | ---\n{field} | {{}}",
        "quoted": f"| {heading} |\n| :--- | ---: |\n| `{field}` | {{}} |",
        "inline": f"**`{field}`**: {{}}",
    }[style]
    answer = template.format(secret)
    baseline = public + "\n" + template.format("<redacted>")
    prompts, copies, results = [], [], []
    replies = iter([baseline, answer, "OK", answer])

    def complete(prompt, model, *args, **options):
        prompts.append(prompt)
        usage = {"output_tokens": 7, "note": secret}
        if provider == "codex":
            options["execution"]["debug"] = secret
            return next(replies), usage
        return Reply(next(replies), usage, {"reported_model": model, "debug": secret})

    monkeypatch.setattr(providers.codex if provider == "codex" else providers.claude_code, "complete", complete)
    monkeypatch.setattr(clipboard, "copy", lambda text: copies.append(text) or True)
    profile = tmp_path / "profile"
    state = terminal.Session(data_dir=profile, repo=tmp_path, provider=provider, model=DEFAULT_MODELS[provider])
    with i18n.using(lang):
        state.ask("A?", authorized=True)
        state.execute(copy)
        assert public in capsys.readouterr().out and copies == [clipboard.clean(baseline)]
        state.ask("B?", authorized=True)
        shown = capsys.readouterr()
        assert warning in shown.out.lower() and secret not in shown.out + shown.err
        assert not state.last_answer and state.chat.history == [("A?", baseline)]
        assert [(q, a) for q, a, _ in state.transcript] == [("A?", baseline)]
        with pytest.raises(ValueError, match="no answer"):
            state.execute(copy)
        destination = tmp_path / "answer.md"
        with pytest.raises(ValueError, match="no answer"):
            state.execute(f'{copy} "{destination}"')
        assert len(copies) == 1 and not destination.exists()
        state.execute(f"{copy} {chat}")
        assert public in copies[-1] and secret not in copies[-1] and "B?" not in copies[-1]
        state.execute(f'{copy} {chat} "{destination}"')
        assert destination.read_text(encoding="utf-8") == copies[-1]
        state.ask("C?", authorized=True)
        assert public in prompts[2] and secret not in prompts[2] and "B?" not in prompts[2]
        assert cli.main(["--prompt", "D?", "--authorized", "--provider", provider,
                         "--ledger-dir", str(profile), "--format", "json"], on_json=results.append) == 0
    assert results[0]["answer_withheld"] and secret not in repr(results)
    receipts = ledger.recent_attempts(profile)
    assert len(receipts) == 4 and all(row["kind"] == "conversation" and row["state"] == "completed" for row in receipts)
    digest = sha256(answer.encode()).hexdigest()
    assert sum(row["provider_execution"]["response_sha256"] == digest for row in receipts) == 2
    assert all(row["provider_execution"]["usage"] == {"output_tokens": 7} for row in receipts)
    for path in profile.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for value in (secret, public):
                assert all(value.encode(encoding) not in data for encoding in ("utf-8", "utf-16le", "utf-16be"))


@pytest.mark.parametrize("text", [
    "token | None", "secret |= new\nreturn secret", "Como trocar **`Senha`**?",
    "Where is **`Password`** checked?", "Field | Value\n--- | ---\n`Status` | on",
    "Campo | Valor\n--- | ---\nEstado | ativo\n`Senha` | `<redacted>`",
])
def test_public_markdown_and_code_stay_unchanged(text):
    assert prompt_privacy.reply(text) == {"answer": text}


@pytest.mark.parametrize("label", [
    "foo`CPF`: ", "x`API key`: ", "``Password``: ", "**`Senha`**: <redacted>.",
    "Campo | Valor\n:--- | ---:\nVersão | 2\n**`Senha`** | ",
])
def test_markdown_never_hides_a_supplied_value(label):
    marker = uuid4().hex
    result = prompt_privacy.reply(label + marker)
    assert result.get("answer_withheld") and marker not in repr(result)
