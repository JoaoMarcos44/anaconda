"""Discover the Codex CLI's visible model metadata without submitting a prompt."""
from __future__ import annotations

import json
import time

from . import codex
from .experiment_models import _api_kind
from .processes import capture, temporary_workdir
from .review import ProviderError, unique_object, validate_settings


MAX_CATALOG_BYTES = 4 * 1024 * 1024
CATALOG_TIMEOUT_SECONDS = 15
ASTRA = "gpt-6.3-astra"
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
_EXCLUDED_KINDS = {"reserved_or_custom", "open_weight_separate_runtime", "different_task_or_modality"}


def selectable_efforts(model: str, advertised) -> tuple[str, ...]:
    """Keep the client's order and offer only options the adapter can actually submit."""
    return tuple(dict.fromkeys(
        level for level in advertised if isinstance(level, str) and level in EFFORTS
        and (level != "persistent" or model == ASTRA)
    ))


def validate_effort(provider: str, model: str, effort: str | None) -> None:
    """Validate an explicitly requested Codex effort before any client call."""
    if effort is None:
        return
    if provider != "codex" or not isinstance(effort, str) or effort not in EFFORTS:
        raise ValueError("This reasoning level is invalid or unsupported by the provider.")
    if effort == "persistent" and model != ASTRA:
        raise ValueError(f"The persistent reasoning level is only available for {ASTRA}.")


def _invalid_constant(_value):
    raise ValueError("Invalid JSON constant")


def _read_catalog(stream):
    raw = stream.read(MAX_CATALOG_BYTES + 1)
    if len(raw) > MAX_CATALOG_BYTES:
        raise ProviderError("output_limit", "The Codex model catalog exceeded the output limit.")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=_invalid_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ProviderError("invalid_response", "Codex returned an invalid model catalog.") from None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ProviderError("invalid_response", "Codex returned an invalid model catalog.")
    return data["models"]


def _models(entries):
    seen = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name, priority = entry.get("slug"), entry.get("priority")
        try:
            validate_settings("codex", name, False, None)
        except ValueError:
            continue
        if _api_kind(name) in _EXCLUDED_KINDS:
            continue
        row = None
        if entry.get("visibility") == "list" and type(priority) is int:
            levels = entry.get("supported_reasoning_levels")
            if not isinstance(levels, list):
                levels = []
            efforts = selectable_efforts(name, (item.get("effort") for item in levels if isinstance(item, dict)))
            default = entry.get("default_reasoning_level")
            if not isinstance(default, str) or default not in efforts:
                default = None
            context = entry.get("context_window")
            if type(context) is not int or not 0 < context <= 2**63 - 1:
                context = None
            maximum = entry.get("max_context_window")
            if (type(maximum) is not int or not 0 < maximum <= 2**63 - 1
                    or context is not None and maximum < context):
                maximum = None
            row = (name, priority, efforts, default, context, maximum)
        key = name.casefold()
        if key not in seen:
            seen[key] = row
        elif seen[key] != row:
            seen[key] = None
    rows = sorted((row for row in seen.values() if row is not None), key=lambda row: (row[1], row[0]))
    models = []
    for name, _priority, efforts, default, context, maximum in rows:
        item = {"id": name, "reasoning_efforts": list(efforts), "default_reasoning_effort": default}
        if context is not None:
            item["context_window"] = context
        if maximum is not None:
            item["max_context_window"] = maximum
        models.append(item)
    return models


def _catalog(argv, env, deadline) -> dict:
    """Read the catalog using an already verified client and confirmed session."""
    deadline = min(deadline, time.monotonic() + CATALOG_TIMEOUT_SECONDS)
    try:
        if time.monotonic() >= deadline:
            raise ProviderError("timeout", "The Codex model catalog request timed out.")
        with temporary_workdir(prefix="anaconda-codex-catalog-") as cwd:
            entries = capture([*argv, *codex._CHATGPT_CONFIG, "debug", "models"], cwd, b"", _read_catalog,
                              deadline, label="Codex", env=env)
        models = _models(entries)
        if time.monotonic() >= deadline:
            raise ProviderError("timeout", "The Codex model catalog request timed out.")
    except OSError:
        raise ProviderError("transport_error", "Could not retrieve the model catalog from Codex.") from None
    return {"provider": "codex", "source": "codex_cli", "login": "chatgpt", "access_verified": False,
            "models": models}


def catalog() -> dict:
    """Return the visible catalog; membership does not verify access to a model."""
    deadline = time.monotonic() + CATALOG_TIMEOUT_SECONDS
    try:
        argv, env = codex.executable(), codex._oauth_environment()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProviderError("timeout", "The Codex model catalog request timed out.")
        if not codex._login_status(argv, env, min(10, remaining), deadline):
            raise ProviderError("authentication_rejected", codex.LOGIN_REQUIRED)
        return _catalog(argv, env, deadline)
    except OSError:
        raise ProviderError("transport_error", "Could not retrieve the model catalog from Codex.") from None
