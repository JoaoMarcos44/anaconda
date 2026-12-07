"""Submit a bounded static-review prompt to the official Codex CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile

from .executables import select as select_executable
from .review import MAX_REPLY_BYTES, SCHEMA, TIMEOUT_SECONDS, ProviderError, render_prompt
from .review import INSTRUCTIONS as INSTRUCTIONS


MAX_EVENTS_BYTES = 8 * 1024 * 1024
_CHATGPT_CONFIG = ("-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"')


def _chatgpt_environment() -> dict[str, str]:
    overrides = {"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL",
                 "OPENAI_API_BASE", "CHATGPT_BASE_URL", "CODEX_CHATGPT_BASE_URL"}
    return {k: v for k, v in os.environ.items() if k.upper() not in overrides}


def executable() -> list[str]:
    # On Windows use the native executable; a batch shim would reintroduce cmd.exe.
    name = "codex.exe" if os.name == "nt" else "codex"
    if path := select_executable(name, native_windows=os.name == "nt"):
        return [path]
    raise ValueError(f"{name} ausente do PATH. Instale o Codex CLI oficial.")


def logged_in() -> bool:
    """Check the local ChatGPT login without exposing credential details."""
    try:
        result = subprocess.run([*executable(), *_CHATGPT_CONFIG, "login", "status"], stdin=subprocess.DEVNULL,
                                capture_output=True, env=_chatgpt_environment(), timeout=10, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError("O Codex CLI excedeu o tempo para consultar o login local.") from None
    return result.returncode == 0 and b"logged in using chatgpt" in (result.stdout + result.stderr).lower()


def _failure(prefix: str, details: str) -> ProviderError:
    """Classify provider errors without printing upstream bodies or credentials."""
    details = details.casefold()
    if any(s in details for s in ("401 unauthorized", "http 401", "status 401", "invalid_api_key", "token_expired", "token_invalidated")):
        return ProviderError("authentication_rejected", prefix + " O provedor recusou a autenticação. Confira a conta em codex login status e renove o login se necessário.")
    if any(s in details for s in ("403 forbidden", "http 403", "status 403", "model_not_found", "permission_denied")):
        return ProviderError("access_rejected", prefix + " Confira se a conta tem acesso ao modelo e ao programa solicitados.")
    if any(s in details for s in ("429 too many requests", "http 429", "status 429", "rate_limit_exceeded")):
        return ProviderError("rate_limited", prefix + " O provedor informou um limite de uso. Confira a cota antes de repetir a auditoria.")
    return ProviderError("provider_error", prefix + " Confira codex --version, codex login status e o acesso ao modelo solicitado.")


def check_events(events, *, returncode: int = 0, diagnostics: str = "") -> dict | None:
    if events.tell() > MAX_EVENTS_BYTES:
        raise ValueError("Fluxo JSONL do Codex excedeu o limite.")
    events.seek(0)
    completed = False
    usage = None
    for line in events:
        try:
            event = json.loads(line)
        except ValueError:
            if returncode:
                raise _failure(f"Codex terminou com código {returncode}.", diagnostics) from None
            raise ValueError("Evento JSONL inválido.") from None
        if not isinstance(event, dict):
            raise ValueError("Evento JSONL inválido.")
        kind = event.get("type")
        if kind in {"turn.failed", "error"}:
            failure = event.get("error", event)
            message = failure.get("message", "") if isinstance(failure, dict) else failure
            raise _failure("O Codex registrou uma falha durante a revisão.", f"{message} {diagnostics}")
        if kind in {"item.started", "item.updated", "item.completed"}:
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in {"agent_message", "reasoning"}:
                raise ValueError("O Codex registrou uma ação fora da revisão textual.")
        if kind == "turn.completed":
            completed = True
            counters = event.get("usage")
            if isinstance(counters, dict):
                usage = {key: counters[key] for key in ("input_tokens", "cached_input_tokens", "output_tokens")
                         if type(counters.get(key)) is int and counters[key] >= 0} or None
    if returncode:
        raise _failure(f"Codex terminou com código {returncode}.", diagnostics)
    if not completed:
        raise ValueError("O Codex não confirmou o fim da revisão no fluxo JSONL.")
    return usage


def _stop(process):
    if process.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process.poll() is None:
            process.kill()
    process.wait()


def complete(prompt: str, model: str, blue: bool, *, schema: Path | None = None) -> tuple[str, dict | None]:
    with tempfile.TemporaryDirectory(prefix="anaconda-codex-") as temp:
        scratch = Path(temp)
        workspace = scratch / "empty"
        workspace.mkdir()
        result = scratch / "response.txt"
        args = [*executable(), "--ask-for-approval", "never", "exec", "--ignore-user-config", *_CHATGPT_CONFIG,
                "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
                "--disable", "shell_tool", "--disable", "apps", "--disable", "plugins",
                "--disable", "multi_agent_v2", "-c", "agents.enabled=false",
                "-c", 'web_search="disabled"', "-c", "include_environment_context=false",
                "--json", "--model", model, "-o", str(result)]
        if schema is not None:
            args.extend(["--output-schema", str(schema)])
        if blue:
            args.extend(["--cyber-access-program", "daybreak_blue"])
        with (
            tempfile.TemporaryFile(dir=scratch) as events,
            tempfile.TemporaryFile(dir=scratch) as errors,
            subprocess.Popen([*args, "-"], cwd=workspace, stdin=subprocess.PIPE, stdout=events,
                             stderr=errors, env=_chatgpt_environment(), start_new_session=os.name != "nt") as process,
        ):
            try:
                process.communicate(input=prompt.encode("utf-8"), timeout=TIMEOUT_SECONDS)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                _stop(process)
                if isinstance(exc, KeyboardInterrupt):
                    raise
                raise ValueError(f"O Codex excedeu {TIMEOUT_SECONDS} segundos.") from exc
            diagnostics = ""
            if process.returncode:
                errors.seek(max(0, errors.tell() - 8192))
                diagnostics = errors.read(8192).decode("utf-8", errors="replace")
            usage = check_events(events, returncode=process.returncode, diagnostics=diagnostics)
        if not result.is_file() or result.stat().st_size > MAX_REPLY_BYTES:
            raise ValueError("Resposta final do Codex ausente ou grande demais.")
        return result.read_bytes().decode("utf-8"), usage


def review(files: dict[str, str], model: str, blue: bool, *, skill: str | None = None) -> tuple[dict, dict | None]:
    text, usage = complete(render_prompt(files, skill=skill), model, blue, schema=SCHEMA)
    return json.loads(text), usage
