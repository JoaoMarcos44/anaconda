"""Local console selections, separate from repository checkpoints."""
from __future__ import annotations

import json
from pathlib import Path

from .codex_models import validate_effort
from .integrity import unique_object
from .ledger_store import _json, _missing, _store
from .review import validate_settings


def _key(provider: str, kind: str) -> str:
    return f"anaconda_console_preferences:{provider}:{kind}"


def _read_value(raw, keys: set[str]) -> dict | None:
    if not isinstance(raw, str) or len(raw) > 1024:
        return None
    try:
        value = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) and value.keys() == keys else None


def load(data_dir: Path, provider: str) -> dict:
    """Read only valid saved selections without creating or migrating a profile."""
    validate_settings(provider, "model", False, None)
    store = _store(data_dir)
    if _missing(store):
        return {}
    model_key, skill_key = _key(provider, "model"), _key(provider, "skill")
    with store.read_only() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            rows = dict(conn.execute("SELECT key, value FROM ledger_meta WHERE key IN (?, ?)", (model_key, skill_key)))
        finally:
            conn.rollback()

    result = {}
    model = _read_value(rows.get(model_key), {"model", "effort"})
    if model is not None:
        try:
            validate_settings(provider, model["model"], False, None)
            validate_effort(provider, model["model"], model["effort"])
        except ValueError:
            pass
        else:
            result.update(model)
    skill = _read_value(rows.get(skill_key), {"skill"})
    if skill is not None:
        try:
            validate_settings(provider, "model", False, skill["skill"])
        except ValueError:
            pass
        else:
            result.update(skill)
    return result


def _save(data_dir: Path, provider: str, kind: str, value: dict) -> None:
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        conn.execute("""INSERT INTO ledger_meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (_key(provider, kind), _json(value)))


def save_model(data_dir: Path, provider: str, model: str, effort: str | None) -> None:
    """Save the model and effort together without changing the saved focus."""
    validate_settings(provider, model, False, None)
    validate_effort(provider, model, effort)
    _save(data_dir, provider, "model", {"model": model, "effort": effort})


def save_skill(data_dir: Path, provider: str, skill: str | None) -> None:
    """Save or clear the focus without changing the saved model and effort."""
    validate_settings(provider, "model", False, skill)
    _save(data_dir, provider, "skill", {"skill": skill})
