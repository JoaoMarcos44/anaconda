"""Catalog reconciliation and native client transports for the synthetic experiment."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import time

from . import codex, providers
from .experiment_data import SCHEMA, digest
from .local_tools import MAX_BENCHMARK_BYTES, _read_json
from .processes import capture
from .prompt_privacy import sensitive
from .review import ProviderError, unique_object, validate_settings


def _local_codex_metadata(args, limit, timeout):
    def read(stream):
        value = stream.read(limit + 1)
        if len(value) > limit:
            raise ProviderError("output_limit", "Os metadados do cliente excederam o limite.")
        return value
    with tempfile.TemporaryDirectory(prefix="anaconda-catalog-") as folder:
        return capture([*codex.executable(), *args], folder, b"", read, time.monotonic() + timeout, label="Codex")


def codex_version():
    try:
        version = _local_codex_metadata(["--version"], 256, 10).decode("utf-8").strip()
        return None if sensitive(version) else version[:120]
    except (OSError, ValueError):
        return None


def api_inventory():
    raise ProviderError("unsupported_protocol", "O inventário HTTP foi retirado. Importe um catálogo local ou use a CLI oficial.")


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


def catalog(codex_path=None, api_path=None, claude_models=()):
    if codex_path:
        native = _read_json(codex_path)
        origin = "imported"
    else:
        try:
            raw = _local_codex_metadata(["debug", "models", "--bundled"], MAX_BENCHMARK_BYTES, 15)
            native = json.loads(raw, object_pairs_hook=unique_object)
            origin = "cli_bundled"
        except (ValueError, OSError, RecursionError):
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
                    "status": "inventory_only" if _api_kind(name) == "eligible" else _api_kind(name),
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
    for name in claude_models:
        validate_settings("claude-code", name, False, None)
        if name in rows:
            raise ValueError("O identificador de modelo já aparece em outro catálogo. Separe os ensaios por provedor.")
        rows[name] = {"model": name, "transport": "claude-code", "catalogs": ["operator"], "status": "eligible"}
    entries = sorted(rows.values(), key=lambda v: v["model"])
    return {
        "codex_source": origin,
        "api_source": "imported" if api_path else "not_supplied",
        "documentation": {k: public[k] for k in ("source", "retrieved_on", "source_sha256")},
        "entries": entries,
        "sha256": digest(entries),
    }


def submit(model, transport, prompt):
    if transport not in providers.PROVIDERS:
        raise ProviderError("unsupported_protocol", "O ensaio exige um cliente nativo oficial explicitamente selecionado.")
    provider = providers.get(transport)
    provider.require_audit()
    contract = json.dumps(_read_json(SCHEMA), ensure_ascii=False, separators=(",", ":"))
    return provider.complete("Return only JSON matching this schema.\n" + contract + "\n" + prompt, model, authorized=True)
