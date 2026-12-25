"""What Claude Code 2.1.358 wrote when a local server failed on purpose. A chat waits for a connection that comes back, and a formal review does not."""
import io
import json
import time

import pytest

from anaconda_harness import claude_code
from anaconda_harness.display import human_error
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError

MODEL = "claude-sonnet-4-6"
INIT = {"type": "system", "subtype": "init", "model": MODEL, "tools": [], "permissionMode": "default"}
ANSWER = {"type": "assistant", "message": {"id": "msg_1", "role": "assistant", "model": MODEL, "content": [{"type": "text", "text": "resposta boa"}]}, "parent_tool_use_id": None}
DONE = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "stop_reason": "end_turn", "terminal_reason": "completed", "result": "resposta boa", "modelUsage": {MODEL: {}}}


def retry(attempt, status, error):
    return {"type": "system", "subtype": "api_retry", "attempt": attempt, "max_retries": 2, "retry_delay_ms": 500, "error_status": status, "error": error}


def failure(error, status, text, reason="api_error"):
    message = {"model": "<synthetic>", "role": "assistant", "stop_reason": "stop_sequence", "content": [{"type": "text", "text": text}]}
    return [{"type": "assistant", "message": message, "parent_tool_use_id": None, "error": error, "api_error_status": status},
            {"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "stop_reason": "stop_sequence", "terminal_reason": reason, "api_error_status": status, "result": text, "modelUsage": {}}]


def read(*events, retries=2):
    reply = Reply()
    claude_code._read_events(io.BytesIO(b"".join(json.dumps(event).encode() + b"\n" for event in events)), MODEL, reply, retries=retries)
    return reply


@pytest.mark.parametrize("status, error", [(529, "overloaded"), (500, "server_error"), (429, "rate_limit"), (None, "unknown"), (None, "connection_error")])
def test_a_chat_waits_for_the_connection(status, error):
    events = INIT, retry(1, status, error), retry(2, status, error), ANSWER, DONE
    assert read(*events).text == "resposta boa"
    with pytest.raises(ProviderError):
        read(*events, retries=0)


@pytest.mark.parametrize("status, kind", [(401, "authentication_rejected"), (403, "access_rejected")])
def test_a_refused_account_does_not_wait(status, kind):
    with pytest.raises(ProviderError) as error:
        read(INIT, retry(1, status, "authentication_failed" if status == 401 else "permission_error"), ANSWER, DONE)
    assert error.value.kind == kind


@pytest.mark.parametrize("events, kind, words", [
    (failure("server_error", 529, "API Error: 529 Overloaded. This is a server-side issue"), "service_unavailable", "sobrecarregado ou fora do ar"),
    (failure("rate_limit", 429, "API Error: Request rejected (429)"), "rate_limit", "Espere alguns minutos"),
    (failure("unknown", None, "API Error: API returned an empty or malformed response (HTTP 200) - check for a proxy or gateway intercepting the request."), "network_error", "Confira a internet"),
    (failure("unknown", None, "API Error: Connection error."), "network_error", "Confira a internet"), (failure("billing_error", 400, "Credit balance is too low"), "usage_limit", "crédito da conta"),
    (failure("invalid_request", 400, "Prompt is too long · the request is ~250000 tokens (limit 200000)", "prompt_too_long"), "context_incomplete", "/limpar"),
    (failure("model_not_found", 404, "There's an issue with the selected model"), "access_rejected", "/modelos"), (failure("unknown", None, "segredo-novo"), "provider_error", "erro do provedor"),
    ([ANSWER, {"type": "user", "isSynthetic": True, "message": {}}], "incomplete_response", "resposta menor"), (failure("max_output_tokens", None, "API Error: x"), "incomplete_response", "resposta menor"),
])
def test_each_failure_says_what_to_do(events, kind, words):
    with pytest.raises(ProviderError) as error:
        read(INIT, *events)
    assert error.value.kind == kind and words in str(error.value) and "segredo" not in str(error.value) and "API Error" not in str(error.value)
    shell = human_error(str(error.value), console=False)
    assert "/limpar" not in shell and "/modelos" not in shell


def test_the_limit_says_when_it_comes_back():
    soon, later = time.time() + 60, time.time() + 5 * 24 * 60 * 60
    for moment, shown in ((soon, time.strftime("às %H:%M", time.localtime(soon))), (later, time.strftime("em %Y-%m-%d %H:%M", time.localtime(later)))):
        if time.localtime(soon)[:3] != time.localtime()[:3] and moment is soon:
            continue
        with pytest.raises(ProviderError) as error:
            read(INIT, {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": int(moment), "rateLimitType": "five_hour"}})
        assert error.value.kind == "usage_limit" and shown in str(error.value)
    for odd in (None, "x", True, -5, 10 ** 30, float("nan"), float("inf"), time.time() - 5):
        assert claude_code._back_at({"resetsAt": odd}) == ""


def test_an_old_client_says_how_to_update():
    error = claude_code._exit_error(1, "error: unknown option '--permission-prompts'")
    assert error.kind == "client_outdated" and "npm install -g @anthropic-ai/claude-code" in str(error)
    assert claude_code._exit_error(3, "x").kind == "provider_error"
