"""Submit one text-only review to the Anthropic Messages API."""
from __future__ import annotations

from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path

from .review import MAX_REPLY_BYTES, SCHEMA, TIMEOUT_SECONDS, ProviderError, submission_prompt


def prompt_fields(messages: list[dict], system: str | None) -> dict:
    fields = {"messages": messages}
    if system is not None:
        fields["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    return fields


def complete(messages: list[dict], model: str, *, system: str | None = None,
             schema: Path | None = None) -> tuple[str, dict | None]:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("Configure ANTHROPIC_API_KEY para usar a API do Claude.")
    payload = {
        "model": model,
        "max_tokens": 8192,
        "cache_control": {"type": "ephemeral"},
        **prompt_fields(messages, system),
    }
    if schema is not None:
        payload["output_config"] = {"format": {"type": "json_schema", "schema": json.loads(schema.read_bytes())}}
    headers = {"Content-Type": "application/json", "anthropic-version": "2023-06-01", "x-api-key": key}
    try:
        with closing(HTTPSConnection("api.anthropic.com", timeout=TIMEOUT_SECONDS)) as connection:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            connection.request("POST", "/v1/messages", body, headers)
            with connection.getresponse() as response:
                if response.status != 200:
                    hint = {
                        400: "Confira o modelo e o suporte à saída estruturada.",
                        401: "Confira ANTHROPIC_API_KEY.",
                        403: "Confira as permissões da conta e do modelo.",
                        404: "Confira o identificador e a disponibilidade do modelo.",
                        429: "O limite de uso foi atingido. Tente mais tarde.",
                    }.get(response.status, "Confira a disponibilidade da API.")
                    message = f"A API do Claude retornou HTTP {response.status}. {hint}"
                    if response.status in (401, 403):
                        kind = "authentication_rejected" if response.status == 401 else "access_rejected"
                        raise ProviderError(kind, message)
                    raise ValueError(message)
                raw = response.read(MAX_REPLY_BYTES + 1)
    except (HTTPException, OSError) as exc:
        raise ValueError("A comunicação com api.anthropic.com falhou.") from exc
    if len(raw) > MAX_REPLY_BYTES:
        raise ValueError("Resposta do Claude grande demais.")
    message = json.loads(raw)
    if (isinstance(message, dict) and message.get("type") == "message"
            and message.get("role") == "assistant" and message.get("stop_reason") == "refusal"):
        raise ProviderError("provider_refusal", "O Claude recusou esta revisão.")
    if (not isinstance(message, dict) or message.get("type") != "message"
            or message.get("role") != "assistant" or message.get("stop_reason") != "end_turn"):
        raise ValueError("O Claude não concluiu a revisão textual.")
    content = message.get("content")
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or content[0].get("type") != "text" or not isinstance(content[0].get("text"), str)):
        raise ValueError("A resposta do Claude deve conter somente texto.")
    counters = message.get("usage")
    usage = {}
    if isinstance(counters, dict):
        for source, target in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                               ("cache_read_input_tokens", "cached_input_tokens"),
                               ("cache_creation_input_tokens", "cache_creation_input_tokens")):
            if type(counters.get(source)) is int and counters[source] >= 0:
                usage[target] = counters[source]
    return content[0]["text"], usage or None


def review(files: dict[str, str], model: str, *, skill: str | None = None) -> tuple[dict, dict | None]:
    messages = [{"role": "user", "content": submission_prompt(files, skill=skill)}]
    text, usage = complete(messages, model, schema=SCHEMA)
    return json.loads(text), usage
