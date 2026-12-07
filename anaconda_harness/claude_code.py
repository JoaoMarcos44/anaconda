"""Text-only reviews through the operator's verified native Claude Code installation."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from .executables import select, verified
from .provenance import Reply, begin, finish, session
from .privacy import display_path
from .processes import _remaining, capture as _capture, owned_process
from .review import MAX_REPLY_BYTES, SCHEMA, TIMEOUT_SECONDS, ProviderError, render_prompt, submission_prompt, unique_object, validate_settings


MAX_INPUT_BYTES = 10_000_000
MAX_STREAM_BYTES = 2 * 1024 * 1024
MIN_VERSION = (2, 1, 285)
_SETTINGS = json.dumps({
    "fallbackModel": [], "switchModelsOnFlag": False,
    "env": {
        "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
        "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
        "CLAUDE_CODE_MAX_RETRIES": "0", "CLAUDE_CODE_RETRY_WATCHDOG": "0",
    },
}, separators=(",", ":"))
_TOKEN_FIELDS = {
    "input_tokens": "input_tokens", "output_tokens": "output_tokens",
    "cache_read_input_tokens": "cached_input_tokens", "cache_creation_input_tokens": "cache_creation_input_tokens",
}


def installed_path() -> str | None:
    return select("claude.exe" if os.name == "nt" else "claude", native_windows=os.name == "nt")


def verified_binary() -> tuple[list[str], str]:
    return verified(installed_path(), "ANACONDA_CLAUDE_CODE_SHA256", "Claude Code")


def audit_prompt(files: dict[str, str], *, skill: str | None = None) -> str:
    contract = json.dumps(json.loads(SCHEMA.read_bytes()), ensure_ascii=False, separators=(",", ":"))
    return "Return only a JSON object matching this schema, without Markdown.\n" + contract + "\n" + render_prompt(files, skill=skill)


def _safe_model(value):
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", value)
            and display_path(value) == value)


def _model(reply, value, requested, *, observed=True):
    if value is None:
        return
    if not _safe_model(value):
        raise ProviderError("invalid_response", "O Claude Code informou um identificador de modelo inválido.")
    if observed:
        reply.execution["reported_model"] = value
    if value != requested:
        if observed:
            reply.execution["identity_status"] = "mismatch"
        raise ProviderError("model_mismatch", "O modelo informado pelo Claude Code difere do solicitado. Revisão interrompida.")


def _refusal(event):
    code = event.get("api_error_status") or event.get("error_status")
    kind = event.get("error")
    if isinstance(kind, dict):
        kind = kind.get("type")
    if code == 401 or kind in ("authentication_failed", "authentication_error", "cloud_credential_error"):
        raise ProviderError("authentication_rejected", "O Claude Code recusou a autenticação. Confira claude auth status.")
    if code == 403 or kind in ("oauth_org_not_allowed", "model_not_found", "account_on_hold", "permission_error"):
        raise ProviderError("access_rejected", "A conta ou a política do Claude Code recusou o acesso.")
    if code == 429 or kind in ("rate_limit", "rate_limit_error"):
        raise ProviderError("rate_limit", "O Claude Code informou um limite de uso.")
    if event.get("stop_reason") == "refusal" or kind == "refusal" or event.get("permission_denials"):
        raise ProviderError("provider_refusal", "O Claude Code recusou a solicitação ou uma permissão.")


def _usage(reply, usage, source):
    if isinstance(usage, dict):
        counts = {dst: usage[src] for src, dst in _TOKEN_FIELDS.items()
                  if type(usage.get(src)) is int and usage[src] >= 0}
        if counts:
            reply.usage = counts
            reply.execution["usage_source"] = source


def _result(event, reply, requested):
    _usage(reply, event.get("usage"), "result")
    for key in ("duration_ms", "duration_api_ms"):
        value = event.get(key)
        if type(value) is int and value >= 0:
            reply.execution[key] = value
    cost = event.get("total_cost_usd")
    if type(cost) in (float, int) and 0 <= cost < 1e15 and math.isfinite(cost):
        reply.execution["estimated_cost_usd"] = cost
    model_usage = event.get("modelUsage")
    if isinstance(model_usage, dict) and len(model_usage) == 1:
        observed = next(iter(model_usage))
        if _safe_model(observed):
            reply.execution["reported_model"] = observed
    _refusal(event)
    if model_usage is not None:
        if not isinstance(model_usage, dict) or len(model_usage) > 1:
            raise ProviderError("model_mismatch", "O Claude Code informou uso incompatível com um único modelo.")
        if model_usage:
            _model(reply, next(iter(model_usage)), requested)
    if event.get("deferred_tool_use"):
        raise ProviderError("provider_refusal", "O Claude Code informou uma ação pendente de permissão.")
    if (event.get("subtype") != "success" or event.get("is_error") is not False
            or event.get("stop_reason") != "end_turn" or type(event.get("num_turns")) is not int or event["num_turns"] != 1
            or event.get("terminal_reason") not in (None, "completed")):
        raise ProviderError("incomplete_response", "O Claude Code não concluiu a revisão textual.")
    value = event.get("result")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_REPLY_BYTES:
        raise ProviderError("invalid_response", "A resposta final do Claude Code está vazia ou excede o limite.")
    reply.text = value


def _read_events(stream, requested, reply):
    total = 0
    completed = False
    last_text = last_model = None
    while line := stream.readline(MAX_STREAM_BYTES - total + 1):
        total += len(line)
        if total > MAX_STREAM_BYTES:
            raise ProviderError("output_limit", "O fluxo de saída do Claude Code excedeu o limite.")
        try:
            event = json.loads(line, object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            raise ProviderError("invalid_response", "Evento JSON inválido do Claude Code.") from None
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info")
            if not isinstance(info, dict):
                raise ProviderError("invalid_response", "Evento de limite de uso inválido do Claude Code.")
            if info.get("status") == "rejected":
                raise ProviderError("rate_limit", "O Claude Code informou um limite de uso.")
            continue
        if not isinstance(event, dict) or completed:
            raise ProviderError("invalid_response", "Fluxo de eventos inválido do Claude Code.")
        kind = event.get("type")
        if event.get("parent_tool_use_id") is not None:
            raise ProviderError("unexpected_output", "O Claude Code informou uma resposta de outra execução.")
        session(reply.execution, event.get("session_id"))
        if kind == "result":
            _result(event, reply, requested)
            if last_text is not None and last_text != reply.text:
                raise ProviderError("integrity_mismatch", "O texto final diverge da última mensagem textual do Claude Code.")
            if not event.get("modelUsage"):
                reply.execution["reported_model"] = last_model if last_text is not None else None
            completed = True
        elif kind == "assistant":
            message = event.get("message")
            if isinstance(message, dict):
                _usage(reply, message.get("usage"), "assistant_message")
                if message.get("model") == requested:
                    reply.execution["reported_model"] = requested
            _refusal(event)
            if event.get("error"):
                raise ProviderError("provider_error", "O Claude Code informou um erro do provedor.")
            if not isinstance(message, dict):
                raise ProviderError("invalid_response", "Mensagem inválida do Claude Code.")
            _refusal(message)
            _model(reply, message.get("model"), requested)
            blocks = message.get("content")
            if not isinstance(blocks, list) or any(
                not isinstance(block, dict) or block.get("type") not in {"text", "thinking", "redacted_thinking"}
                for block in blocks
            ):
                raise ProviderError("provider_refusal", "O Claude Code solicitou uma ação fora da revisão textual.")
            texts = [block.get("text") for block in blocks if block["type"] == "text"]
            if any(not isinstance(value, str) for value in texts):
                raise ProviderError("invalid_response", "Bloco textual inválido do Claude Code.")
            last_text = texts[0] if len(texts) == 1 else None
            last_model = message.get("model")
        elif kind == "system" and event.get("subtype") == "init":
            _model(reply, event.get("model"), requested, observed=False)
            if event.get("tools"):
                raise ProviderError("provider_refusal", "O Claude Code iniciou com ferramentas ativas.")
        elif kind == "system" and event.get("subtype") in {"api_retry", "permission_denied"}:
            _refusal(event)
            if event["subtype"] == "permission_denied":
                raise ProviderError("provider_refusal", "O Claude Code recusou uma permissão.")
            raise ProviderError("provider_error", "O Claude Code informou uma nova tentativa de transporte.")
        elif kind != "system":
            raise ProviderError("invalid_response", "Evento fora da revisão textual do Claude Code.")
    if not completed:
        raise ProviderError("incomplete_response", "O Claude Code encerrou sem um resultado final.")


def _version(stream):
    raw = stream.read(257)
    match = re.fullmatch(rb"(\d+)\.(\d+)\.(\d+)(?: \(Claude Code\))?\s*", raw) if len(raw) <= 256 else None
    if not match or tuple(map(int, match.groups())) < MIN_VERSION:
        raise ProviderError("unsupported_protocol", "Use o Claude Code nativo 2.1.285 ou posterior.")
    return ".".join(part.decode("ascii") for part in match.groups())


def complete(prompt: str, model: str, *, authorized: bool = False) -> Reply:
    if authorized is not True:
        raise ValueError("Autorize explicitamente o envio ao Claude Code.")
    validate_settings("claude-code", model, False, None)
    data = prompt.encode("utf-8")
    if not data or len(data) > MAX_INPUT_BYTES:
        raise ValueError("O prompt do Claude Code está vazio ou excede o limite de stdin.")
    started = time.monotonic()
    deadline = started + TIMEOUT_SECONDS
    reply = Reply(execution=begin("claude-code-cli", model, {"protocol": "claude-print-text-v1", "model": model,
                                 "settings": json.loads(_SETTINGS), "tools": [], "max_turns": 1, "timeout": TIMEOUT_SECONDS}))
    reply.execution["prompt_sha256"] = hashlib.sha256(data).hexdigest()
    try:
        argv, digest = verified_binary()
        reply.execution["binary_sha256"] = digest
        with tempfile.TemporaryDirectory(prefix="anaconda-claude-") as cwd:
            if any((parent / ".git").exists() for parent in Path(cwd).resolve().parents):
                raise ProviderError("unsafe_workspace", "Selecione um diretório temporário fora de um checkout Git.")
            reply.execution["cli_version"] = _capture([*argv, "--version"], cwd, b"", _version, deadline)
            with owned_process([*argv, "auth", "status"], cwd=cwd, stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as status:
                try:
                    status.communicate(input=b"", timeout=min(10, _remaining(deadline)))
                except subprocess.TimeoutExpired:
                    raise ProviderError("timeout", "A consulta de autenticação do Claude Code excedeu o limite.") from None
                if status.returncode:
                    raise ProviderError("authentication_rejected", "O Claude Code não confirmou o login. Use claude auth status.")
            args = [*argv, "-p", "--input-format", "text", "--output-format", "stream-json", "--verbose",
                    "--no-session-persistence", "--disable-slash-commands", "--tools", "", "--disallowedTools", "*",
                    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--permission-prompts", "none", "--max-turns", "1",
                    "--settings", _SETTINGS, "--model", model]
            _capture(args, cwd, data, lambda stream: _read_events(stream, model, reply), deadline)
        return finish(reply, model)
    except OSError:
        error = ProviderError("transport_error", "Falha local ao acessar o cliente Claude Code ou a sua saída.")
        error.execution, error.usage, error.reported_model = reply.execution, reply.usage, reply.execution.get("reported_model")
        raise error from None
    except (ProviderError, KeyboardInterrupt) as exc:
        exc.execution = reply.execution
        exc.usage = reply.usage
        exc.reported_model = reply.execution.get("reported_model")
        raise
    finally:
        reply.execution["elapsed_ms"] = round((time.monotonic() - started) * 1000)


def review(files: dict[str, str], model: str, *, skill: str | None = None, authorized: bool = False) -> Reply:
    return complete(submission_prompt(files, skill=skill, render=audit_prompt), model, authorized=authorized)
