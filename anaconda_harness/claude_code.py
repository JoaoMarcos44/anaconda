"""Text-only reviews through the operator's verified native Claude Code installation."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import time

from . import motion
from .executables import crashed, install_command, select, verified
from .circuit_breaker import CircuitBreaker
from .provenance import Reply, begin, finish, session
from .processes import capture as _capture, temporary_workdir
from .review import (MAX_REPLY_BYTES, SCHEMA, TIMEOUT_SECONDS, ProviderError, _CheckedPrompt, input_bytes, render_prompt,
                     request_limits, submission_prompt, unique_object, valid_model_id, validate_settings)


MAX_STREAM_BYTES = 2 * 1024 * 1024
MIN_VERSION = (2, 1, 285)
_BREAKER = CircuitBreaker()
CHAT_RETRIES = 2  # a formal review makes one request, and a chat can wait for a connection that comes back
_SETTINGS = json.dumps({
    "fallbackModel": [], "switchModelsOnFlag": False, "disableAllHooks": True, "includeGitInstructions": False,
    "env": {
        "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
        "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
        "CLAUDE_CODE_MAX_RETRIES": "0", "CLAUDE_CODE_RETRY_WATCHDOG": "0",
    },
}, separators=(",", ":"))
# Keep the operator's CLAUDE.md, memory and attachments (skill list, file notes) out of every call.
# CLAUDE_CODE_DISABLE_ATTACHMENTS is ignored in project settings, so these go in the process environment.
_ISOLATION_ENV = {"CLAUDE_CODE_DISABLE_ATTACHMENTS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                  "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1"}
_TOKEN_FIELDS = {
    "input_tokens": "input_tokens", "output_tokens": "output_tokens",
    "cache_read_input_tokens": "cached_input_tokens", "cache_creation_input_tokens": "cache_creation_input_tokens",
}


def _settings(retries: int) -> str:
    """The settings of a call that can ask again this many times after a dropped connection or a busy service."""
    values = json.loads(_SETTINGS)
    values["env"]["CLAUDE_CODE_MAX_RETRIES"] = str(retries)
    return json.dumps(values, separators=(",", ":"))


def installed_path() -> str | None:
    return select("claude.exe" if os.name == "nt" else "claude", native_windows=os.name == "nt")


def verified_binary() -> tuple[list[str], str]:
    return verified(installed_path(), "ANACONDA_CLAUDE_CODE_SHA256", "Claude Code")


def audit_prompt(files: dict[str, str], *, skill: str | None = None, case_focus: dict | None = None) -> str:
    contract = json.dumps(json.loads(SCHEMA.read_bytes()), ensure_ascii=False, separators=(",", ":"))
    return "Return only a JSON object matching this schema, without Markdown.\n" + contract + "\n" + render_prompt(files, skill=skill, case_focus=case_focus)


def _model(reply, value, requested, *, observed=True):
    if value is None:
        return
    if not valid_model_id(value):
        raise ProviderError("invalid_response", "O Claude Code informou um identificador de modelo inválido.")
    if observed:
        reply.execution["reported_model"] = value
    if value != requested:
        if observed:
            reply.execution["identity_status"] = "mismatch"
        raise ProviderError("model_mismatch", f"O Claude Code respondeu com o modelo {value}, e não com o que você pediu. A resposta foi descartada. Use /modelo {value} para aceitar esse modelo.")


def _back_at(info) -> str:
    """The time when a usage limit ends, from the seconds since 1970 that the client gives."""
    value = info.get("resetsAt")
    now = time.time()
    if type(value) not in (int, float) or not now < value < now + 60 * 24 * 60 * 60:
        return ""
    moment, today = time.localtime(value), time.localtime(now)
    return time.strftime("%H:%M" if moment[:3] == today[:3] else "%Y-%m-%d %H:%M", moment)


def _limited(when: str) -> ProviderError:
    if len(when) == 5:
        return ProviderError("usage_limit", f"Você atingiu o limite de uso do seu plano no Claude Code. Ele volta às {when}.")
    if when:
        return ProviderError("usage_limit", f"Você atingiu o limite de uso do seu plano no Claude Code. Ele volta em {when}.")
    return ProviderError("usage_limit", "Você atingiu o limite de uso do seu plano no Claude Code.")


_TOO_LONG = "A resposta passou do tamanho máximo do Claude Code. Peça uma resposta menor ou divida a pergunta."


def _refusal(event, *, allow_retry=False):
    statuses = event.get("api_error_status"), event.get("error_status")
    kind = event.get("error")
    if isinstance(kind, dict):
        kind = kind.get("type")
    if (event.get("stop_reason") == "refusal" or kind == "refusal"
            or event.get("subtype") in ("model_refusal_no_fallback", "model_refusal_fallback")
            or event.get("type") in ("model_refusal_no_fallback", "model_refusal_fallback")):
        raise ProviderError("provider_refusal", "O Claude Code informou uma recusa de conteúdo.")
    if 401 in statuses or kind in ("authentication_failed", "authentication_error", "cloud_credential_error"):
        raise ProviderError("authentication_rejected", "O Claude recusou a autenticação. Rode claude auth login em um terminal e tente de novo.")
    if 403 in statuses or kind in ("oauth_org_not_allowed", "model_not_found", "account_on_hold", "permission_error"):
        raise ProviderError("access_rejected", "A conta do Claude não tem acesso a este modelo ou recurso. Use /modelos para escolher outro.")
    if kind == "billing_error":
        raise ProviderError("usage_limit", "O crédito da conta do Claude acabou. Confira o plano e os créditos da conta.")
    if event.get("terminal_reason") == "prompt_too_long":
        raise ProviderError("context_incomplete", "O pedido não coube na janela do modelo. Use /limpar para recomeçar a conversa ou diminua /orcamento.")
    if kind == "max_output_tokens":
        raise ProviderError("incomplete_response", _TOO_LONG)
    if event.get("terminal_reason") in ("interrupted", "cancelled", "canceled"):
        raise ProviderError("interrupted", "O Claude Code informou que a execução foi interrompida.")
    if event.get("permission_denials") or event.get("subtype") == "permission_denied":
        raise ProviderError("permission_denied", "O Claude Code informou uma permissão negada.")
    retry = event.get("subtype") == "api_retry"
    if retry and allow_retry:
        return  # Only transient failures can wait for the client's next attempt.
    code = statuses[0] or statuses[1]
    if code == 429 or kind in ("rate_limit", "rate_limit_error"):
        raise ProviderError("rate_limit", "O Claude Code recebeu pedidos demais ou o seu limite de uso acabou. Espere alguns minutos e tente de novo.")
    if (type(code) is int and 500 <= code <= 599) or (code is None and kind in ("overloaded_error", "server_error", "service_unavailable")):
        error = ProviderError("provider_error" if retry else "service_unavailable", "O serviço do Claude está sobrecarregado ou fora do ar. Espere alguns minutos e tente de novo.")
        if retry:
            error.transient = True
        raise error
    if code is None and kind in ("connection_error", "api_connection_error", "timeout_error"):
        raise ProviderError("network_error", "A conexão com o Claude caiu e não voltou. Confira a internet e tente de novo.")


def _check_aborted(*parts):
    for part in parts:
        if isinstance(part, dict) and "aborted" in part:
            if type(part["aborted"]) is not bool:
                raise ProviderError("invalid_response", "O Claude Code informou um estado de interrupção inválido.")
            if part["aborted"]:
                raise ProviderError("interrupted", "O Claude Code informou que a execução foi interrompida.")


def _of_text(text: str) -> ProviderError:
    """The error for a message that the client writes in the place of an answer. The text is not kept."""
    text = text.casefold()
    if "prompt is too long" in text:
        return ProviderError("context_incomplete", "O pedido não coube na janela do modelo. Use /limpar para recomeçar a conversa ou diminua /orcamento.")
    if "proxy or gateway" in text or "connection" in text or "timed out" in text:
        return ProviderError("network_error", "A conexão com o Claude caiu e não voltou. Confira a internet e tente de novo.")
    return ProviderError("provider_error", "O Claude Code informou um erro do provedor.")


def _usage(reply, usage, source):
    if isinstance(usage, dict):
        counts = {dst: usage[src] for src, dst in _TOKEN_FIELDS.items()
                  if type(usage.get(src)) is int and usage[src] >= 0}
        if counts:
            # These are snapshots of a single turn. Keep omitted counters, but never add a repeated one.
            previous = reply.usage or {}
            reply.usage = previous | counts
            reply.execution["usage_source"] = "assistant_message" if previous.keys() - counts.keys() else source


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
        if valid_model_id(observed):
            reply.execution["reported_model"] = observed
    _refusal(event)
    _check_aborted(event)
    if model_usage is not None:
        if not isinstance(model_usage, dict) or len(model_usage) > 1:
            raise ProviderError("model_mismatch", "O Claude Code informou uso incompatível com um único modelo.")
        if model_usage:
            _model(reply, next(iter(model_usage)), requested)
    if event.get("deferred_tool_use"):
        raise ProviderError("unexpected_tool", "O Claude Code informou uma solicitação de ferramenta pendente.")
    if (event.get("subtype") != "success" or event.get("is_error") is not False
            or event.get("stop_reason") != "end_turn" or type(event.get("num_turns")) is not int or event["num_turns"] != 1
            or event.get("terminal_reason") not in (None, "completed")):
        raise ProviderError("incomplete_response", "O Claude Code não concluiu a revisão textual.")
    value = event.get("result")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_REPLY_BYTES:
        raise ProviderError("invalid_response", "A resposta final do Claude Code está vazia ou excede o limite.")
    reply.text = value


def _read_events(stream, requested, reply, *, retries=0, preview=None):
    total = 0
    completed = False
    last_text = last_model = None
    draft = ""
    draft_bytes = 0
    text_index = None
    in_message = False
    while line := stream.readline(MAX_STREAM_BYTES - total + 1):
        total += len(line)
        if total > MAX_STREAM_BYTES:
            raise ProviderError("output_limit", "O fluxo de saída do Claude Code excedeu o limite.")
        try:
            event = json.loads(line, object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            raise ProviderError("invalid_response", "Evento JSON inválido do Claude Code.") from None
        if not isinstance(event, dict):
            raise ProviderError("invalid_response", "Fluxo de eventos inválido do Claude Code.")
        kind = event.get("type")
        if event.get("parent_tool_use_id") is not None:
            raise ProviderError("unexpected_output", "O Claude Code informou uma resposta de outra execução.")
        session(reply.execution, event.get("session_id"))
        if kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            if not isinstance(info, dict):
                raise ProviderError("invalid_response", "Evento de limite de uso inválido do Claude Code.")
            if info.get("status") == "rejected":
                raise _limited(_back_at(info))
            continue
        if kind in ("system", "model_refusal_no_fallback", "model_refusal_fallback"):
            _refusal(event, allow_retry=bool(retries))
            _check_aborted(event)
        if kind == "system" and event.get("subtype") in ("hook_started", "hook_progress", "hook_response"):
            counters = reply.execution.setdefault("hook_events", {})
            event_type = event["subtype"]
            counters[event_type] = counters.get(event_type, 0) + 1
            continue
        if completed:
            raise ProviderError("invalid_response", "Evento adicional após o resultado do Claude Code.")
        if kind == "stream_event" and preview is not None:
            part = event.get("event")
            if not isinstance(part, dict):
                raise ProviderError("invalid_response", "Evento JSON inválido do Claude Code.")
            step = part.get("type")
            fragment = ""
            if step == "message_start":
                draft, draft_bytes, text_index = "", 0, None
                message = part.get("message")
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    raise ProviderError("invalid_response", "Mensagem inválida do Claude Code.")
                _model(reply, message.get("model"), requested, observed=False)
                preview.start_message()
                in_message = True
            elif step == "content_block_start":
                block = part.get("content_block")
                if not isinstance(block, dict):
                    raise ProviderError("invalid_response", "Blocos inválidos na mensagem do Claude Code.")
                if block.get("type") in ("tool_use", "server_tool_use", "mcp_tool_use"):
                    raise ProviderError("unexpected_tool", "O Claude Code solicitou uma ferramenta na revisão textual.")
                text_index = part.get("index") if in_message and block.get("type") == "text" else None
                if text_index is not None:
                    fragment = block.get("text", "")
            elif step == "content_block_delta" and text_index is not None and part.get("index") == text_index:
                delta = part.get("delta")
                if isinstance(delta, dict) and delta.get("type") == "text_delta":
                    fragment = delta.get("text")
            elif step in {"content_block_stop", "message_stop"}:
                text_index = None
                if step == "message_stop":
                    in_message = False
                    draft = ""
            # Public text blocks share the Markdown fences and copy numbers of one answer.
            if not isinstance(fragment, str):
                raise ProviderError("invalid_response", "Bloco textual inválido do Claude Code.")
            if fragment:
                draft_bytes += len(fragment.encode("utf-8", "surrogatepass"))
                if draft_bytes > MAX_REPLY_BYTES:
                    draft, text_index, in_message = "", None, False
                    preview.clear()
                else:
                    # A JSON patch can split its newline escape across two events.
                    split_newline = draft.endswith("\\") and fragment.startswith("n")
                    draft += fragment
                    if "\n" in fragment or r"\n" in fragment or split_newline:
                        preview.update(draft, complete=False)
        elif kind == "result":
            _result(event, reply, requested)
            if last_text is not None and last_text != reply.text:
                raise ProviderError("integrity_mismatch", "O texto final diverge da última mensagem textual do Claude Code.")
            if not event.get("modelUsage"):
                reply.execution["reported_model"] = last_model if last_text is not None else None
            if preview and last_text is None:
                preview.update(reply.text)
            completed = True
        elif kind == "assistant":
            motion.reconnecting("Claude Code")
            message = event.get("message")
            if isinstance(message, dict):
                _usage(reply, message.get("usage"), "assistant_message")
                if message.get("model") == requested:
                    reply.execution["reported_model"] = requested
            _refusal(event)
            if isinstance(message, dict):
                _refusal(message)
            _check_aborted(event, message)
            blocks = message.get("content") if isinstance(message, dict) else None
            if event.get("error"):
                texts = [block.get("text") for block in blocks if isinstance(block, dict)] if isinstance(blocks, list) else []
                raise _of_text(" ".join(text for text in texts if isinstance(text, str)))
            if not isinstance(message, dict):
                raise ProviderError("invalid_response", "Mensagem inválida do Claude Code.")
            _model(reply, message.get("model"), requested)
            if not isinstance(blocks, list) or any(not isinstance(block, dict) for block in blocks):
                raise ProviderError("invalid_response", "Blocos inválidos na mensagem do Claude Code.")
            for block in blocks:
                if block.get("type") == "refusal":
                    raise ProviderError("provider_refusal", "O Claude Code informou uma recusa de conteúdo.")
                if block.get("type") in ("tool_use", "server_tool_use", "mcp_tool_use"):
                    raise ProviderError("unexpected_tool", "O Claude Code solicitou uma ferramenta na revisão textual.")
                if block.get("type") not in ("text", "thinking", "redacted_thinking"):
                    raise ProviderError("invalid_response", "Tipo de bloco desconhecido do Claude Code.")
            texts = [block.get("text") for block in blocks if block["type"] == "text"]
            if any(not isinstance(value, str) for value in texts):
                raise ProviderError("invalid_response", "Bloco textual inválido do Claude Code.")
            last_text = texts[0] if len(texts) == 1 else None
            last_model = message.get("model")
            if preview:
                # A provisional preview can span blocks. Only the result establishes their final text.
                if any(texts) and sum(map(len, texts)) <= MAX_REPLY_BYTES:
                    preview.update("".join(texts))
                else:
                    preview.clear()
        elif kind == "system" and event.get("subtype") == "init":
            _model(reply, event.get("model"), requested, observed=False)
            mode = event.get("permissionMode")
            if mode in ("default", "plan", "acceptEdits", "dontAsk", "auto", "bypassPermissions"):
                reply.execution["observed_permission_mode"] = mode
            for key in ("plugins", "skills", "mcp_servers"):
                if isinstance(event.get(key), list):
                    reply.execution["observed_" + key + "_count"] = len(event[key])
            if event.get("tools"):
                raise ProviderError("unexpected_tool", "O Claude Code iniciou com ferramentas ativas.")
        elif kind == "system" and event.get("subtype") == "api_retry":
            if preview:
                draft, text_index, in_message = "", None, False
                preview.clear()
            if not retries:
                raise ProviderError("provider_error", "O Claude Code informou uma nova tentativa de transporte.")
            last_text = last_model = None
            reply.execution["reported_model"] = None
            attempt, attempts = event.get("attempt"), event.get("max_retries")
            if type(attempt) is int and type(attempts) is int and 0 < attempt <= attempts < 100:
                motion.reconnecting("Claude Code", attempt, attempts)
        elif kind == "user" and event.get("isSynthetic") is True:
            raise ProviderError("incomplete_response", _TOO_LONG)  # the client asks the model to go on after its longest answer
        elif kind != "system":
            raise ProviderError("invalid_response", "Evento fora da revisão textual do Claude Code.")
    if not completed:
        raise _Unfinished("incomplete_response", "O Claude Code encerrou sem um resultado final.")


class _Unfinished(ProviderError):
    """The events ended without a result. The exit code and what the client wrote for the terminal can say why."""


def _read_or_ask_why(stream, requested, reply, retries, preview=None):
    try:
        _read_events(stream, requested, reply, retries=retries, preview=preview)
    except _Unfinished as error:
        return error


def _version(stream):
    raw = stream.read(257)
    match = re.fullmatch(rb"(\d+)\.(\d+)\.(\d+)(?: \(Claude Code\))?\s*", raw) if len(raw) <= 256 else None
    if not match or tuple(map(int, match.groups())) < MIN_VERSION:
        raise ProviderError("unsupported_protocol", "Use o Claude Code nativo 2.1.285 ou posterior.")
    return ".".join(part.decode("ascii") for part in match.groups())


_AUTH_METHODS = {"none", "claude.ai", "oauth_token", "api_key", "api_key_helper", "third_party"}
_ROUTE_NAMES = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_3P_AUTH"}


def auth_preference():
    value = os.environ.get("ANACONDA_CLAUDE_AUTH_MODE", "subscription")
    if value not in {"subscription", "client"}:
        raise ValueError("Use subscription ou client em ANACONDA_CLAUDE_AUTH_MODE.")
    return value


def _isolated_env() -> dict[str, str]:
    return {**os.environ, **_ISOLATION_ENV}


def _auth_metadata(stream):
    raw = stream.read(32769)
    if len(raw) > 32768:
        raise ProviderError("output_limit", "O diagnóstico de autenticação do Claude Code excedeu o limite.")
    if not raw.strip():
        return {"auth_method": "none"}
    try:
        value = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(value, dict) or value.get("authMethod") not in _AUTH_METHODS:
            raise ValueError
        if "loggedIn" in value and type(value["loggedIn"]) is not bool:
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        raise ProviderError("invalid_response", "Metadados de autenticação inválidos do Claude Code.") from None
    method = value["authMethod"] if value.get("loggedIn", True) else "none"
    result = {"auth_method": method}
    if "loggedIn" in value:
        result["logged_in"] = value["loggedIn"]
    route = value.get("apiProvider")
    if route is not None:
        result["auth_provider"] = route if route in ("firstParty", "bedrock", "vertex", "foundry") else "unknown"
    plan = value.get("subscriptionType")
    if isinstance(plan, str) and plan.casefold() in {"free", "pro", "max", "ultra", "team", "enterprise"}:
        result["observed_plan"] = plan.casefold()
    return result


def _status_error(code):
    if code == 1:
        return ProviderError("authentication_rejected", "O Claude Code está sem login. Rode claude auth login em um terminal e tente de novo.")
    return ProviderError("provider_error", "O cliente não conseguiu consultar a autenticação local.")


def _check_auth(argv, cwd, deadline, execution, *, enforce=True):
    preference = auth_preference()
    execution["auth_preference"] = preference
    execution.update(_capture([*argv, "auth", "status"], cwd, b"", _auth_metadata,
                              min(deadline, time.monotonic() + 10), exit_error=_status_error, env=_isolated_env()))
    if execution["auth_method"] == "none" and enforce:
        raise _status_error(1)
    incompatible = preference == "subscription" and (
            execution.get("logged_in") is not True or execution["auth_method"] != "claude.ai"
            or execution.get("auth_provider") != "firstParty"
            or execution.get("observed_plan") not in {"pro", "max", "ultra"}
            or any(name.upper() in _ROUTE_NAMES for name in os.environ))
    execution["auth_route_compatible"] = not incompatible and execution["auth_method"] != "none"
    if incompatible and enforce:
        raise ProviderError("access_rejected", _incompatible(execution))


def _incompatible(execution) -> str:
    """What stops the personal subscription. Only the name of a variable is shown."""
    if route := next((name for name in os.environ if name.upper() in _ROUTE_NAMES), ""):
        removal = f"Remove-Item Env:{route}" if os.name == "nt" else f"unset {route}"
        return (f"A variável {route} deste terminal desvia o Claude Code da sua assinatura pessoal. Nada foi enviado. Feche o ANACONDA, rode {removal} e abra de novo. "
                "Se você quer usar uma chave ou conta comercial, defina ANACONDA_CLAUDE_AUTH_MODE=client.")
    if execution.get("logged_in") is not True or execution["auth_method"] != "claude.ai" or execution.get("auth_provider") != "firstParty":
        return "O Claude Code não está usando o login da sua assinatura pessoal. Nada foi enviado. Rode claude auth login em um terminal e tente de novo."
    if plan := execution.get("observed_plan"):
        return f"O Claude Code informou o plano {plan}, e o ANACONDA espera uma assinatura pessoal Pro, Max ou Ultra. Nada foi enviado. Para usar uma conta comercial, defina ANACONDA_CLAUDE_AUTH_MODE=client."
    return "O Claude Code não informou o plano da sua assinatura pessoal. Nada foi enviado. Confira com claude auth status em um terminal."


def authentication_status():
    """Read only whitelisted native CLI metadata. This operation sends no prompt."""
    argv, binary_digest = verified_binary()
    result = {"binary_sha256": binary_digest}
    deadline = time.monotonic() + 10
    with temporary_workdir(prefix="anaconda-status-") as cwd:
        result["cli_version"] = _capture([*argv, "--version"], cwd, b"", _version, deadline, env=_isolated_env())
        _check_auth(argv, cwd, deadline, result, enforce=False)
    return result


def _exit_error(code: int, output: str) -> ProviderError:
    """The error for a client that ended before any answer, from what it wrote for the terminal. The text is not kept."""
    if re.search(r"(?i)unknown option|unknown command|invalid value", output):
        return ProviderError("client_outdated", f"Esta versão do Claude Code não aceita uma opção que o ANACONDA usa. Rode {install_command('Claude Code')} em um terminal e tente de novo.")
    return crashed("Claude Code", code) or ProviderError("provider_error", f"Claude Code terminou com código {code} ou com entrada interrompida.")


def complete(prompt: str, model: str, *, authorized: bool = False, retries: int = 0,
             deadline: float | None = None) -> Reply:
    if authorized is not True:
        raise ValueError("Autorize explicitamente o envio ao Claude Code.")
    validate_settings("claude-code", model, False, None)
    started = time.monotonic()
    deadline, timeout = request_limits(started, TIMEOUT_SECONDS, deadline)
    data = input_bytes(prompt)
    settings = _settings(retries)
    reply = Reply(execution=begin("claude-code-cli", model, {"protocol": "claude-print-text-v1", "model": model,
                                 "settings": json.loads(settings), "auth_preference": auth_preference(), "observe_hook_events": True, "tools": [], "max_turns": 1, "timeout": timeout}))
    reply.execution["prompt_sha256"] = hashlib.sha256(data).hexdigest()
    reply.execution["isolation_env"] = sorted(_ISOLATION_ENV)
    reply.execution["provider_calls"] = 0
    try:
        if time.monotonic() >= deadline:
            raise ProviderError("timeout", "Claude Code excedeu o limite de execução.")
        argv, digest = verified_binary()
        reply.execution["binary_sha256"] = digest
        with temporary_workdir(prefix="anaconda-claude-") as cwd:
            if any((parent / ".git").exists() for parent in Path(cwd).resolve().parents):
                raise ProviderError("unsafe_workspace", "Selecione um diretório temporário fora de um checkout Git.")
            reply.execution["cli_version"] = _capture([*argv, "--version"], cwd, b"", _version, deadline, env=_isolated_env())
            _check_auth(argv, cwd, deadline, reply.execution)
            args = [*argv, "-p", "--input-format", "text", "--output-format", "stream-json", "--verbose", "--include-hook-events",
                    "--no-session-persistence", "--disable-slash-commands", "--tools", "", "--disallowedTools", "*",
                    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--permission-prompts", "none", "--max-turns", "1",
                    "--settings", settings, "--model", model]
            from .live_code import current
            preview = current()
            if preview:
                args.append("--include-partial-messages")
            if time.monotonic() >= deadline:
                raise ProviderError("timeout", "Claude Code excedeu o limite de execução.")
            with _BREAKER.call():
                reply.execution["provider_calls"] = 1
                unfinished = _capture(args, cwd, data,
                                      lambda stream: _read_or_ask_why(stream, model, reply, retries, preview),
                                      deadline, env=_isolated_env(), diagnose=_exit_error)
                if unfinished is not None:
                    raise unfinished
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


def review(files: dict[str, str], model: str, *, skill: str | None = None, case_focus: dict | None = None, authorized: bool = False) -> Reply:
    prompt = submission_prompt(files, skill=skill, case_focus=case_focus, render=audit_prompt)
    return complete(_CheckedPrompt(prompt), model, authorized=authorized)
