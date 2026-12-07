"""Submit a bounded static-review prompt to the official Codex CLI."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from .bounded_io import read_limited
from .circuit_breaker import CircuitBreaker
from .executables import select as select_executable, verified
from .processes import capture
from .provenance import Reply, begin, finish, session
from .review import MAX_REPLY_BYTES, SCHEMA, TIMEOUT_SECONDS, ProviderError, input_bytes, submission_prompt, unique_object, validate_settings
from .review import INSTRUCTIONS as INSTRUCTIONS


MAX_EVENTS_BYTES = 8 * 1024 * 1024
_CHATGPT_CONFIG = ("-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"')
_BREAKER = CircuitBreaker()


def _check_route():
    # Inspect names only. The OS passes the environment directly to the official CLI.
    reserved = {"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL",
                "OPENAI_API_BASE", "CHATGPT_BASE_URL", "CODEX_CHATGPT_BASE_URL"}
    if any(name.upper() in reserved for name in os.environ):
        raise ProviderError("access_rejected", "O modo Codex pessoal exige um ambiente sem substituições de chave ou endpoint.")


def installed_path():
    name = "codex.exe" if os.name == "nt" else "codex"
    return select_executable(name, native_windows=os.name == "nt")


def verified_binary():
    return verified(installed_path(), "ANACONDA_CODEX_SHA256", "codex")


def executable() -> list[str]:
    return verified_binary()[0]


def _login_status(argv, timeout=10):
    def status(stream):
        raw = stream.read(4097)
        if len(raw) > 4096:
            raise ProviderError("output_limit", "O diagnóstico de login do Codex excedeu o limite.")
        return any(line.strip().lower() == b"logged in using chatgpt" for line in raw.splitlines())

    def exit_error(code):
        kind = "authentication_rejected" if code == 1 else "provider_error"
        return ProviderError(kind, "O cliente Codex não confirmou o login pessoal.")

    with tempfile.TemporaryDirectory(prefix="anaconda-status-") as cwd:
        try:
            return capture([*argv, *_CHATGPT_CONFIG, "login", "status"], cwd, b"", status,
                           time.monotonic() + timeout, label="Codex", include_stderr=True, exit_error=exit_error)
        except ProviderError as exc:
            if exc.kind == "authentication_rejected":
                return False
            raise


def logged_in() -> bool:
    _check_route()
    return _login_status(executable())


def _failure(prefix: str, details: str) -> ProviderError:
    """Classify provider errors without printing upstream bodies or credentials."""
    details = details.casefold()
    if any(s in details for s in ("401 unauthorized", "http 401", "status 401", "invalid_api_key", "token_expired", "token_invalidated")):
        return ProviderError("authentication_rejected", prefix + " O provedor recusou a autenticação. Confira a conta em codex login status e renove o login se necessário.")
    if any(s in details for s in ("403 forbidden", "http 403", "status 403", "model_not_found", "permission_denied")):
        return ProviderError("access_rejected", prefix + " Confira se a conta tem acesso ao modelo e ao programa solicitados.")
    if any(s in details for s in ("429 too many requests", "http 429", "status 429", "rate_limit_exceeded")):
        return ProviderError("rate_limited", prefix + " O provedor informou um limite de uso. Confira a cota antes de repetir a auditoria.")
    if any(s in details for s in ("safety refusal", "safety_refusal", "content_policy_violation", "safety_violation", "request refused")):
        return ProviderError("provider_refusal", prefix + " O provedor recusou a solicitação.")
    if re.search(r"\b(?:http|status)\s*[:=]?\s*5\d\d\b|\b5\d\d\s+(?:internal server error|bad gateway|service unavailable|gateway timeout)\b", details):
        return ProviderError("service_unavailable", prefix + " O serviço do provedor está temporariamente indisponível.")
    if any(s in details for s in ("connection timed out", "connection reset", "connection refused", "network is unreachable", "temporary failure in name resolution")):
        return ProviderError("network_error", prefix + " Ocorreu uma falha temporária de rede.")
    return ProviderError("provider_error", prefix + " Confira codex --version, codex login status e o acesso ao modelo solicitado.")


def _read_events(stream, reply):
    completed = False
    total = 0
    while line := stream.readline(MAX_EVENTS_BYTES - total + 1):
        total += len(line)
        if total > MAX_EVENTS_BYTES:
            raise ProviderError("output_limit", "Fluxo JSONL do Codex excedeu o limite.")
        try:
            event = json.loads(line, object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            raise ProviderError("invalid_response", "Evento JSONL inválido do Codex.") from None
        if not isinstance(event, dict) or completed:
            raise ProviderError("invalid_response", "Sequência de eventos inválida do Codex.")
        kind = event.get("type")
        if kind == "thread.started":
            session(reply.execution, event.get("thread_id"))
        elif kind in {"turn.failed", "error"}:
            failure = event.get("error", event)
            message = failure.get("message", "") if isinstance(failure, dict) else ""
            raise _failure("O Codex registrou uma falha durante a revisão.", str(message))
        elif kind in {"item.started", "item.updated", "item.completed"}:
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in {"agent_message", "reasoning"}:
                raise ProviderError("unexpected_output", "O Codex registrou uma ação fora da revisão textual.")
        elif kind == "turn.completed":
            completed = True
            counters = event.get("usage")
            if isinstance(counters, dict):
                reply.usage = {key: counters[key] for key in ("input_tokens", "cached_input_tokens", "output_tokens",
                                                              "cache_write_input_tokens", "reasoning_output_tokens")
                               if type(counters.get(key)) is int and counters[key] >= 0} or None
        elif kind != "turn.started":
            raise ProviderError("invalid_response", "Evento fora do protocolo documentado de codex exec.")
    return completed


def check_events(events, *, returncode: int = 0, diagnostics: str = "") -> dict | None:
    """Validate stored synthetic/legacy JSONL without starting a client."""
    events.seek(0)
    reply = Reply()
    if not _read_events(events, reply) and not returncode:
        raise ProviderError("incomplete_response", "O Codex não confirmou o fim da revisão no fluxo JSONL.")
    if returncode:
        raise _failure(f"Codex terminou com código {returncode}.", diagnostics)
    return reply.usage


def native(prompt: str, model: str, blue: bool, *, schema: Path | None = None) -> Reply:
    validate_settings("codex", model, blue, None)
    data = input_bytes(prompt)
    settings = {"protocol": "codex-exec-json-v1", "model": model, "access_program_requested": "daybreak_blue" if blue else "default",
                "sandbox": "read-only", "approval": "never", "tools": [], "timeout": TIMEOUT_SECONDS}
    if schema is not None:
        settings["schema_sha256"] = hashlib.sha256(schema.read_bytes()).hexdigest()
    reply = Reply(execution=begin("codex-exec", model, settings))
    reply.execution["prompt_sha256"] = hashlib.sha256(data).hexdigest()
    reply.execution["provider_calls"] = 0
    started = time.monotonic()
    deadline = started + TIMEOUT_SECONDS
    try:
        _check_route()
        argv, reply.execution["binary_sha256"] = verified_binary()
        if not _login_status(argv, min(10, TIMEOUT_SECONDS)):
            raise ProviderError("authentication_rejected", "O Codex não confirmou o login pessoal. Consulte codex login status.")
        with tempfile.TemporaryDirectory(prefix="anaconda-codex-") as temp:
            scratch = Path(temp)
            if any((parent / ".git").exists() for parent in scratch.resolve().parents):
                raise ProviderError("unsafe_workspace", "Selecione um diretório temporário fora de um checkout Git.")
            workspace = scratch / "empty"
            workspace.mkdir()
            result = scratch / "response.txt"
            args = [*argv, "--ask-for-approval", "never", "exec", *_CHATGPT_CONFIG,
                    "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
                    "--disable", "shell_tool", "--disable", "apps", "--disable", "plugins", "--disable", "multi_agent_v2",
                    "-c", "agents.enabled=false", "-c", 'web_search="disabled"', "-c", "include_environment_context=false",
                    "--json", "--model", model, "-o", str(result)]
            if schema is not None:
                args.extend(["--output-schema", str(schema)])
            if blue:
                args.extend(["--cyber-access-program", "daybreak_blue"])
            if time.monotonic() >= deadline:
                raise ProviderError("timeout", "Codex excedeu o limite de execução.")
            with _BREAKER.call():
                reply.execution["provider_calls"] = 1
                done = capture([*args, "-"], workspace, data, lambda stream: _read_events(stream, reply),
                               deadline, label="Codex")
                if not done:
                    raise ProviderError("incomplete_response", "O Codex não confirmou o fim da revisão no fluxo JSONL.")
                try:
                    raw = read_limited(result, MAX_REPLY_BYTES, follow_symlinks=False)
                except (FileNotFoundError, ValueError):
                    raise ProviderError("incomplete_response", "Resposta final do Codex ausente, inválida ou grande demais.") from None
                try:
                    reply.text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    raise ProviderError("invalid_response", "A resposta final do Codex contém UTF-8 inválido.") from None
                if not reply.text.strip():
                    raise ProviderError("incomplete_response", "Resposta final do Codex vazia.")
                # The documented exec stream has no serving model ID.
                return finish(reply, model)
    except OSError:
        error = ProviderError("transport_error", "Falha local ao acessar o cliente Codex ou a sua saída.")
        error.execution, error.usage = reply.execution, reply.usage
        raise error from None
    except (ProviderError, KeyboardInterrupt) as exc:
        exc.execution, exc.usage, exc.reported_model = reply.execution, reply.usage, None
        raise
    finally:
        reply.execution["elapsed_ms"] = round((time.monotonic() - started) * 1000)


def complete(prompt: str, model: str, blue: bool, *, schema: Path | None = None, execution=None) -> tuple[str, dict | None]:
    reply = native(prompt, model, blue, schema=schema)
    if execution is not None:
        execution.update(reply.execution)
    return reply.text, reply.usage


def require_identity_transport():
    """The documented exec JSONL stream has no serving-model field."""
    error = ProviderError("model_unverified", "Auditoria Codex inconclusiva antes do envio: codex exec --json "
                          "não informa o modelo efetivo. Use /analisar para análise local ou /perguntar para conversa.")
    error.execution = {"client": "codex-exec", "phase": "preflight", "provider_calls": 0}
    raise error


def review(files: dict[str, str], model: str, blue: bool, *, skill: str | None = None, case_focus: dict | None = None) -> Reply:
    submission_prompt(files, skill=skill, case_focus=case_focus)
    require_identity_transport()
