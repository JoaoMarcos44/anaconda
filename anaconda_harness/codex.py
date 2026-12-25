"""Submit a bounded static-review prompt to the official Codex CLI."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from .bounded_io import read_limited
from .circuit_breaker import CircuitBreaker
from .executables import select as select_executable, verified
from .processes import capture, interactive_process, temporary_workdir
from .provenance import Reply, begin, finish, session
from .review import MAX_REPLY_BYTES, TIMEOUT_SECONDS, ProviderError, input_bytes, submission_prompt, unique_object, validate_settings
from .review import INSTRUCTIONS as INSTRUCTIONS, SCHEMA as SCHEMA


MAX_EVENTS_BYTES = 8 * 1024 * 1024
LOGIN_REQUIRED = "Codex could not confirm the local ChatGPT login. Use /login sign-in or run anaconda codex login."
_CHATGPT_CONFIG = ("-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"',
                   "-c", 'openai_base_url=""', "-c", 'chatgpt_base_url="https://chatgpt.com/backend-api/"')
# SHA-256 of the native .exe assets (x86_64, aarch64) from openai/codex GitHub releases.
_WINDOWS_RELEASE_DIGESTS = (
    # rust-v0.174.0
    "943ad74573ce3d54e8d052600ce1a43e2aeeba8b9622743915ec4505c94409c4",
    "c04346a227c6331ce94f60bb1f446d689c985cc0d9e5da217015311df6529415",
    # rust-v0.177.4
    "a7e945068d6eee4c2f6ffbaf0e7532fb1f2fbee787f87c967c0303d81a19b03b",
    "c47721f18544b3b6c55f1a8da2ef9844ed5f7a47ca55882e4e8fb43818e46d43",
    # rust-v0.179.0
    "a6820f2e507da17ca63f7d27b0ab1dae8481895f99f8f3192924c6c0fddd2213",
    "324271badd93dfeec8e27adf65f393e9d8a9b8def4bc6ffacfae9635f81dc10c",
    # rust-v0.180.0
    "1ced3037c27ab68bd7e53e7ef5801293fea743ec7474b6318d2788c8d0bbf9a2",
    "f2e2da1d579b6e5793345761d3344b82fabd907974ce3bc8e5764f2c80ea6e8b",
)
_NEWEST_WINDOWS_RELEASE = "0.180.0"
_BREAKER = CircuitBreaker()


def _oauth_environment() -> dict[str, str]:
    # The native client owns the login store. Forward platform, desktop and network
    # settings by name so provider keys, token endpoints and other secrets stay out.
    names = ("PATH", "PATHEXT", "SystemRoot", "SystemDrive", "windir", "COMSPEC", "TEMP", "TMP", "TMPDIR",
             "HOME", "USER", "USERNAME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
             "ProgramData", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "CODEX_HOME",
             "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
             "XDG_CACHE_HOME", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS", "WSL_DISTRO_NAME", "WSL_INTEROP",
             "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
             "http_proxy", "https_proxy", "all_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")
    allowed = {name.upper() for name in names} if os.name == "nt" else set(names)
    return {name: os.environ[name] for name in os.environ if name in allowed}


def installed_path():
    name = "codex.exe" if os.name == "nt" else "codex"
    return select_executable(name, native_windows=os.name == "nt")


def verified_binary():
    return verified(installed_path(), "ANACONDA_CODEX_SHA256", "Codex", newest=_NEWEST_WINDOWS_RELEASE,
                    release_digests=_WINDOWS_RELEASE_DIGESTS if os.name == "nt" else ())


def executable() -> list[str]:
    return verified_binary()[0]


def _login_status(argv, env, timeout=10, deadline=None):
    confirmed = False

    def status(stream):
        nonlocal confirmed
        raw = stream.read(4097)
        if len(raw) > 4096:
            raise ProviderError("output_limit", "The Codex login status exceeded the output limit.")
        lines = [line.strip().lower() for line in raw.splitlines()]
        confirmed = b"logged in using chatgpt" in lines
        if confirmed or b"not logged in" in lines or any(
                line.startswith((b"api key configured", b"logged in using ")) for line in lines):
            return confirmed
        raise ProviderError("provider_error", "Could not read the Codex login status.")

    def exit_error(code):
        kind = "authentication_rejected" if code == 1 and not confirmed else "provider_error"
        return ProviderError(kind, "Codex could not confirm the local ChatGPT login.")

    with temporary_workdir(prefix="anaconda-status-") as cwd:
        try:
            login_deadline = time.monotonic() + timeout
            if deadline is not None:
                login_deadline = min(login_deadline, deadline)
            return capture([*argv, *_CHATGPT_CONFIG, "login", "status"], cwd, b"", status,
                           login_deadline, label="Codex", include_stderr=True, exit_error=exit_error, env=env)
        except ProviderError as exc:
            if exc.kind == "authentication_rejected":
                return False
            raise


def logged_in() -> bool:
    return _login_status(executable(), _oauth_environment())


def login_chatgpt(*, device: bool = False) -> None:
    """Delegate sign-in to the verified CLI and confirm the resulting ChatGPT session."""
    argv, env = executable(), _oauth_environment()
    if _login_status(argv, env):
        return
    stdout_tty, stderr_tty = sys.stdout.isatty(), sys.stderr.isatty()
    native_stdout = None if stdout_tty else subprocess.DEVNULL
    if device:
        if not (stdout_tty or stderr_tty):
            raise ProviderError("terminal_required", "Use a visible terminal to receive the Codex device code.")
        terminal = sys.stdout if stdout_tty else sys.stderr
        if not stdout_tty:
            native_stdout = terminal
        print("Open the address shown by Codex in your browser and enter the code. Press Ctrl+C to cancel.",
              file=terminal, flush=True)
    else:
        print("Finish signing in through the browser opened by Codex. Press Ctrl+C to cancel.", flush=True)
    args = [*argv, *_CHATGPT_CONFIG, "login"]
    if device:
        args.append("--device-auth")
    with temporary_workdir(prefix="anaconda-codex-login-") as cwd:
        try:
            # Let the CLI show its fallback link directly on a terminal. Keep OAuth
            # URLs out of redirected output, conversation history and the Ledger.
            with interactive_process(args, cwd=cwd, env=env,
                                     stdin=None if sys.stdin.isatty() else subprocess.DEVNULL,
                                     stdout=native_stdout,
                                     stderr=None if stderr_tty else subprocess.DEVNULL) as process:
                result = process.wait(timeout=300)
        except subprocess.TimeoutExpired:
            if device:
                raise ProviderError("timeout", "The device code expired. Use /login device to try again.") from None
            raise ProviderError("timeout", "Browser sign-in timed out. Use /login sign-in to try again.") from None
        except OSError:
            raise ProviderError("transport_error", "Could not start sign-in through the official Codex client.") from None
    if os.name != "nt" and result in (-2, 130):
        raise KeyboardInterrupt
    if result or not _login_status(argv, env):
        if device:
            raise ProviderError("authentication_rejected",
                                "Codex could not confirm device sign-in. Check whether your ChatGPT account "
                                "or workspace allows device codes.")
        raise ProviderError("authentication_rejected", LOGIN_REQUIRED)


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
        if not isinstance(kind, str):
            raise ProviderError("invalid_response", "Evento sem tipo textual do Codex.")
        if kind == "thread.started":
            session(reply.execution, event.get("thread_id"))
        elif kind in {"turn.failed", "error"}:
            failure = event.get("error", event)
            message = failure.get("message", "") if isinstance(failure, dict) else ""
            raise _failure("O Codex registrou uma falha durante a revisão.", str(message))
        elif kind in {"item.started", "item.updated", "item.completed"}:
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in ("agent_message", "reasoning"):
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


def native(prompt: str, model: str, blue: bool, *, schema: Path | None = None,
           effort: str | None = None, deadline: float | None = None) -> Reply:
    started = time.monotonic()
    validate_settings("codex", model, blue, None)
    if effort is not None:
        from .codex_models import _catalog, validate_effort
        validate_effort("codex", model, effort)
    if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                                 or not -float("inf") < deadline < float("inf")):
        raise ValueError("O prazo deve ser um instante monotônico finito.")
    data = input_bytes(prompt)
    timeout: float = 24 * 60 * 60 if effort == "persistent" else TIMEOUT_SECONDS
    if deadline is None or deadline >= started + timeout:
        deadline = started + timeout
    else:
        timeout = max(0, deadline - started)
    options = ["--ask-for-approval", "never", "exec", *_CHATGPT_CONFIG,
               "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
               "--disable", "shell_tool", "--disable", "apps", "--disable", "plugins", "--disable", "multi_agent_v2",
               "--disable", "hooks",
               "-c", "agents.enabled=false", "-c", 'web_search="disabled"', "-c", "include_environment_context=false",
               "-c", "skills.include_instructions=false", "-c", "project_doc_max_bytes=0",
               "-c", 'service_tier="default"',
               "--json", "--model", model]
    if effort is not None:
        options.extend(["-c", f'model_reasoning_effort="{effort}"'])
    if blue:
        options.extend(["--cyber-access-program", "daybreak_blue"])
    settings = {"protocol": "codex-exec-json-v1", "requested_options": options, "timeout": timeout}
    if schema is not None:
        settings["schema_sha256"] = hashlib.sha256(schema.read_bytes()).hexdigest()
    reply = Reply(execution=begin("codex-exec", model, settings))
    reply.execution["configuration_scope"] = "requested_cli_options"
    reply.execution["prompt_sha256"] = hashlib.sha256(data).hexdigest()
    reply.execution["provider_calls"] = 0
    if effort is not None:
        reply.execution["requested_reasoning_effort"] = effort
    try:
        if time.monotonic() >= deadline:
            raise ProviderError("timeout", "Codex excedeu o limite de execução.")
        env = _oauth_environment()
        argv, reply.execution["binary_sha256"] = verified_binary()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProviderError("timeout", "Codex excedeu o limite de execução.")
        if not _login_status(argv, env, min(10, remaining), deadline):
            raise ProviderError("authentication_rejected", LOGIN_REQUIRED)
        if time.monotonic() >= deadline:
            raise ProviderError("timeout", "Codex excedeu o limite de execução.")
        if effort is not None:
            available = _catalog(argv, env, deadline)["models"]
            if not any(row["id"] == model and effort in row["reasoning_efforts"] for row in available):
                raise ProviderError("unavailable_or_unauthorized",
                                    "The Codex catalog does not list this model and reasoning level together. "
                                    "Use /models to see the available choices.")
        with temporary_workdir(prefix="anaconda-codex-") as temp:
            scratch = Path(temp)
            if any((parent / ".git").exists() for parent in scratch.resolve().parents):
                raise ProviderError("unsafe_workspace", "Selecione um diretório temporário fora de um checkout Git.")
            workspace = scratch / "empty"
            workspace.mkdir()
            result = scratch / "response.txt"
            args = [*argv, *options, "-o", str(result)]
            if schema is not None:
                args.extend(["--output-schema", str(schema)])
            if time.monotonic() >= deadline:
                raise ProviderError("timeout", "Codex excedeu o limite de execução.")
            with _BREAKER.call():
                reply.execution["provider_calls"] = 1
                done = capture([*args, "-"], workspace, data, lambda stream: _read_events(stream, reply),
                               deadline, label="Codex", env=env)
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


def complete(prompt: str, model: str, blue: bool, *, schema: Path | None = None, execution=None,
             effort: str | None = None, deadline: float | None = None) -> tuple[str, dict | None]:
    reply = native(prompt, model, blue, schema=schema, effort=effort, deadline=deadline)
    if execution is not None:
        execution.update(reply.execution)
    return reply.text, reply.usage


def require_identity_transport():
    """The documented exec JSONL stream has no serving-model field."""
    error = ProviderError("model_unverified", "O Codex não informa qual modelo respondeu, e a revisão formal precisa conferir isso. Nada foi enviado. "
                          "Use /provedor claude-code para a revisão formal, /analisar para as regras locais ou pergunte: tem algum bug neste projeto?")
    error.execution = {"client": "codex-exec", "phase": "preflight", "provider_calls": 0}
    raise error


def review(files: dict[str, str], model: str, blue: bool, *, skill: str | None = None, case_focus: dict | None = None) -> Reply:
    submission_prompt(files, skill=skill, case_focus=case_focus)
    require_identity_transport()
