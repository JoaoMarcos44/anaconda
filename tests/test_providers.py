"""Both official clients answer through one interface, with the same checks on what comes back."""
import ast
import importlib.resources
from pathlib import Path
from uuid import uuid4

import pytest

from anaconda_harness import claude_code, codex, patch_prompt, prompt_privacy, providers, review
from anaconda_harness.provenance import Reply
from anaconda_harness.review import AUDIT_PROVIDERS, DEFAULT_MODELS, DESTINATIONS, ProviderError

FILES = {"src/app.py": "value = 1\n"}
FOCUS = {"skill": "code-review", "case_focus": {"hypothesis": "h", "contract": "c"}}


@pytest.mark.parametrize("name,module", [("codex", codex), ("claude-code", claude_code)])
@pytest.mark.parametrize("template", [
    "senha={}", "Meu CPF: {}", "curl -u demo:{}", "[privado]{}[/privado]", "/private {}",
    "Operator request:\nphone={}", "Who calls total?\nAPI_KEY = {}", "user,password\nana,{}",
])
@pytest.mark.parametrize("direct", [True, False])
def test_raw_prompts_stop_before_the_client_or_any_execution_metadata(monkeypatch, name, module, template, direct):
    marker = uuid4().hex
    text = template.format(marker)
    model = DEFAULT_MODELS[name]

    def unexpected(*args, **kwargs):
        pytest.fail("a sensitive prompt reached the client")

    monkeypatch.setattr(module, "begin", unexpected)
    monkeypatch.setattr(module, "verified_binary", unexpected)
    if not direct:
        monkeypatch.setattr(module, "complete", unexpected)
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        if not direct:
            providers.get(name).complete(text, model, authorized=True)
        elif module is codex:
            codex.native(text, model, False)
        else:
            claude_code.complete(text, model, authorized=True)
    assert marker not in str(error.value)


def test_validated_sources_keep_exact_bytes_and_concatenation_rechecks_the_prompt(monkeypatch, tmp_path):
    from anaconda_harness.chat_context import ChatSettings, SourceContext
    from anaconda_harness.chat_prompt import Prompt

    reference = 'api_key = os.getenv("KEY")'
    sources = {"src/app.py": reference}
    settings = ChatSettings()
    sent = []

    def record(prompt, model, **options):
        sent.append(review.input_bytes(prompt))
        return Reply("ok", {}, {})

    monkeypatch.setattr(claude_code, "complete", record)
    providers.get("claude-code").audit(sources, "m", authorized=True)
    assert sent == [claude_code.audit_prompt(sources).encode("utf-8")]
    patch = patch_prompt.build_request("Improve docs", sources, {}, "", True)
    providers.get("claude-code").complete(patch, "m", authorized=True)
    assert sent[-1] == patch.encode("utf-8")
    monkeypatch.setattr(codex, "complete", lambda prompt, model, blue, **options: (record(prompt, model).text, None))
    context = SourceContext(None, tuple(sources), reference)
    request = Prompt(settings.instructions, context, [{"role": "user", "content": "Explain."}])
    request.submit(settings, data_dir=tmp_path)
    assert sent[-1] == request.text.encode("utf-8")
    assert len(sent) == 3 and all(reference.encode() in wire or b"api_key = os.getenv" in wire for wire in sent)
    for original in (patch, request.text, sent[0].decode("utf-8")):
        with pytest.raises(prompt_privacy.SensitivePrompt):
            review.input_bytes(original + "\nsenha=" + uuid4().hex)


def test_unchecked_custom_source_stops_before_receipt(monkeypatch, tmp_path):
    from anaconda_harness.chat_context import ChatSettings, SourceContext
    from anaconda_harness.chat_prompt import Prompt

    marker = uuid4().hex
    monkeypatch.setattr(codex, "complete", lambda *a, **kw: pytest.fail("a credential left the harness"))
    source = SourceContext(None, ("app.py",), f'password = "{marker}"')
    request = Prompt("Explain", source, [{"role": "user", "content": "Explain."}])
    with pytest.raises(ValueError) as error:
        request.submit(ChatSettings(), data_dir=tmp_path)
    assert marker not in str(error.value)
    assert not list(tmp_path.iterdir())


def test_every_selectable_provider_has_an_adapter():
    assert list(providers.PROVIDERS) == list(DEFAULT_MODELS)
    for name, provider in providers.PROVIDERS.items():
        assert providers.get(name) is provider and provider.name == name
        assert provider.client == AUDIT_PROVIDERS[name] and provider.destination == DESTINATIONS[name]
        capabilities = provider.capabilities()
        assert provider.reports_model is (capabilities["conversation"]["identity_check"] == "response")


@pytest.mark.parametrize("name", ["", "claude", "codex-exec", "openai"])
def test_an_unknown_provider_never_falls_back_to_another_one(name):
    with pytest.raises(ValueError, match="Choose a provider from codex, claude-code"):
        providers.get(name)


@pytest.mark.parametrize("chosen", [
    {}, {"effort": "high"}, {"deadline": 5.0}, {"schema": Path("schema.json")},
    {"effort": "low", "deadline": 0.0, "schema": Path("schema.json")},
])
def test_codex_receives_only_the_options_that_were_chosen(monkeypatch, chosen):
    calls = []

    def complete(prompt, model, blue, *, execution, **options):
        calls.append((prompt, model, blue, options))
        execution["client"] = "codex-exec"
        return "answer", {"input_tokens": 3}

    monkeypatch.setattr(codex, "complete", complete)
    reply = providers.get("codex").complete("question", "m", authorized=False, blue=True, **chosen)
    assert calls == [("question", "m", True, chosen)]
    assert (reply.text, reply.usage, reply.execution["client"]) == ("answer", {"input_tokens": 3}, "codex-exec")
    assert reply.execution["identity_status"] == "unreported"


@pytest.mark.parametrize("authorized", [True, False])
def test_claude_code_receives_the_consent_of_the_caller(monkeypatch, authorized):
    seen = []
    monkeypatch.setattr(claude_code, "complete", lambda prompt, model, **options: (
        seen.append((prompt, model, options)), Reply("answer", None, {"reported_model": "m"}))[1])
    reply = providers.get("claude-code").complete("question", "m", authorized=authorized, schema=Path("schema.json"))
    assert seen == [("question", "m", {"authorized": authorized, "retries": 2})]
    assert reply.execution["identity_status"] == "matched"


def test_claude_code_itself_refuses_a_prompt_without_consent(monkeypatch):
    monkeypatch.setattr(claude_code, "verified_binary", lambda: pytest.fail("client started"))
    for call in (lambda p: p.complete("question", DEFAULT_MODELS["claude-code"], authorized=False),
                 lambda p: p.audit(FILES, DEFAULT_MODELS["claude-code"], authorized=False)):
        with pytest.raises(ValueError, match="Autorize explicitamente"):
            call(providers.get("claude-code"))


@pytest.mark.parametrize("option", [{"blue": True}, {"effort": "high"}])
def test_claude_code_refuses_a_choice_it_would_have_to_ignore(monkeypatch, option):
    monkeypatch.setattr(claude_code, "complete", lambda *a, **kw: pytest.fail("sent"))
    with pytest.raises(ValueError, match="Claude Code does not take"):
        providers.get("claude-code").complete("question", "m", authorized=True, **option)


@pytest.mark.parametrize("name,module", [("codex", codex), ("claude-code", claude_code)])
def test_an_empty_reply_is_refused_from_either_client(monkeypatch, name, module):
    monkeypatch.setattr(module, "complete", lambda *a, **kw: ("  ", None) if module is codex else Reply("  "))
    monkeypatch.setattr(module, "review", lambda *a, **kw: Reply(""))
    provider = providers.get(name)
    for call in (lambda: provider.complete("question", "m", authorized=True),
                 lambda: provider.audit(FILES, "m", authorized=True)):
        with pytest.raises(ProviderError) as error:
            call()
        assert error.value.kind == "invalid_response"


def test_the_measured_audit_prompt_is_the_text_that_is_sent(monkeypatch):
    sent = []
    monkeypatch.setattr(claude_code, "complete", lambda prompt, model, **options: (
        sent.append(prompt), Reply("answer", None, {}))[1])
    provider = providers.get("claude-code")
    provider.audit(FILES, "m", authorized=True, **FOCUS)
    assert sent == [provider.audit_prompt(FILES, **FOCUS)]


def test_only_a_client_that_can_name_the_model_reaches_an_audit(monkeypatch):
    monkeypatch.setattr(codex, "native", lambda *a, **kw: pytest.fail("client started"))
    providers.get("claude-code").require_audit()
    for call in (providers.get("codex").require_audit,
                 lambda: providers.get("codex").audit(FILES, DEFAULT_MODELS["codex"], authorized=True)):
        with pytest.raises(ProviderError) as error:
            call()
        assert error.value.kind == "model_unverified" and error.value.execution["provider_calls"] == 0


def test_no_other_module_sends_a_prompt_to_a_client():
    """A new feature that sends goes through the interface, where the reply is checked."""
    sends = {"complete", "review", "native"}
    direct = []
    for source in importlib.resources.files("anaconda_harness").iterdir():
        if not source.name.endswith(".py") or source.name in {"providers.py", "codex.py", "claude_code.py"}:
            continue
        for node in ast.walk(ast.parse(source.read_bytes())):
            if (isinstance(node, ast.Attribute) and node.attr in sends and isinstance(node.value, ast.Name)
                    and node.value.id in {"codex", "claude_code"}):
                direct.append(f"{source.name}:{node.lineno}")
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] in {"codex", "claude_code"}:
                direct += [f"{source.name}:{node.lineno}" for name in node.names if name.name in sends]
    assert direct == []
