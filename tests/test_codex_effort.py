"""Exercise reasoning effort against a simulated, authenticated Codex client."""
import io
import json
from pathlib import Path
import time
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, codex_models
from anaconda_harness.review import ProviderError


ASTRA = "gpt-6.3-astra"
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")


def entry(model=ASTRA, efforts=EFFORTS, default="high"):
    return {"slug": model, "priority": 1, "visibility": "list",
            "supported_reasoning_levels": [{"effort": level} for level in efforts],
            "default_reasoning_level": default}


@pytest.fixture
def client(monkeypatch, tmp_path):
    state = {"entries": [entry()], "catalog": [], "requests": []}
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "profile"))
    verified = Mock(return_value=(["verified-codex"], "a" * 64))
    login = Mock(return_value=True)
    monkeypatch.setattr(codex, "verified_binary", verified)
    monkeypatch.setattr(codex, "_login_status", login)
    monkeypatch.setattr(codex, "executable", Mock(side_effect=AssertionError("binary reselected")))

    def models_capture(argv, cwd, data, reader, deadline, **options):
        state["catalog"].append((argv, data, deadline, options["env"]))
        return reader(io.BytesIO(json.dumps({"models": state["entries"]}).encode()))

    def prompt_capture(argv, cwd, data, reader, deadline, **options):
        state["requests"].append((argv, data, deadline, options["env"]))
        Path(argv[argv.index("-o") + 1]).write_text("resposta sintética", encoding="utf-8")
        return reader(io.BytesIO(b'{"type":"turn.completed"}\n'))

    monkeypatch.setattr(codex_models, "capture", models_capture)
    monkeypatch.setattr(codex, "capture", prompt_capture)
    state.update(verified=verified, login=login)
    return state


def test_effort_contract_and_compatibility():
    assert codex_models.ASTRA == ASTRA
    assert codex_models.EFFORTS == ("none", "minimal", *EFFORTS)
    assert codex_models.validate_effort("another-provider", "any-model", None) is None
    for effort in EFFORTS:
        assert codex_models.validate_effort("codex", ASTRA, effort) is None
    for effort in EFFORTS[:-1]:
        assert codex_models.validate_effort("codex", "gpt-6-other", effort) is None
    for provider, model, effort in [("codex", "gpt-6-other", "persistent"),
                                    ("codex", ASTRA.upper(), "persistent"),
                                    ("claude-code", ASTRA, "high"),
                                    ("codex", ASTRA, "HIGH"),
                                    ("codex", ASTRA, ""),
                                    ("codex", ASTRA, 'high" -c bad=true'),
                                    ("codex", ASTRA, 1)]:
        with pytest.raises(ValueError):
            codex_models.validate_effort(provider, model, effort)


def test_catalog_never_exposes_persistent_for_other_models():
    rows = codex_models._models([entry(), entry("gpt-other", ("high", "persistent"), "persistent")])
    assert rows[0]["reasoning_efforts"] == list(EFFORTS)
    assert rows[1] == {"id": "gpt-other", "reasoning_efforts": ["high"], "default_reasoning_effort": None}


@pytest.mark.parametrize("level", ["none", "minimal"])
def test_other_official_levels_are_selectable_only_when_advertised(client, level):
    client["entries"] = [entry("gpt-other", (level, "unknown", "auto", "persistent", level), level)]
    row, = codex_models._models(client["entries"])
    assert row["reasoning_efforts"] == [level] and row["default_reasoning_effort"] == level
    reply = codex.native("fixture", "gpt-other", False, effort=level)
    assert reply.execution["requested_reasoning_effort"] == level
    with pytest.raises(ProviderError):
        codex.native("fixture", "gpt-other", False, effort="high")
    assert len(client["requests"]) == 1


@pytest.mark.parametrize("effort", EFFORTS)
def test_effort_uses_same_verified_client_session_and_explicit_config(client, effort):
    before = time.monotonic()
    reply = codex.native("fixture prompt", ASTRA, True, effort=effort)
    assert reply.text == "resposta sintética"
    assert reply.execution["requested_reasoning_effort"] == effort
    assert reply.execution["provider_calls"] == 1
    assert reply.execution["binary_sha256"] == "a" * 64
    client["verified"].assert_called_once_with()
    client["login"].assert_called_once()
    (catalog_args, catalog_data, catalog_deadline, catalog_env), = client["catalog"]
    (args, data, request_deadline, request_env), = client["requests"]
    assert catalog_args == ["verified-codex", *codex._CHATGPT_CONFIG, "debug", "models"]
    assert catalog_data == b"" and data == b"fixture prompt"
    assert client["login"].call_args.args[:2] == (["verified-codex"], request_env)
    assert request_env is catalog_env
    assert before < catalog_deadline <= before + 15.5
    expected_timeout = 86400 if effort == "persistent" else 180
    assert before + expected_timeout - 1 < request_deadline <= before + expected_timeout + 0.5
    assert f'model_reasoning_effort="{effort}"' in args
    assert "daybreak_blue" in args and "--sandbox" in args and "read-only" in args
    assert {"shell_tool", "apps", "plugins", "hooks", "multi_agent_v2"} <= set(args)


def test_default_effort_keeps_compatibility_without_catalog_or_receipt_field(client):
    result = {}
    text, usage = codex.complete("fixture prompt", "gpt-other", False, execution=result)
    assert text == "resposta sintética" and usage is None
    assert not client["catalog"]
    assert "requested_reasoning_effort" not in result
    args = client["requests"][0][0]
    assert all("model_reasoning_effort" not in arg for arg in args)
    settings = {"protocol": "codex-exec-json-v1", "requested_options": args[1:args.index("-o")], "timeout": 180}
    assert result["configuration_sha256"] == codex.begin("codex-exec", "gpt-other", settings)["configuration_sha256"]


def test_complete_forwards_effort_and_absolute_deadline(client):
    deadline = time.monotonic() + 5
    execution = {}
    codex.complete("fixture prompt", ASTRA, False, execution=execution, effort="persistent", deadline=deadline)
    assert execution["requested_reasoning_effort"] == "persistent"
    assert client["catalog"][0][2] <= deadline
    assert client["requests"][0][2] == deadline
    assert 0 < client["login"].call_args.args[2] <= 5


@pytest.mark.parametrize(("effort", "cap"), [(None, 180), ("high", 180), ("persistent", 86400)])
def test_caller_deadline_cannot_extend_the_default_cap(client, effort, cap):
    before = time.monotonic()
    codex.native("fixture prompt", ASTRA, False, effort=effort, deadline=before + 2 * 86400)
    request_deadline = client["requests"][0][2]
    assert before + cap - 1 < request_deadline <= before + cap + 0.5


@pytest.mark.parametrize("entries", [[], [entry("gpt-other")], [entry(efforts=("high",))],
                                     [dict(entry(), visibility="hide")]])
def test_absent_model_or_effort_fails_before_prompt(client, entries):
    client["entries"] = entries
    with pytest.raises(ProviderError) as caught:
        codex.native("fixture prompt", ASTRA, False, effort="persistent")
    assert "reasoning level" in str(caught.value) and "/models" in str(caught.value)
    assert caught.value.execution["provider_calls"] == 0
    assert caught.value.execution["requested_reasoning_effort"] == "persistent"
    assert len(client["catalog"]) == 1 and not client["requests"]


def test_invalid_effort_fails_before_any_client_call(client):
    with pytest.raises(ValueError):
        codex.native("fixture prompt", "gpt-other", False, effort="persistent")
    client["verified"].assert_not_called()
    assert not client["catalog"] and not client["requests"]


def test_catalog_error_fails_closed_without_prompt(client, monkeypatch):
    def broken(*args, **kwargs):
        raise ProviderError("invalid_response", "synthetic catalog error")
    monkeypatch.setattr(codex_models, "capture", broken)
    with pytest.raises(ProviderError) as caught:
        codex.native("fixture prompt", ASTRA, False, effort="high")
    assert caught.value.kind == "invalid_response"
    assert caught.value.execution["provider_calls"] == 0
    assert not client["requests"]


def test_rejected_login_does_not_query_catalog_or_send(client):
    client["login"].return_value = False
    with pytest.raises(ProviderError) as caught:
        codex.native("fixture prompt", ASTRA, False, effort="high")
    assert caught.value.kind == "authentication_rejected"
    assert "/login sign-in" in str(caught.value) and "anaconda codex login" in str(caught.value)
    assert caught.value.execution["provider_calls"] == 0
    assert not client["catalog"] and not client["requests"]


def test_expired_deadline_stops_before_any_client_call(client):
    with pytest.raises(ProviderError) as caught:
        codex.native("fixture prompt", ASTRA, False, effort="persistent", deadline=time.monotonic() - 1)
    assert caught.value.kind == "timeout" and caught.value.execution["provider_calls"] == 0
    client["verified"].assert_not_called()
    assert not client["catalog"] and not client["requests"]


def test_deadline_expiring_during_login_does_not_query_or_send(client):
    def slow_login(*args):
        time.sleep(0.06)
        return True
    client["login"].side_effect = slow_login
    with pytest.raises(ProviderError) as caught:
        codex.native("fixture prompt", ASTRA, False, effort="high", deadline=time.monotonic() + 0.02)
    assert caught.value.kind == "timeout" and caught.value.execution["provider_calls"] == 0
    assert not client["catalog"] and not client["requests"]


def test_deadline_expiring_during_catalog_does_not_send(client, monkeypatch):
    def slow_catalog(argv, cwd, data, reader, deadline, **options):
        time.sleep(0.06)
        return reader(io.BytesIO(json.dumps({"models": [entry()]}).encode()))
    monkeypatch.setattr(codex_models, "capture", slow_catalog)
    with pytest.raises(ProviderError) as caught:
        codex.native("fixture prompt", ASTRA, False, effort="high", deadline=time.monotonic() + 0.02)
    assert caught.value.kind == "timeout" and caught.value.execution["provider_calls"] == 0
    assert not client["requests"]


def test_login_check_uses_absolute_deadline(monkeypatch):
    capture = Mock(return_value=True)
    monkeypatch.setattr(codex, "capture", capture)
    deadline = time.monotonic() + 2
    assert codex._login_status(["verified-codex"], {}, 10, deadline)
    assert capture.call_args.args[4] == deadline


@pytest.mark.parametrize("deadline", [float("nan"), float("inf"), "tomorrow", True])
def test_invalid_deadline_fails_before_client_call(client, deadline):
    with pytest.raises(ValueError):
        codex.native("fixture prompt", ASTRA, False, deadline=deadline)
    client["verified"].assert_not_called()
