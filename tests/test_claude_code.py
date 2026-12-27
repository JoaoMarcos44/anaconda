"""Exercise the native Claude Code protocol entirely with synthetic data and local processes."""
from __future__ import annotations

from hashlib import sha256
import io
import json
import os
import subprocess
import sys
import time
from unittest.mock import Mock

import pytest

from anaconda_harness import providers
from anaconda_harness import claude_code as cc
from anaconda_harness import cli
from anaconda_harness.claims import claim_graph
from anaconda_harness.conversation import ChatSettings, Conversation
from anaconda_harness.integrity import verify_seal
from anaconda_harness.ledger import _store, load, recent_attempts
from anaconda_harness.policy import set_policy
from anaconda_harness.review import ProviderError


MODEL = "claude-sonnet-4-6"
PIN = "a" * 64
REPORT = {"summary": "Revisão sintética.", "findings": [], "limitations": ["Uma única função."]}

# This helper is an ordinary Python subprocess, never installed or resolved as the operator's CLI.
CHILD = r'''
import json
from pathlib import Path
import sys
import time

trace, scenario, *args = sys.argv[1:]
assert not list(Path.cwd().iterdir())
if args == ["--version"]:
    print("2.1.300 (Claude Code)")
elif args == ["auth", "status"]:
    print(json.dumps({"loggedIn": scenario != "no-auth", "authMethod": "api_key" if scenario == "api-route" else "claude.ai",
                      "apiProvider": "firstParty", "subscriptionType": "Pro", "email": "DIAGNOSTICO-PRIVADO"}))
    print("DIAGNOSTICO-PRIVADO", file=sys.stderr)
    sys.exit(1 if scenario == "no-auth" else 0)
else:
    assert args[0] == "-p"
    def option(k):
        return args[args.index(k) + 1]
    assert option("--tools") == "" and option("--disallowedTools") == "*" and option("--permission-prompts") == "none"
    assert "--strict-mcp-config" in args and json.loads(option("--mcp-config")) == {"mcpServers": {}}
    assert option("--max-turns") == "1" and option("--input-format") == "text"
    assert option("--output-format") == "stream-json" and "--verbose" in args
    assert "--include-hook-events" in args
    assert "--no-session-persistence" in args and "--disable-slash-commands" in args
    assert not any(a.startswith("--dangerously") or a in {"--bare", "--fallback-model"} for a in args)
    config = json.loads(option("--settings"))
    assert config["fallbackModel"] == [] and config["switchModelsOnFlag"] is False
    assert config["disableAllHooks"] is True
    assert config["env"]["CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK"] == "1"
    assert config["env"]["CLAUDE_CODE_MAX_RETRIES"] == ("2" if scenario == "chat" else "0")  # a formal review makes one request
    model = option("--model")
    prompt = sys.stdin.buffer.read().decode("utf-8")
    with Path(trace).open("a", encoding="utf-8") as recorded:
        print(json.dumps({"args": args, "prompt": prompt}), file=recorded)
    def emit(obj):
        print(json.dumps({"session_id": "a1234567-1234-4234-8234-123456789abc", **obj}), flush=True)
    emit({"type": "system", "subtype": "init", "model": model, "tools": []})
    if scenario == "switched-session":
        emit({"type": "assistant", "session_id": "b1234567-1234-4234-8234-123456789abc", "message": {"content": []}})
    if scenario == "sleep":
        time.sleep(60)
    if scenario == "mismatch":
        emit({"type": "assistant", "message": {"model": "claude-other", "content": []}})
        time.sleep(60)
    text = json.dumps({"summary": "Revisão sintética.", "findings": [], "limitations": ["Uma única função."]})
    if scenario == "bad-json":
        text = '{"secret-marker":"RAW-DIAGNOSTIC","summary":"a","summary":"b"}'
    elif scenario == "bad-citation":
        text = json.dumps({"summary": "Exemplo", "limitations": [], "findings": [
            {"path": "src/contador.py", "line": 200, "quote": "ausente", "observation": "x", "recommendation": "y"}]})
    elif scenario == "chat":
        text = "Resposta sintética."
    elif scenario == "evidence":
        text = json.dumps({"summary": "Exemplo", "limitations": [], "findings": [
            {"path": "src/contador.py", "line": 1, "quote": "total = 2", "observation": "Valor constante.",
             "recommendation": "Documentar o contrato."}]})
    emit({"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": text}]}})
    emit({"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn", "num_turns": 1,
          "duration_ms": 23, "duration_api_ms": 12, "total_cost_usd": 0.002, "usage": {
              "input_tokens": 20, "output_tokens": 6, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0},
          "modelUsage": {("senha:PRIVATE-METADATA" if scenario == "sensitive-model" else model): {}}, "result": text,
          **({"stop_reason": "refusal"} if scenario == "refusal" else {}),
          **({"is_error": True, "api_error_status": 403, "errors": ["RAW-DIAGNOSTIC"]} if scenario == "denied" else {})})
'''


@pytest.fixture
def native(tmp_path, monkeypatch):
    script = tmp_path / "synthetic_provider.py"
    script.write_text(CHILD, encoding="utf-8")
    trace = tmp_path / "synthetic_trace.jsonl"

    def install(scenario):
        monkeypatch.setattr(cc, "verified_binary", lambda: ([sys.executable, "-I", str(script), str(trace), scenario], PIN))
        return trace
    return install


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "contador.py").write_bytes(b"total = 2\n")
    (repo / "fora.py").write_text("outside_selection = True\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                                 "-c", "core.hooksPath=", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo, tmp_path / "ledger"


def options(project):
    repo, ledger = project
    return ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(ledger), "--provider", "claude-code", "--model", MODEL]


def test_preview_consent_submission_and_sealed_receipt(native, project, capsys):
    trace = native("evidence")
    args = options(project)
    assert cli.main(args) == 1
    assert not trace.exists() and not recent_attempts(project[1])
    assert cli.main([*args, "--authorized", "--privacy"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["allowed_to_send"] and preview["provider"] == "claude-code-cli"
    assert not trace.exists()
    assert cli.main([*args, "--authorized", "--expect-selection", "0" * 64]) == 1
    assert not trace.exists()
    assert cli.main([*args, "--authorized", "--expect-selection", preview["selection_id"]]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == load(project[1], report["audit_id"])
    assert report["commit"] == preview["commit"] and report["coverage"]["submitted"] == ["src/contador.py"]
    assert report["findings"][0]["quote"] == "total = 2" and verify_seal(report)["status"] == "verified"
    assert report["model"] == MODEL and report["provider_execution"]["reported_model"] == MODEL
    assert report["provider_execution"]["binary_sha256"] == PIN and report["provider_execution"]["cli_version"] == "2.1.300"
    assert report["provider_execution"]["outcome"] == "completed" and report["provider_execution"]["elapsed_ms"] >= 0
    assert report["provider_execution"]["duration_ms"] == 23 and report["provider_execution"]["duration_api_ms"] == 12
    assert report["provider_execution"]["estimated_cost_usd"] == 0.002
    assert report["provider_usage"] == {"input_tokens": 20, "output_tokens": 6, "cached_input_tokens": 3,
                                        "cache_creation_input_tokens": 0}
    rows = recent_attempts(project[1])
    assert len(rows) == 1 and rows[0]["audit_id"] == report["audit_id"] and rows[0]["state"] == "completed"
    execution = rows[0]["provider_execution"]
    assert execution == report["provider_execution"]
    assert execution["identity_status"] == "matched" and execution["evaluation_status"] == "verified"
    assert execution["provider_session_id"] == "a1234567-1234-4234-8234-123456789abc" and execution["invocation_id"]
    graph = claim_graph(project[1], report["audit_id"])
    occurrence, = [node for node in graph["nodes"] if node["kind"] == "review_execution"]
    quote, = [node for node in graph["nodes"] if node["kind"] == "source_quote"]
    assert {"from": quote["id"], "to": occurrence["id"], "relation": "observed_in"} in graph["edges"]
    assert (occurrence["commit"], occurrence["provider"], occurrence["reported_model"], occurrence["session_id"]) == (
        report["commit"], "claude-code-cli", MODEL, execution["provider_session_id"])
    assert occurrence["invocation_id"] == execution["invocation_id"] and len(occurrence["configuration_sha256"]) == 64
    assert len(occurrence["response_sha256"]) == len(occurrence["request_configuration_sha256"]) == 64
    recorded, = map(json.loads, trace.read_text(encoding="utf-8").splitlines())
    assert execution["prompt_sha256"] == sha256(recorded["prompt"].encode()).hexdigest()
    assert recorded["prompt"] == cc.audit_prompt({"src/contador.py": "total = 2\n"})
    assert "outside_selection" not in recorded["prompt"] and "total = 2" not in str(recorded["args"])


@pytest.mark.parametrize("scenario,state,outcome", [
    ("no-auth", "refused", "authentication_rejected"), ("denied", "refused", "access_rejected"),
    ("bad-json", "failed", "invalid_response"), ("bad-citation", "failed", "invalid_response"),
    ("mismatch", "failed", "model_mismatch"), ("switched-session", "failed", "session_mismatch"),
    ("refusal", "refused", "provider_refusal"), ("api-route", "refused", "access_rejected"),
    ("sensitive-model", "failed", "invalid_response"),
])
def test_failures_stop_without_retry_and_retain_only_safe_receipts(scenario, state, outcome, native, project, capsys):
    trace = native(scenario)
    assert cli.main([*options(project), "--authorized"]) == 1
    error = capsys.readouterr().err
    row, = recent_attempts(project[1])
    assert row["model"] == MODEL and row["state"] == state and row["audit_id"] is None, (row, error)
    metrics = row["provider_execution"]
    assert metrics["outcome"] == outcome and metrics["elapsed_ms"] >= 0
    assert "RAW-DIAGNOSTIC" not in str(row) + error and "DIAGNOSTICO-PRIVADO" not in str(row) + error
    assert metrics["evaluation_status"] == "inconclusive"
    if scenario == "sensitive-model":
        assert "PRIVATE-METADATA" not in error + str(row)
        assert metrics["usage"]["output_tokens"] == 6
        assert not any(b"PRIVATE-METADATA" in p.read_bytes() for p in project[1].rglob("*") if p.is_file())
    if scenario == "refusal":
        assert metrics["category"] == "safety_refusal"
    if scenario in {"no-auth", "api-route"}:
        assert not trace.exists() and metrics["reported_model"] is None
    else:
        assert len(trace.read_text(encoding="utf-8").splitlines()) == 1
    if scenario == "api-route":
        assert metrics["auth_method"] == "api_key" and metrics["auth_route_compatible"] is False
    if scenario == "denied":
        assert metrics["usage"]["output_tokens"] == 6 and metrics["reported_model"] == MODEL
    if scenario == "mismatch":
        assert metrics["reported_model"] == "claude-other"


def test_explicit_codex_login_in_claude_session_never_queries_claude(monkeypatch, tmp_path, capsys):
    status = Mock(return_value=True)
    monkeypatch.setattr(providers.codex, "logged_in", status)
    claude_status = Mock(return_value={"auth_method": "claude.ai"})
    monkeypatch.setattr(cc, "authentication_status", claude_status)
    args = ["--provider", "claude-code", "--ledger-dir", str(tmp_path / "profile")]
    assert cli.main([*args, "codex", "login", "status"]) == 0
    assert "Codex confirmed" in capsys.readouterr().out
    claude_status.assert_not_called()
    assert cli.main([*args, "/login"]) == 0 and "claude auth status" in capsys.readouterr().out
    status.assert_called_once()
    claude_status.assert_called_once()


def test_expired_deadline_never_starts_a_process(monkeypatch, tmp_path):
    forbidden = Mock(side_effect=AssertionError("unexpected process"))
    monkeypatch.setattr("anaconda_harness.processes.owned_process", forbidden)
    with pytest.raises(ProviderError) as ex:
        cc._capture(["unused"], tmp_path, b"", lambda stream: None, 0)
    assert ex.value.kind == "timeout"
    forbidden.assert_not_called()


@pytest.mark.parametrize("duration", [45, 86400])
def test_request_deadline_also_bounds_the_local_client(native, monkeypatch, duration):
    native("chat")
    deadlines = []
    capture = cc._capture

    def observe(args, cwd, data, reader, deadline, **kwargs):
        deadlines.append(deadline)
        return capture(args, cwd, data, reader, deadline, **kwargs)

    monkeypatch.setattr(cc, "_capture", observe)
    start = time.monotonic()
    limit = start + duration
    providers.get("claude-code").complete("question", MODEL, authorized=True, deadline=limit)
    version, login, request = deadlines
    assert login <= version == request <= limit
    if duration < cc.TIMEOUT_SECONDS:
        assert request == limit
    else:
        assert start + cc.TIMEOUT_SECONDS <= request <= time.monotonic() + cc.TIMEOUT_SECONDS


def test_expired_request_is_refused_before_checking_the_client(monkeypatch):
    monkeypatch.setattr(cc, "verified_binary", Mock(side_effect=AssertionError("unexpected client")))
    with pytest.raises(ProviderError) as caught:
        providers.get("claude-code").complete("question", MODEL, authorized=True, deadline=0)
    assert caught.value.kind == "timeout"
    assert caught.value.execution["provider_calls"] == 0
    cc.verified_binary.assert_not_called()


@pytest.mark.parametrize("deadline", [True, float("nan"), float("inf"), -float("inf"), "60"])
def test_an_invalid_deadline_never_starts_a_client(monkeypatch, deadline):
    monkeypatch.setattr(cc, "verified_binary", Mock(side_effect=AssertionError("unexpected client")))
    with pytest.raises(ValueError, match="prazo"):
        providers.get("claude-code").complete("question", MODEL, authorized=True, deadline=deadline)
    cc.verified_binary.assert_not_called()


def test_prompt_and_tui_require_consent_even_for_pasted_text(native, capsys, monkeypatch, tmp_path):
    trace = native("chat")
    monkeypatch.chdir(tmp_path)
    args = ["--provider", "claude-code", "--model", MODEL, "--prompt", "Qual é o contrato?", "--format", "json"]
    assert cli.main(args) == 1 and not trace.exists()
    assert cli.main([*args, "--authorized"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["answer"] == "Resposta sintética." and result["provider_execution"]["reported_model"] == MODEL
    monkeypatch.setattr(sys, "stdin", io.StringIO("/provedor claude-code\n/login\npergunta\nnão\npergunta\nsim\n/sair\n"))
    assert cli.main([]) == 0
    output = capsys.readouterr().out
    assert "claude auth status" in output and "Resposta sintética." in output
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 2
    rows = recent_attempts(tmp_path / ".anaconda")
    assert len(rows) == 2 and all(row["kind"] == "conversation" and row["state"] == "completed" for row in rows)
    assert rows[1]["attempt_id"] == result["attempt_id"] and rows[1]["provider_execution"] == result["provider_execution"]
    assert all(row["audit_id"] is None and row["commit"] is None for row in rows)
    assert "Qual é o contrato?" not in str(rows) and "Resposta sintética." not in str(rows)
    native("no-auth")
    assert cli.main([*args, "--authorized"]) == 1
    refused = recent_attempts(tmp_path / ".anaconda")[0]
    assert refused["state"] == "refused" and refused["provider_execution"]["outcome"] == "authentication_rejected"


def test_offline_policy_and_privacy_never_start_provider(project, monkeypatch, capsys):
    forbidden = Mock(side_effect=AssertionError("unexpected provider access"))
    monkeypatch.setattr(cc, "verified_binary", forbidden)
    args = [*options(project), "--authorized"]
    assert cli.main([*args, "--analyze"]) == 0
    assert json.loads(capsys.readouterr().out)["method"] == "static_ast"
    set_policy(project[1], project[0], ["src"], [], False)
    assert cli.main(args) == 1 and not recent_attempts(project[1])
    with pytest.raises(ValueError, match="Autorize"):
        cc.review({"contador.py": "total = 2"}, MODEL)
    with pytest.raises(ValueError, match="privacidade"):
        cc.review({"config.py": 'password = "local-demo-private-value"'}, MODEL)
    with pytest.raises(ValueError):
        Conversation().ask("texto", ChatSettings(provider="claude-code", model=MODEL))
    forbidden.assert_not_called()


def test_tampered_provider_receipt_fails_when_read(native, project, capsys):
    native("evidence")
    assert cli.main([*options(project), "--authorized"]) == 0
    report = json.loads(capsys.readouterr().out)
    row, = recent_attempts(project[1])
    assert row["receipt_seal"]["algorithm"] == "sha256-merkle-v1"
    store = _store(project[1])
    with store.connect() as conn, store.transaction(conn):
        (raw,) = conn.execute("SELECT data_json FROM anaconda_provider_receipts WHERE receipt_id=?",
                             (row["attempt_id"],)).fetchone()
        data = json.loads(raw)
        data["provider_execution"]["reported_model"] = "outro"
        conn.execute("UPDATE anaconda_provider_receipts SET data_json=? WHERE receipt_id=?",
                     (json.dumps(data), row["attempt_id"]))
    with pytest.raises(ValueError, match="integridade"):
        recent_attempts(project[1], row["attempt_id"])
    assert load(project[1], report["audit_id"])["provider_execution"]["reported_model"] == MODEL


def test_scoped_prompt_receipt_records_commit_without_storing_question_or_source(native, project, capsys):
    native("chat")
    args = [*options(project), "--prompt", "Explique esta constante.", "--format", "json"]
    assert cli.main([*args, "--authorized"]) == 0
    answer = json.loads(capsys.readouterr().out)
    row, = recent_attempts(project[1], answer["attempt_id"])
    assert row["commit"] == answer["commit"] and len(row["selection_id"]) == 64
    assert row["audit_id"] is None and "total = 2" not in str(row) and "Explique esta constante." not in str(row)


def result_event(**fields):
    return {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
            "stop_reason": "end_turn", "result": json.dumps(REPORT), **fields}


@pytest.mark.parametrize("events,kind", [
    ([result_event(stop_reason="refusal")], "provider_refusal"),
    ([result_event(deferred_tool_use={"name": "x"})], "unexpected_tool"),
    ([result_event(num_turns=True)], "incomplete_response"),
    ([result_event(permission_denials=[{"tool_name": "x"}])], "permission_denied"),
    ([result_event(api_error_status=401)], "authentication_rejected"),
    ([result_event(api_error_status=429)], "rate_limit"),
    ([{"type": "system", "subtype": "api_retry", "error_status": 503}], "provider_error"),
    ([{"type": "system", "subtype": "api_retry", "error_status": 429}], "rate_limit"),
    ([result_event(stop_reason="refusal", modelUsage={MODEL: {}, "other": {}})], "provider_refusal"),
    ([{"type": "assistant", "parent_tool_use_id": "fixture", "message": {"model": MODEL}}], "unexpected_output"),
    ([{"type": "assistant", "message": {"model": MODEL, "content": [{"type": "text", "text": "texto A"}]}},
      result_event(result="texto B")], "integrity_mismatch"),
    ([{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}], "usage_limit"),
    ([{"type": "system", "subtype": "init", "model": "different", "tools": []}], "model_mismatch"),
    ([{"type": "system", "subtype": "init", "tools": ["Write"]}], "unexpected_tool"),
    ([{"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}], "unexpected_tool"),
    ([result_event(modelUsage={MODEL: {}, "other": {}})], "model_mismatch"),
    ([result_event(terminal_reason="interrupted")], "interrupted"),
    ([result_event(terminal_reason="max_turns")], "incomplete_response"),
    ([result_event(), result_event()], "invalid_response"),
    ([], "incomplete_response"),
])
def test_protocol_stops_on_first_refusal_action_or_invalid_completion(events, kind):
    stream = io.BytesIO(b"\n".join(json.dumps(event).encode() for event in events))
    with pytest.raises(ProviderError) as ex:
        cc._read_events(stream, MODEL, cc.Reply())
    assert ex.value.kind == kind


@pytest.mark.parametrize("where", ["system", "assistant", "result", "refusal"])
def test_client_model_ids_cannot_carry_sensitive_data_into_errors_or_receipts(where):
    from uuid import uuid4
    marker = uuid4().hex
    model = "senha:" + marker
    event = {
        "system": {"type": "system", "subtype": "init", "model": model, "tools": []},
        "assistant": {"type": "assistant", "message": {"model": model, "content": []}},
        "result": result_event(modelUsage={model: {}}),
        "refusal": result_event(modelUsage={model: {}}, stop_reason="refusal"),
    }[where]
    reply = cc.Reply()
    with pytest.raises(ProviderError) as error:
        cc._read_events(io.BytesIO(json.dumps(event).encode()), MODEL, reply)
    assert marker not in str(error.value) + str(reply.execution)
    assert error.value.kind == ("provider_refusal" if where == "refusal" else "invalid_response")


def test_refusal_keeps_labeled_partial_usage_without_reading_the_following_event():
    reply = cc.Reply()
    event = {"type": "assistant", "message": {"model": MODEL, "stop_reason": "refusal", "usage": {"input_tokens": 8}}}
    stream = io.BytesIO(json.dumps(event).encode() + b"\n" + b"ignored\n")
    with pytest.raises(ProviderError) as ex:
        cc._read_events(stream, MODEL, reply)
    assert ex.value.kind == "provider_refusal" and stream.readline() == b"ignored\n"
    assert reply.usage == {"input_tokens": 8} and reply.execution == {"reported_model": MODEL, "usage_source": "assistant_message"}


def test_missing_observations_are_unknown_and_diagnostics_are_bounded(monkeypatch):
    reply = cc.Reply(execution={"reported_model": None})
    events = [{"type": "system", "subtype": "init", "model": MODEL}, result_event(usage={"input_tokens": True}),
              {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}]
    cc._read_events(io.BytesIO(b"\n".join(json.dumps(e).encode() for e in events)), MODEL, reply)
    assert reply.execution["reported_model"] is None and reply.usage is None and json.loads(reply.text) == REPORT
    monkeypatch.setattr(cc, "MAX_STREAM_BYTES", 32)
    with pytest.raises(ProviderError) as ex:
        cc._read_events(io.BytesIO(b"x" * 33), MODEL, cc.Reply())
    assert ex.value.kind == "output_limit"
    for data in (b'{"type":"x","type":"result"}\n', b"invalid\n"):
        with pytest.raises(ProviderError) as ex:
            cc._read_events(io.BytesIO(data), MODEL, cc.Reply())
        assert ex.value.kind == "invalid_response"


def test_native_integrity_and_version_before_execution(tmp_path, monkeypatch):
    binary = tmp_path / "claude"
    header = b"MZ00" if os.name == "nt" else b"\xcf\xfa\xed\xfe" if sys.platform == "darwin" else b"\x7fELF"
    binary.write_bytes(header + b"synthetic native header")
    monkeypatch.setattr(cc, "installed_path", lambda: str(binary))
    monkeypatch.delenv("ANACONDA_CLAUDE_CODE_SHA256", raising=False)
    with pytest.raises(ValueError, match="manifesto"):
        cc.verified_binary()
    monkeypatch.setenv("ANACONDA_CLAUDE_CODE_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="difere"):
        cc.verified_binary()
    digest = sha256(binary.read_bytes()).hexdigest()
    monkeypatch.setenv("ANACONDA_CLAUDE_CODE_SHA256", digest)
    assert cc.verified_binary() == ([str(binary)], digest)
    binary.write_bytes(b"#!/bin/sh\n")
    monkeypatch.setenv("ANACONDA_CLAUDE_CODE_SHA256", sha256(binary.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="nativo"):
        cc.verified_binary()
    for version in (b"2.1.284\n", b"garbage", b"2.1.300" + b" " * 300):
        with pytest.raises(ProviderError) as ex:
            cc._version(io.BytesIO(version))
        assert ex.value.kind == "unsupported_protocol"
    with pytest.raises(ValueError, match="ID exato"):
        cc.complete("pergunta sintética", "sonnet", authorized=True)


def test_provider_timeout_and_interruption_record_attempt(project, native, monkeypatch):
    native("sleep")
    monkeypatch.setattr(cc, "TIMEOUT_SECONDS", 1)
    assert cli.main([*options(project), "--authorized"]) == 1
    row, = recent_attempts(project[1])
    assert row["state"] == "failed" and row["provider_execution"]["outcome"] == "timeout"

    def stop(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(cc, "verified_binary", stop)
    assert cli.main([*options(project), "--authorized"]) == 130
    row = recent_attempts(project[1])[0]
    assert row["state"] == "interrupted" and row["provider_execution"]["outcome"] == "interrupted"


@pytest.mark.parametrize("kind", ["model_refusal_fallback", "model_refusal_no_fallback"])
def test_explicit_refusal_ends_stream_before_any_later_success(kind):
    event = {"type": "system", "subtype": kind, "model": MODEL}
    later = json.dumps(result_event(modelUsage={MODEL: {}})).encode()
    stream = io.BytesIO(json.dumps(event).encode() + b"\n" + later)
    with pytest.raises(ProviderError) as exc:
        cc._read_events(stream, MODEL, cc.Reply())
    assert exc.value.kind == "provider_refusal" and stream.read() == later


def test_hook_observations_keep_counts_and_drop_names_text_and_paths():
    events = [{"type": "system", "subtype": "init", "model": MODEL, "permissionMode": "plan",
               "plugins": ["private-plugin"], "skills": ["private-skill"]},
              {"type": "system", "subtype": "hook_started", "name": "private-name"},
              result_event(modelUsage={MODEL: {}}),
              {"type": "system", "subtype": "hook_response", "stdout": "private-output"}]
    reply = cc.Reply()
    cc._read_events(io.BytesIO(b"\n".join(json.dumps(e).encode() for e in events)), MODEL, reply)
    assert reply.execution["observed_permission_mode"] == "plan"
    assert reply.execution["observed_plugins_count"] == reply.execution["observed_skills_count"] == 1
    assert reply.execution["hook_events"] == {"hook_started": 1, "hook_response": 1}
    assert "private-" not in str(reply.execution)


def test_auth_preference_uses_official_metadata_and_only_exposes_allowlisted_values(native, monkeypatch):
    trace = native("chat")
    monkeypatch.setenv("ANACONDA_CLAUDE_AUTH_MODE", "subscription")
    status = cc.authentication_status()
    assert status["auth_method"] == "claude.ai" and status["observed_plan"] == "pro"
    assert "DIAGNOSTICO-PRIVADO" not in str(status)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unit-test-sentinel")
    assert cc.authentication_status()["auth_route_compatible"] is False
    with pytest.raises(ProviderError) as exc:
        cc.complete("Texto de teste", MODEL, authorized=True)
    assert exc.value.kind == "access_rejected" and not trace.exists()
    assert "sentinel" not in str(exc.value.execution)
    monkeypatch.setenv("ANACONDA_CLAUDE_AUTH_MODE", "client")
    assert cc.authentication_status()["auth_route_compatible"] is True


def test_subscription_rejects_explicit_vertex_override_before_submission(native, project, monkeypatch, capsys):
    trace = native("chat")
    monkeypatch.setenv("CLAUDE_CODE_USE_VERTEX", "1")
    assert cli.main([*options(project), "--authorized"]) == 1
    assert "A variável CLAUDE_CODE_USE_VERTEX deste terminal desvia" in capsys.readouterr().err
    attempt, = recent_attempts(project[1])
    assert attempt["state"] == "refused" and attempt["provider_execution"]["outcome"] == "access_rejected"
    assert attempt["provider_execution"]["provider_calls"] == 0 and not trace.exists()


@pytest.mark.parametrize("raw", [b"not json", b'{"authMethod":"claude.ai","authMethod":"none"}',
                                 b'{"authMethod":[]}', b'{"authMethod":"claude.ai","loggedIn":1}'])
def test_invalid_auth_status_never_becomes_an_authenticated_session(raw):
    with pytest.raises(ProviderError) as error:
        cc._auth_metadata(io.BytesIO(raw))
    assert error.value.kind == "invalid_response"


def test_personal_mode_requires_a_recognized_plan_when_client_omits_it(monkeypatch, tmp_path):
    monkeypatch.setenv("ANACONDA_CLAUDE_AUTH_MODE", "subscription")
    monkeypatch.setattr(cc, "_capture", lambda *a, **kw: {"auth_method": "claude.ai"})
    with pytest.raises(ProviderError) as exc:
        cc._check_auth([], tmp_path, 1, {})
    assert exc.value.kind == "access_rejected"


@pytest.mark.parametrize("system, removal", [("nt", "Remove-Item Env:ANTHROPIC_API_KEY"), ("posix", "unset ANTHROPIC_API_KEY")])
def test_an_incompatible_login_says_what_to_change(monkeypatch, system, removal):
    good = {"logged_in": True, "auth_method": "claude.ai", "auth_provider": "firstParty"}
    assert "claude auth login" in cc._incompatible({**good, "auth_method": "api_key"}) and "claude auth login" in cc._incompatible({**good, "auth_provider": "bedrock"})
    assert "informou o plano team" in cc._incompatible({**good, "observed_plan": "team"}) and "não informou o plano" in cc._incompatible(good)
    monkeypatch.setattr(cc, "os", type("System", (), {"name": system, "environ": {"PATH": "x", "ANTHROPIC_API_KEY": "unit-test-sentinel"}}))
    message = cc._incompatible(good)
    assert removal in message and "sentinel" not in message and "ANACONDA_CLAUDE_AUTH_MODE=client" in message


def test_auth_status_limit_counts_whitespace():
    with pytest.raises(ProviderError) as exc:
        cc._auth_metadata(io.BytesIO(b" " * 32769))
    assert exc.value.kind == "output_limit"


@pytest.mark.parametrize("missing", ["loggedIn", "apiProvider", "subscriptionType"])
def test_incomplete_subscription_metadata_stops_before_submission(monkeypatch, tmp_path, missing):
    value = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "Pro"}
    del value[missing]
    monkeypatch.setenv("ANACONDA_CLAUDE_AUTH_MODE", "subscription")
    monkeypatch.setattr(cc, "_capture", lambda *a, **kw: cc._auth_metadata(io.BytesIO(json.dumps(value).encode())))
    execution = {}
    with pytest.raises(ProviderError) as error:
        cc._check_auth([], tmp_path, 1, execution)
    assert error.value.kind == "access_rejected" and execution["auth_route_compatible"] is False


@pytest.mark.parametrize("event,outcome", [
    ({"type": "system", "subtype": "model_refusal_fallback", "error_status": 429}, "provider_refusal"),
    ({"type": "system", "subtype": "model_refusal_no_fallback",
      "session_id": "b1234567-1234-4234-8234-123456789abc"}, "session_mismatch"),
    ({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"},
      "session_id": "b1234567-1234-4234-8234-123456789abc"}, "session_mismatch"),
    ({"type": "system", "subtype": "model_refusal_fallback", "parent_tool_use_id": "nested"}, "unexpected_output"),
])
def test_terminal_outcomes_belong_to_the_observed_session(event, outcome):
    reply = cc.Reply(execution={"provider_session_id": "a1234567-1234-4234-8234-123456789abc"})
    with pytest.raises(ProviderError) as error:
        cc._read_events(io.BytesIO(json.dumps(event).encode()), MODEL, reply)
    assert error.value.kind == outcome


@pytest.mark.parametrize("ending, kind, words", [
    ("sys.stderr.write(\"error: unknown option '--permission-prompts'\"); sys.exit(1)", "client_outdated", "não aceita uma opção"),
    # os._exit takes a signed C int. Windows reports the same bits as an unsigned exit status.
    ("os.kill(os.getpid(), 9)" if os.name != "nt" else "os._exit(0xC0000005 - (1 << 32))", "client_crashed", "fechou sozinho"),
    ("sys.exit(3)", "provider_error", "código 3"),
    ("sys.exit(0)", "incomplete_response", "encerrou sem um resultado final")])
def test_a_client_that_ends_without_a_result_says_why(tmp_path, monkeypatch, ending, kind, words):
    script = tmp_path / "client.py"
    script.write_text("import json, os, sys\nif '--version' in sys.argv: print('2.1.300'); sys.exit()\n"
                      "if 'auth' in sys.argv: print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'pro'})); sys.exit()\n"
                      "sys.stdin.read()\nprint(json.dumps({'type': 'system', 'subtype': 'init', 'model': sys.argv[-1], 'tools': []}), flush=True)\n" + ending + "\n", encoding="utf-8")
    monkeypatch.setattr(cc, "verified_binary", lambda: ([sys.executable, "-I", str(script)], PIN))
    monkeypatch.setattr(cc, "_BREAKER", cc.CircuitBreaker())
    with pytest.raises(ProviderError) as error:
        cc.complete("Texto de teste", MODEL, authorized=True)
    assert error.value.kind == kind and words in str(error.value) and error.value.execution["provider_calls"] == 1
    if os.name == "nt" and kind == "client_crashed":
        assert "0xc0000005" in str(error.value)
