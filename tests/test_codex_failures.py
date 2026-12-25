"""What codex-cli 0.180.0 wrote when a local server failed on purpose. A dropped connection that comes back does not lose the answer."""
import io
import json
import sys

import pytest

from anaconda_harness import codex, codex_failures, processes
from anaconda_harness.display import human_error
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError

START = [{"type": "thread.started", "thread_id": "01a2af0f-6a77-7353-a926-fd4016f651aa"}, {"type": "turn.started"}]
ANSWER = {"type": "item.completed", "item": {"id": "item_0", "type": "agent_message", "text": "resposta boa"}}
DONE = {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 3}}
CUT = "stream disconnected before completion: stream closed before response.completed"
BUSY = "We’re currently experiencing high demand, which may cause temporary errors."


def trying(times, reason=CUT):
    return [{"type": "error", "message": f"Reconnecting... {n}/5 ({reason})"} for n in range(1, times + 1)]


def failed(message):
    return [{"type": "error", "message": message}, {"type": "turn.failed", "error": {"message": message}}]


def read(*events):
    reply = Reply()
    return codex._read_events(io.BytesIO(b"".join(json.dumps(event, ensure_ascii=False).encode() + b"\n" for event in events)), reply), reply


@pytest.mark.parametrize("between", [
    trying(2), trying(5), trying(1, BUSY), [{"type": "item.completed", "item": {"id": "item_0", "type": "tool_call", "tool": "update_plan"}}],
    [{"type": "item.started", "item": {"id": "i", "type": "todo_list", "items": []}}], [{"type": "item.completed", "item": {"id": "i", "type": "error", "message": "`x` is deprecated"}}],
])
def test_a_turn_that_ends_well_keeps_its_answer(between):
    completed, reply = read(*START, *between, ANSWER, DONE)
    assert completed and reply.usage == {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 3}


@pytest.mark.parametrize("item", [{"type": "tool_call", "tool": "shell"}, {"type": "tool_call"}, {"type": "command_execution"}, {"type": "file_change"}, {"type": "mcp_tool_call"}, {"type": "web_search"}, None, {"type": []}])
def test_an_action_outside_the_text_still_stops_it(item):
    with pytest.raises(ProviderError) as error:
        read(*START, {"type": "item.completed", "item": item}, ANSWER, DONE)
    assert error.value.kind == "unexpected_output"


@pytest.mark.parametrize("events, kind, words", [
    ([*trying(5), *failed(CUT)], "network_error", "Confira a internet"), ([*trying(5, BUSY), *failed(BUSY)], "service_unavailable", "sobrecarregado ou fora do ar"),
    (failed("unexpected status 503 Service Unavailable: overloaded, url: http://x/v1/responses"), "service_unavailable", "Espere alguns minutos"),
    (failed("unexpected status 401 Unauthorized: Unauthorized, url: http://x"), "authentication_rejected", "/login entrar"),
    (failed("exceeded retry limit, last status: 429 Too Many Requests. Try again later. If this keeps happening, check your provider's rate limits."), "rate_limited", "pedidos demais"),
    (failed("Quota exceeded. Check your plan and billing details."), "usage_limit", "cota da conta"),
    (failed("Codex ran out of room in the model's context window. Start a new thread or clear earlier history before retrying."), "context_incomplete", "/limpar"),
    (failed("The model does not exist or you do not have access to it."), "access_rejected", "/modelos"),
    (failed('{"error": {"message": "The \'x\' model is not supported when using Codex with a ChatGPT account.", "type": "x"}}'), "access_rejected", "/modelos"),
    (failed("This request has been flagged for possible cybersecurity risk."), "provider_refusal", "regra de segurança"),
    (trying(3), "network_error", "Confira a internet"), ([{"type": "turn.failed"}], "provider_error", "codex login status"),
    (failed("You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit https://chatgpt.com/settings/usage to purchase more credits or try again at 11:20 PM."), "usage_limit", "Ele volta às 23:20."),
    (failed("You’ve hit your usage limit. Upgrade to Pro or try again at Dec 30th, 2026 12:25 PM."), "usage_limit", "Ele volta em 2026-12-30 12:25."),
    (failed("You've hit your usage limit. Try again later."), "usage_limit", "do seu plano no Codex. Para continuar"),
])
def test_each_failure_says_what_to_do(events, kind, words):
    with pytest.raises(ProviderError) as error:
        read(*START, *events)
    assert error.value.kind == kind and words in str(error.value) and "http" not in str(error.value) and "chatgpt.com" not in str(error.value)
    shell = human_error(str(error.value), console=False)
    assert "/login" not in shell and "/modelos" not in shell and "/limpar" not in shell and "/provedor" not in shell


@pytest.mark.parametrize("text, time", [("try again at 12:05 am.", "00:05"), ("try again at 12:05 pm.", "12:05"), ("try again at 1:00 pm", "13:00"), ("try again at 13:00 pm", ""), ("try again at 3:75 pm", ""),
                                        ("try again at jan 1st, 2027 9:07 am", "2027-01-01 09:07"), ("try again at xyz 1st, 2027 9:07 am", ""), ("try again later", "")])
def test_the_time_when_the_limit_comes_back(text, time):
    assert codex_failures._reset_time(text) == time


@pytest.mark.parametrize("code, output, kind, words", [
    (1, "WARNING: x\nError loading configuration: C:\\Users\\ana\\.codex\\config.toml:12:10: unclosed array, expected `]`", "client_config", "na linha 12"),
    (1, "Error loading config.toml:\n/home/ana/.codex/config.toml:3:1: x\n  |\n3 | senha = 'segredo'", "client_config", "na linha 3"), (1, "Error loading config.toml: x", "client_config", "não conseguiu ler"),
    (1, "Error: Unknown feature flag: multi_agent_v2", "client_outdated", "npm install -g @openai/codex"), (2, "error: unexpected argument '--cyber-access-program' found", "client_outdated", "npm install"),
    (1, "Error: Not logged in. Run `codex login` or set CODEX_API_KEY.", "authentication_rejected", "/login entrar"), (1, "", "provider_error", "Codex terminou com código 1."),
])
def test_a_client_that_ends_before_the_answer_says_why(code, output, kind, words):
    error = codex_failures.of_exit(code, output, "0.180.0")
    assert error.kind == kind and words in str(error) and "segredo" not in str(error) and "ana" not in str(error).replace("ANACONDA", "")


def client(monkeypatch, script, logged=True):
    """A client that runs this Python text."""
    monkeypatch.setattr(codex, "verified_binary", lambda: ([sys.executable, "-I", "-c", script], "a" * 64))
    if logged:
        monkeypatch.setattr(codex, "_login_status", lambda *_args, **_options: True)


def test_the_error_output_of_the_client_is_read_and_not_kept(monkeypatch):
    client(monkeypatch, "import sys; sys.stderr.write('x' * 300_000 + '\\nError: Unknown feature flag: segredo-da-ana\\n'); sys.exit(1)")
    with pytest.raises(ProviderError) as error:
        codex.native("oi", "fixture", False)
    assert error.value.kind == "client_outdated" and "segredo" not in str(vars(error.value)) + str(error.value)


def test_a_broken_configuration_shows_before_any_question(monkeypatch):
    client(monkeypatch, "import sys; sys.stderr.write('Error loading configuration: /x/config.toml:7:1: y'); sys.exit(1)", logged=False)
    with pytest.raises(ProviderError, match="na linha 7") as error:
        codex.native("oi", "fixture", False)
    assert error.value.execution["provider_calls"] == 0


def test_a_damaged_login_can_be_renewed(monkeypatch, tmp_path):
    client(monkeypatch, "import sys; sys.stderr.write('Error checking login status: failed to deserialize CLI auth from file: x'); sys.exit(1)", logged=False)
    assert codex.logged_in() is False


def test_the_error_output_does_not_block_a_client_that_works(tmp_path):
    script = "import sys; sys.stderr.write('x' * 500_000); sys.stdout.write('pronto')"
    found = processes.capture([sys.executable, "-I", "-c", script], tmp_path, b"", lambda stream: stream.read(), __import__("time").monotonic() + 20,
                              diagnose=lambda code, text: pytest.fail(text[:50]))
    assert found == b"pronto"


def test_the_circuit_says_how_long_to_wait():
    from anaconda_harness.circuit_breaker import CircuitBreaker
    now = [0.0]
    breaker = CircuitBreaker(clock=lambda: now[0])
    for _ in range(3):
        with pytest.raises(ProviderError), breaker.call():
            raise ProviderError("network_error", "x")
    now[0] = 18.5
    with pytest.raises(ProviderError, match="Espere 42 s"), breaker.call():
        pass


def test_the_waiting_line_says_that_the_client_is_reconnecting(monkeypatch):
    from anaconda_harness import claude_code, motion
    waiting = motion.Waiting("Contacting Codex CLI · Ctrl+C cancels", output=None)
    labels, set_label = [], waiting.set_label
    monkeypatch.setattr(waiting, "set_label", lambda label: (labels.append(label), set_label(label))[1])
    monkeypatch.setattr(motion, "_current", [waiting])
    read(*START, *trying(2), ANSWER, DONE)
    assert labels == ["Codex is reconnecting (1 of 5)", "Codex is reconnecting (2 of 5)", "Contacting Codex CLI"] and waiting.label == "Contacting Codex CLI"
    labels.clear()
    retry = {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 2, "error_status": 529, "error": "overloaded"}
    for odd in ({}, {"attempt": True}, {"attempt": 9}, {"max_retries": 10 ** 9}, {"attempt": "1"}):
        with pytest.raises(ProviderError):
            claude_code._read_events(io.BytesIO(json.dumps({**retry, **odd}).encode()), "m", Reply(), retries=2)
    assert labels == ["Claude Code is reconnecting (1 of 2)"]
    monkeypatch.setattr(motion, "_current", [])
    read(*START, *trying(1), ANSWER, DONE)  # outside a terminal there is no line


def test_the_notice_is_in_the_language_of_the_interface(monkeypatch):
    from anaconda_harness import motion
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    waiting = motion.Waiting("Contacting Codex CLI", output=None)
    monkeypatch.setattr(motion, "_current", [waiting])
    motion.reconnecting("Codex", 2, 5)
    assert waiting.label == "O Codex está reconectando (2 de 5)"


@pytest.mark.parametrize("code, shown", [(0xC0000005, "0xc0000005"), (0xC0000409, "0xc0000409"), (-9, "-9"), (-11, "-11")])
def test_a_client_that_closed_by_itself(code, shown):
    from anaconda_harness import claude_code
    for label, package, error in (("Codex", "@openai/codex", codex_failures.of_exit(code, "")), ("Claude Code", "@anthropic-ai/claude-code", claude_code._exit_error(code, ""))):
        assert error.kind == "client_crashed" and str(error).startswith(f"O {label} fechou sozinho (código {shown}). Tente de novo.") and f"npm install -g {package}" in str(error)
    assert codex_failures.of_exit(code, "stream disconnected before completion").kind == "network_error"
    assert codex_failures.of_exit(1, "").kind == claude_code._exit_error(1, "").kind == "provider_error"
