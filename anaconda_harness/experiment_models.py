"""Catalog reconciliation and text-only OpenAI transports for the synthetic experiment."""

from __future__ import annotations

from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import subprocess

from . import codex
from .experiment_data import SCHEMA, digest
from .local_tools import MAX_BENCHMARK_BYTES, _read_json
from .review import MAX_REPLY_BYTES, TIMEOUT_SECONDS, ProviderError, validate_settings


def codex_version():
    try:
        run = subprocess.run(
            [*codex.executable(), "--version"],
            capture_output=True,
            check=True,
            timeout=10,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return run.stdout.strip()[:120]


def _api(method, path, payload=None):
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ProviderError("authentication_missing", "Configure OPENAI_API_KEY para usar a API da OpenAI.")
    try:
        with closing(HTTPSConnection("api.openai.com", timeout=TIMEOUT_SECONDS)) as connection:
            body = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
            connection.request(
                method, path, body, {"Content-Type": "application/json", "Authorization": "Bearer " + key}
            )
            with connection.getresponse() as response:
                if response.status != 200:
                    kind = {
                        401: "authentication_rejected",
                        403: "access_rejected",
                        404: "unavailable_or_unauthorized",
                        429: "rate_limited",
                    }.get(response.status, "provider_error")
                    if response.status == 400:
                        try:
                            error = json.loads(response.read(4096)).get("error", {})
                            code = error.get("code") if isinstance(error, dict) else None
                        except (ValueError, AttributeError):
                            code = None
                        if code in ("unsupported_model", "unsupported_parameter", "unsupported_value"):
                            kind = "unsupported_protocol"
                        elif code in ("model_not_found", "permission_denied"):
                            kind = "unavailable_or_unauthorized"
                    raise ProviderError(kind, f"OpenAI HTTP {response.status}.")
                limit = MAX_BENCHMARK_BYTES if method == "GET" else MAX_REPLY_BYTES
                raw = response.read(limit + 1)
    except (HTTPException, OSError):
        raise ProviderError("transport_error", "A conexão com api.openai.com falhou.") from None
    if len(raw) > limit:
        raise ProviderError("provider_error", "Resposta da API acima do limite.")
    return json.loads(raw)


def api_inventory():
    return _api("GET", "/v1/models")


def _api_kind(name):
    name = name.casefold()
    if "daybreak" in name or name.endswith("-cyber") or name.startswith(("ft:", "codex-auto-review")):
        return "reserved_or_custom"
    if name.startswith("gpt-oss-"):
        return "open_weight_separate_runtime"
    if any(
        term in name
        for term in (
            "embedding",
            "moderation",
            "whisper",
            "transcri",
            "audio",
            "realtime",
            "tts",
            "dall-e",
            "image",
            "sora",
            "video",
            "gpt-live-",
            "computer-use",
            "deep-research",
            "search-preview",
            "search-api",
        )
    ):
        return "different_task_or_modality"
    if re.match(r"^(gpt-\d|o\d|chatgpt-|chat-latest$|codex-)", name):
        return "eligible"  # Compatibility with structured Responses still requires a completed call.
    return "capability_unverified"


def catalog(codex_path=None, api_path=None):
    if codex_path:
        native = _read_json(codex_path)
        origin = "imported"
    else:
        try:
            proc = subprocess.run(
                [*codex.executable(), "debug", "models", "--bundled"],
                capture_output=True,
                check=True,
                timeout=15,
                stdin=subprocess.DEVNULL,
            )
            native = json.loads(proc.stdout)
            origin = "cli_bundled"
        except (ValueError, OSError, subprocess.SubprocessError):
            native, origin = {"models": []}, "unavailable"
    if not isinstance(native, dict) or not isinstance(native.get("models"), list):
        raise ValueError("Catálogo Codex inválido.")
    rows = {}
    for item in native["models"]:
        if not isinstance(item, dict):
            raise ValueError("Entrada inválida no catálogo Codex.")
        name = item.get("slug")
        validate_settings("codex", name, False, None)
        if name in rows:
            raise ValueError("Modelo duplicado no catálogo Codex.")
        rows[name] = {
            "model": name,
            "transport": "codex",
            "catalogs": ["codex"],
            "status": "eligible"
            if item.get("visibility") == "list" and _api_kind(name) != "reserved_or_custom"
            else "reserved",
        }
    if api_path:
        api = _read_json(api_path)
        if not isinstance(api, dict) or api.get("object") != "list" or not isinstance(api.get("data"), list):
            raise ValueError("Use a lista retornada por GET /v1/models.")
        seen = set()
        for item in api["data"]:
            name = item.get("id") if isinstance(item, dict) else None
            validate_settings("codex", name, False, None)
            if name in seen:
                raise ValueError("Modelo duplicado no catálogo da API.")
            seen.add(name)
            if name in rows:
                rows[name]["catalogs"].append("openai_api")
            else:
                rows[name] = {
                    "model": name,
                    "transport": "openai_responses",
                    "catalogs": ["openai_api"],
                    "status": _api_kind(name),
                }
    public = _read_json(Path(__file__).with_name("experiment-public-models.json"))
    for name, lifecycle in public["models"].items():
        if name not in rows:
            status = _api_kind(name)
            rows[name] = {
                "model": name,
                "transport": "openai_responses",
                "catalogs": [],
                "status": "account_unverified" if status == "eligible" else status,
            }
        rows[name]["catalogs"].append("openai_docs")
        rows[name]["documented_status"] = lifecycle
        if lifecycle == "shut_down":
            rows[name]["status"] = "shut_down"
    entries = sorted(rows.values(), key=lambda v: v["model"])
    return {
        "codex_source": origin,
        "api_source": "imported" if api_path else "not_supplied",
        "documentation": {k: public[k] for k in ("source", "retrieved_on", "source_sha256")},
        "entries": entries,
        "sha256": digest(entries),
    }


def _counters(usage):
    counters = {}
    if isinstance(usage, dict):
        details = usage.get("input_tokens_details")
        for key, value in (
            ("input_tokens", usage.get("input_tokens")),
            ("output_tokens", usage.get("output_tokens")),
            ("cached_input_tokens", details.get("cached_tokens") if isinstance(details, dict) else None),
        ):
            if type(value) is int and value >= 0:
                counters[key] = value
    return counters or None


def submit(model, transport, prompt):
    if transport == "codex":
        text, usage = codex.complete(prompt, model, False, schema=SCHEMA)
        return text, usage, None
    if transport != "openai_responses":
        raise ValueError("Transporte desconhecido.")
    response = _api(
        "POST",
        "/v1/responses",
        {
            "model": model,
            "input": prompt,
            "store": False,
            "tools": [],
            "max_output_tokens": 4096,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "contract_review",
                    "strict": True,
                    "schema": _read_json(SCHEMA),
                }
            },
        },
    )
    if not isinstance(response, dict):
        raise ProviderError("provider_error", "Resposta da API fora do protocolo.")
    counters = _counters(response.get("usage"))
    reported_model = response.get("model") if isinstance(response.get("model"), str) else None

    def failure(kind, message):
        return ProviderError(kind, message, usage=counters, reported_model=reported_model)

    if response.get("status") == "failed":
        error = response.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        kind = (
            {
                "invalid_api_key": "authentication_rejected",
                "authentication_error": "authentication_rejected",
                "permission_denied": "access_rejected",
                "model_not_found": "unavailable_or_unauthorized",
                "rate_limit_exceeded": "rate_limited",
            }.get(code, "provider_error")
            if isinstance(code, str)
            else "provider_error"
        )
        raise failure(kind, "A API registrou uma falha na resposta.")
    if response.get("status") != "completed" or not isinstance(response.get("output"), list):
        kind = "incomplete_response" if response.get("status") == "incomplete" else "provider_error"
        raise failure(kind, "A API não concluiu a resposta.")
    texts = []
    for item in response["output"]:
        if isinstance(item, dict) and item.get("type") == "reasoning":
            continue
        if (
            not isinstance(item, dict)
            or item.get("type") != "message"
            or item.get("role") != "assistant"
            or not isinstance(item.get("content"), list)
        ):
            raise failure("unexpected_output", "A API devolveu uma ação fora da revisão textual.")
        for part in item["content"]:
            if (
                not isinstance(part, dict)
                or part.get("type") != "output_text"
                or not isinstance(part.get("text"), str)
            ):
                raise failure("incomplete_response", "A revisão não retornou texto.")
            texts.append(part["text"])
    if not texts:
        raise failure("incomplete_response", "Resposta textual ausente.")
    return "".join(texts), counters, reported_model
