"""Circuit behavior with a synthetic clock and synthetic native clients."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from anaconda_harness import claude_code, codex
from anaconda_harness.circuit_breaker import CircuitBreaker
from anaconda_harness.conversation import ChatSettings, Prompt
from anaconda_harness.ledger import audit_attempt, recent_attempts
from anaconda_harness.review import ProviderError


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def transient(breaker, kind="timeout"):
    with pytest.raises(ProviderError, match="synthetic"):
        with breaker.call():
            raise ProviderError(kind, "synthetic")


def assert_open(breaker):
    with pytest.raises(ProviderError) as exc:
        with breaker.call():
            pytest.fail("an open circuit admitted a request")
    assert exc.value.kind == "circuit_open"


def test_threshold_cooldown_single_probe_failure_and_recovery():
    clock = Clock()
    breaker = CircuitBreaker(clock=clock)
    for _ in range(3):
        transient(breaker)
    assert_open(breaker)
    clock.now += 59.9
    assert_open(breaker)
    clock.now += 0.1
    transient(breaker)
    assert_open(breaker)
    clock.now += 60
    with breaker.call():
        pass
    with breaker.call():
        pass


def test_nontransient_and_cancellation_do_not_count_as_outages():
    breaker = CircuitBreaker()
    transient(breaker)
    for kind in ("authentication_rejected", "access_rejected", "provider_refusal", "invalid_response", "provider_error"):
        with pytest.raises(ProviderError):
            with breaker.call():
                raise ProviderError(kind, "synthetic")
    with pytest.raises(KeyboardInterrupt):
        with breaker.call():
            raise KeyboardInterrupt
    transient(breaker)
    with breaker.call():
        pass


def test_success_resets_consecutive_failure_count():
    breaker = CircuitBreaker()
    for _ in range(2):
        transient(breaker)
    with breaker.call():
        pass
    for _ in range(2):
        transient(breaker)
    with breaker.call():
        pass


def test_nontransient_probe_releases_the_slot_without_claiming_success():
    clock = Clock()
    breaker = CircuitBreaker(clock=clock)
    for _ in range(3):
        transient(breaker)
    clock.now += 60
    with pytest.raises(ProviderError):
        with breaker.call():
            raise ProviderError("provider_refusal", "synthetic")
    with breaker.call():
        assert_open(breaker)
    with breaker.call():
        pass


def test_only_one_probe_and_cancelled_probe_is_released():
    clock = Clock()
    breaker = CircuitBreaker(clock=clock)
    for _ in range(3):
        transient(breaker)
    clock.now += 60
    entered, release = Event(), Event()

    def cancelled_probe():
        with pytest.raises(KeyboardInterrupt):
            with breaker.call():
                entered.set()
                assert release.wait(5)
                raise KeyboardInterrupt

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(cancelled_probe)
        try:
            assert entered.wait(5)
            assert_open(breaker)
        finally:
            release.set()
        future.result(timeout=5)
    with breaker.call():
        pass


def test_old_inflight_success_cannot_close_new_open_circuit():
    clock = Clock()
    breaker = CircuitBreaker(clock=clock)
    entered, release = Event(), Event()

    def slow_success():
        with breaker.call():
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(slow_success)
        try:
            assert entered.wait(5)
            for _ in range(3):
                transient(breaker)
        finally:
            release.set()
        future.result(timeout=5)
    assert_open(breaker)
    clock.now += 60
    with breaker.call():
        pass


def test_success_completion_resets_failure_streak_in_same_cycle():
    breaker = CircuitBreaker()
    entered, release = Event(), Event()

    def slow_success():
        with breaker.call():
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(slow_success)
        try:
            assert entered.wait(5)
            transient(breaker)
            transient(breaker)
        finally:
            release.set()
        future.result(timeout=5)
    for _ in range(2):
        transient(breaker)
    with breaker.call():
        pass


def test_three_failures_finishing_in_reverse_order_open_circuit():
    breaker = CircuitBreaker()
    entered = [Event() for _ in range(3)]
    release = [Event() for _ in range(3)]

    def slow_failure(index):
        with pytest.raises(ProviderError):
            with breaker.call():
                entered[index].set()
                assert release[index].wait(5)
                raise ProviderError("timeout", "synthetic")

    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = []
        try:
            for index in range(3):
                futures.append(executor.submit(slow_failure, index))
                assert entered[index].wait(5)
            for index in (2, 1, 0):
                release[index].set()
                futures[index].result(timeout=5)
        finally:
            for gate in release:
                gate.set()
    assert_open(breaker)


def test_old_failure_cannot_reopen_a_recovered_circuit():
    clock = Clock()
    breaker = CircuitBreaker(clock=clock)
    entered, release = Event(), Event()

    def slow_failure():
        with pytest.raises(ProviderError):
            with breaker.call():
                entered.set()
                assert release.wait(5)
                raise ProviderError("timeout", "synthetic")

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(slow_failure)
        try:
            assert entered.wait(5)
            for _ in range(3):
                transient(breaker)
            clock.now += 60
            with breaker.call():
                pass
        finally:
            release.set()
        future.result(timeout=5)
    for _ in range(2):
        transient(breaker)
    with breaker.call():
        pass


@pytest.fixture(params=["codex", "claude-code"])
def client(request, monkeypatch):
    clock = Clock()
    breaker = CircuitBreaker(clock=clock)
    calls, outcomes = [], []
    original_exists = Path.exists
    # The sandbox is inside a checkout; all provider clients are synthetic.
    monkeypatch.setattr(Path, "exists", lambda path: False if path.name == ".git" else original_exists(path))

    if request.param == "codex":
        monkeypatch.setattr(codex, "_BREAKER", breaker)
        monkeypatch.setattr(codex, "_check_route", lambda: None)
        monkeypatch.setattr(codex, "verified_binary", lambda: (["synthetic"], "a" * 64))
        monkeypatch.setattr(codex, "_login_status", lambda *args: True)

        def capture(args, cwd, data, reader, deadline, **kwargs):
            if clock.now >= deadline:
                raise ProviderError("timeout", "synthetic deadline")
            calls.append(args)
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            Path(args[args.index("-o") + 1]).write_text("synthetic answer", encoding="utf-8")
            return True

        monkeypatch.setattr(codex, "capture", capture)
        invoke = lambda: codex.native("synthetic prompt", "test-model", False)
    else:
        monkeypatch.setattr(claude_code, "_BREAKER", breaker)
        monkeypatch.setattr(claude_code, "verified_binary", lambda: (["synthetic"], "a" * 64))
        monkeypatch.setattr(claude_code, "_check_auth", lambda *args: None)

        def capture(args, cwd, data, reader, deadline, **kwargs):
            if "--version" in args:
                return "2.1.300"
            if clock.now >= deadline:
                raise ProviderError("timeout", "synthetic deadline")
            calls.append(args)
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            result = {"type": "result", "subtype": "success", "is_error": False,
                      "stop_reason": "end_turn", "num_turns": 1,
                      "modelUsage": {"test-model": {}}, "result": "synthetic answer"}
            return reader(io.BytesIO(json.dumps(result).encode() + b"\n"))

        monkeypatch.setattr(claude_code, "_capture", capture)
        invoke = lambda: claude_code.complete("synthetic prompt", "test-model", authorized=True)
    return request.param, clock, breaker, calls, outcomes, invoke


def test_native_adapters_block_without_extra_submissions_and_count_receipts(client):
    _, clock, _, calls, outcomes, invoke = client
    outcomes.extend([ProviderError("rate_limit", "synthetic") for _ in range(3)])
    for _ in range(3):
        with pytest.raises(ProviderError) as exc:
            invoke()
        assert exc.value.execution["provider_calls"] == 1
    with pytest.raises(ProviderError) as exc:
        invoke()
    assert exc.value.kind == "circuit_open"
    assert exc.value.execution["provider_calls"] == 0
    assert len(calls) == 3
    clock.now += 60
    outcomes.extend(["success", "success"])
    assert invoke().execution["provider_calls"] == 1
    assert invoke().execution["provider_calls"] == 1
    assert len(calls) == 5


def test_local_preflight_and_consent_are_not_counted_or_blocked(client, monkeypatch):
    name, _, breaker, calls, _, invoke = client
    for _ in range(3):
        transient(breaker)
    if name == "codex":
        def rejected():
            raise ProviderError("access_rejected", "synthetic preflight")
        monkeypatch.setattr(codex, "_check_route", rejected)
        with pytest.raises(ProviderError) as exc:
            invoke()
    else:
        with pytest.raises(ValueError, match="Autorize"):
            claude_code.complete("synthetic prompt", "test-model", authorized=False)
        def rejected(*args):
            raise ProviderError("authentication_rejected", "synthetic preflight")
        monkeypatch.setattr(claude_code, "_check_auth", rejected)
        with pytest.raises(ProviderError) as exc:
            invoke()
    assert exc.value.kind in {"access_rejected", "authentication_rejected"}
    assert exc.value.execution["provider_calls"] == 0
    assert calls == []


def test_local_preflight_timeouts_do_not_trip_breaker(client, monkeypatch):
    name, _, _, calls, outcomes, invoke = client
    def rejected(*args):
        raise ProviderError("timeout", "synthetic preflight")
    if name == "codex":
        monkeypatch.setattr(codex, "_login_status", rejected)
    else:
        monkeypatch.setattr(claude_code, "_check_auth", rejected)
    for _ in range(3):
        with pytest.raises(ProviderError) as exc:
            invoke()
        assert exc.value.kind == "timeout" and exc.value.execution["provider_calls"] == 0
    if name == "codex":
        monkeypatch.setattr(codex, "_login_status", lambda *args: True)
    else:
        monkeypatch.setattr(claude_code, "_check_auth", lambda *args: None)
    outcomes.append("success")
    assert invoke().execution["provider_calls"] == 1 and len(calls) == 1


def test_expired_preflight_deadline_is_not_a_service_failure(client, monkeypatch):
    name, clock, _, calls, outcomes, invoke = client
    module = codex if name == "codex" else claude_code
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))

    def consume_deadline(*args):
        clock.now += module.TIMEOUT_SECONDS + 1
        return True

    check = "_login_status" if name == "codex" else "_check_auth"
    monkeypatch.setattr(module, check, consume_deadline)
    for _ in range(3):
        with pytest.raises(ProviderError) as exc:
            invoke()
        assert exc.value.kind == "timeout" and exc.value.execution["provider_calls"] == 0
    monkeypatch.setattr(module, check, lambda *args: True)
    outcomes.append("success")
    assert invoke().execution["provider_calls"] == 1 and len(calls) == 1


def test_nontransient_responses_never_trip_native_adapter(client):
    _, _, _, calls, outcomes, invoke = client
    kinds = ("authentication_rejected", "access_rejected", "provider_refusal", "invalid_response", "provider_error")
    outcomes.extend(ProviderError(kind, "synthetic") for kind in kinds)
    outcomes.append("success")
    for kind in kinds:
        with pytest.raises(ProviderError) as exc:
            invoke()
        assert exc.value.kind == kind and exc.value.execution["provider_calls"] == 1
    assert invoke().execution["provider_calls"] == 1 and len(calls) == len(kinds) + 1


def test_native_adapters_use_independent_process_state():
    assert codex._BREAKER is not claude_code._BREAKER
    codex_breaker = CircuitBreaker()
    claude_breaker = CircuitBreaker()
    for _ in range(3):
        transient(codex_breaker)
    assert_open(codex_breaker)
    with claude_breaker.call():
        pass


def test_conversation_receipt_records_open_circuit_without_prompt(client, tmp_path):
    name, _, breaker, calls, _, _ = client
    for _ in range(3):
        transient(breaker)
    prompt = Prompt("synthetic private question", None, [])
    with pytest.raises(ProviderError) as exc:
        prompt.submit(ChatSettings(provider=name, model="test-model"), authorized=True, data_dir=tmp_path)
    assert exc.value.kind == "circuit_open" and calls == []
    row, = recent_attempts(tmp_path)
    assert row["kind"] == "conversation" and row["state"] == "failed"
    assert row["provider_execution"]["outcome"] == "circuit_open"
    assert row["provider_execution"]["provider_calls"] == 0
    assert "synthetic private question" not in str(row)


def test_audit_preflight_and_receipts_remain_accurate(client, tmp_path):
    name, _, breaker, calls, _, _ = client
    for _ in range(3):
        transient(breaker)
    execution = {}
    with pytest.raises(ProviderError) as exc:
        with audit_attempt(tmp_path, selection_id="a" * 64, commit="b" * 40,
                           provider="codex-exec" if name == "codex" else "claude-code-cli",
                           model="test-model", started_at="2026-01-01T00:00:00Z", execution=execution):
            if name == "codex":
                codex.review({"example.py": "value = 1\n"}, "test-model", False)
            else:
                claude_code.review({"example.py": "value = 1\n"}, "test-model", authorized=True)
    assert exc.value.kind == ("model_unverified" if name == "codex" else "circuit_open")
    row, = recent_attempts(tmp_path)
    assert row["state"] == "failed" and row["provider_execution"]["outcome"] == exc.value.kind
    assert row["provider_execution"]["provider_calls"] == 0 and calls == []
    assert "value = 1" not in str(row)


def test_privacy_gate_precedes_circuit_and_sends_nothing(client):
    name, _, breaker, calls, _, _ = client
    for _ in range(3):
        transient(breaker)
    files = {"config.py": 'password = "local-demo-private-value"'}
    with pytest.raises(ValueError, match="privacidade"):
        if name == "codex":
            codex.review(files, "test-model", False)
        else:
            claude_code.review(files, "test-model", authorized=True)
    assert calls == []


def test_service_classification_preserves_specific_rejections():
    assert codex._failure("error", "HTTP 503 Service Unavailable").kind == "service_unavailable"
    assert codex._failure("error", "HTTP 401 Unauthorized").kind == "authentication_rejected"
    assert codex._failure("error", "HTTP 400 Bad Request").kind == "provider_error"
    with pytest.raises(ProviderError) as exc:
        claude_code._refusal({"api_error_status": 503})
    assert exc.value.kind == "service_unavailable"
    with pytest.raises(ProviderError) as exc:
        claude_code._refusal({"api_error_status": 401})
    assert exc.value.kind == "authentication_rejected"


def test_legacy_retry_diagnostic_still_counts_explicit_service_failure():
    breaker = CircuitBreaker()
    for _ in range(3):
        with pytest.raises(ProviderError) as exc:
            with breaker.call():
                claude_code._refusal({"type": "system", "subtype": "api_retry", "error_status": 503})
        assert exc.value.kind == "provider_error"
    assert_open(breaker)
