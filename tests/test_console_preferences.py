"""Local console preferences survive restarts without changing checkpoints."""
import json
import sqlite3
from contextlib import closing, contextmanager

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import encrypted_profile, ledger_schema
from anaconda_harness.ledger_store import _store


@pytest.fixture
def preferences():
    from anaconda_harness import console_preferences

    return console_preferences


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [38, 39, 62, 79, 120])
@pytest.mark.parametrize("effort", [None, "xhigh", "persistent"])
def test_provider_status_shows_the_active_choices_after_switching_back(
        preferences, tmp_path, monkeypatch, rich_tty, language, width, effort, capsys):
    from anaconda_harness import codex_models, i18n, terminal, theme

    profile = tmp_path / "profile"
    preferences.save_model(profile, "codex", "saved-model", "low")
    preferences.save_skill(profile, "codex", "evidence-review")
    preferences.save_model(profile, "claude-code", "claude-sonnet-4-6", None)
    preferences.save_skill(profile, "claude-code", "regression-review")
    monkeypatch.setattr(codex_models, "catalog", lambda: pytest.fail("provider status opened the catalog"))
    rich_tty(width=width)
    state = terminal.Session(data_dir=profile, model="gpt-6.3-astra", effort=effort, skill="responsible-disclosure")
    state.inline_choices = True
    state.chat.history = [("question", "answer")]
    with i18n.using(language):
        for cmd in ("/provider", "/provider claude-code", "/provider codex"):
            state.execute(cmd)
            rows = capsys.readouterr().out.splitlines()
            report = " ".join(" ".join(rows).split())
            assert all(theme.cells(row) <= width for row in rows)
            assert len(rows) <= 13
            assert any(i18n.tr("Model") in row and state.model in row for row in rows)
            assert any(i18n.tr("Active focus") in row and state.skill in row for row in rows)
            if "Ctrl+C" in report:
                assert report.index(state.skill) < report.index("Ctrl+C")
            assert i18n.tr("Formal review") in report
            if state.provider == "codex":
                assert state.skill == "responsible-disclosure" and "saved-model" not in report
                assert any(i18n.tr("Effort") in row and row.split()[-1] == (effort or "auto") for row in rows)
                assert ("Ctrl+C" in report) == (effort == "persistent")
            else:
                assert state.skill == "regression-review"
                assert i18n.tr("Effort") not in report and "Ctrl+C" not in report
            assert bool(state.chat.history) == (cmd == "/provider")
            state.chat.history = [("question", "answer")]
    assert preferences.load(profile, "codex") == {"model": "saved-model", "effort": "low", "skill": "evidence-review"}


def test_plain_provider_summary_includes_general_focus_and_auto_without_creating_a_profile(tmp_path, capsys):
    from anaconda_harness import terminal

    state = terminal.Session(data_dir=tmp_path / "profile")
    state.execute("/provider")
    text = capsys.readouterr().out
    assert "Effort: auto" in text and "Active focus: general" in text
    assert "Chat: available" in text and "Formal review: unavailable" in text
    assert not state.data_dir.exists()


def test_load_missing_profile_never_creates_it(tmp_path, preferences):
    profile = tmp_path / "missing"
    assert preferences.load(profile, "codex") == {}
    assert not profile.exists()


def test_load_rejects_unknown_provider_without_creating_profile(tmp_path, preferences):
    profile = tmp_path / "missing"
    with pytest.raises(ValueError):
        preferences.load(profile, "unknown")
    assert not profile.exists()


def test_load_existing_profile_does_not_write_or_create_preferences(tmp_path, preferences):
    profile = tmp_path / "profile"
    store = _store(profile)
    with store.connect():
        pass
    before = store.path.read_bytes()
    assert preferences.load(profile, "codex") == {}
    assert store.path.read_bytes() == before


def test_preferences_are_independent_by_profile_provider_and_kind(tmp_path, preferences):
    first, second = tmp_path / "first", tmp_path / "second"
    preferences.save_model(first, "codex", "gpt-6.3-astra", "persistent")
    assert preferences.load(first, "codex") == {"model": "gpt-6.3-astra", "effort": "persistent"}

    preferences.save_skill(first, "codex", "code-review")
    preferences.save_skill(first, "claude-code", "context-builder")
    assert preferences.load(first, "claude-code") == {"skill": "context-builder"}
    preferences.save_model(first, "claude-code", "claude-sonnet-4-6", None)
    preferences.save_model(second, "codex", "other-model", None)

    preferences.save_model(first, "codex", "new-model", "high")
    assert preferences.load(first, "codex") == {
        "model": "new-model", "effort": "high", "skill": "code-review",
    }
    assert preferences.load(first, "claude-code") == {
        "model": "claude-sonnet-4-6", "effort": None, "skill": "context-builder",
    }
    assert preferences.load(second, "codex") == {"model": "other-model", "effort": None}

    preferences.save_skill(first, "codex", None)
    assert preferences.load(first, "codex") == {"model": "new-model", "effort": "high", "skill": None}
    assert preferences.load(second, "claude-code") == {}


@pytest.mark.parametrize("provider,model,effort,skill,target,target_model", [
    ("codex", "gpt-6.3-astra", "xhigh", "context-builder", "claude-code", "claude-sonnet-4-6"),
    ("claude-code", "claude-opus-4-6", None, "regression-review", "codex", "gpt-6.2-astra"),
])
def test_resume_preserves_outgoing_provider_choices_for_the_session(
        tmp_path, monkeypatch, preferences, provider, model, effort, skill, target, target_model):
    from anaconda_harness import terminal, terminal_dispatch

    saved_choices = {
        "codex": {"model": "gpt-6.3-astra", "effort": "high", "skill": "code-review"},
        "claude-code": {"model": "claude-sonnet-4-6", "effort": None, "skill": "code-review"},
    }
    checkpoint = {"provider": target, "model": target_model, "blue": False, "skill": "code-review",
                  "scope": ".", "budget_tokens": 32000, "audit_id": None, "use_sources": False, "stale": False}
    monkeypatch.setattr(preferences, "load", lambda _path, name: saved_choices[name].copy())
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *_: checkpoint)
    state = terminal.Session(data_dir=tmp_path / "profile", provider=provider, model=model, effort=effort, skill=skill)
    state.inline_choices = True

    state.execute("/resume")
    assert (state.provider, state.model, state.skill) == (target, target_model, "code-review")
    state.execute(f"/provider {provider}")
    assert (state.provider, state.model, state.effort, state.skill) == (provider, model, effort, skill)
    assert not state.data_dir.exists()


def test_initial_resume_does_not_remember_default_provider_before_loading_preferences(tmp_path, monkeypatch, preferences):
    from anaconda_harness import terminal, terminal_dispatch

    saved_choices = {"model": "gpt-6.3-astra", "effort": "high", "skill": "context-builder"}
    checkpoint = {"provider": "claude-code", "model": "claude-sonnet-4-6", "blue": False, "skill": "code-review",
                  "scope": ".", "budget_tokens": 32000, "audit_id": None, "use_sources": False, "stale": False}
    monkeypatch.setattr(preferences, "load", lambda _path, _provider: saved_choices.copy())
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *_: checkpoint)
    state = terminal.Session(data_dir=tmp_path / "profile")
    state.inline_choices = True

    state.execute_command("/retomar", "")
    state.execute("/provider codex")
    assert (state.model, state.effort, state.skill) == ("gpt-6.3-astra", "high", "context-builder")
    assert not state.data_dir.exists()


@pytest.mark.parametrize(
    ("provider", "model", "effort"),
    [
        ("bad-provider", "model", None),
        ("claude", "model", None),
        ("codex", "bad model", None),
        ("claude-code", "opus", None),
        ("codex", "model", "unknown"),
        ("codex", "model", "persistent"),
        ("claude-code", "claude-sonnet-4-6", "high"),
    ],
)
def test_invalid_model_settings_are_rejected_before_any_write(tmp_path, preferences, provider, model, effort):
    profile = tmp_path / "new"
    with pytest.raises(ValueError):
        preferences.save_model(profile, provider, model, effort)
    assert not profile.exists()


@pytest.mark.parametrize(("provider", "skill"), [("codex", "not-a-skill"), ("bad-provider", None)])
def test_invalid_skill_settings_are_rejected_before_any_write(tmp_path, preferences, provider, skill):
    profile = tmp_path / "new"
    with pytest.raises(ValueError):
        preferences.save_skill(profile, provider, skill)
    assert not profile.exists()


def test_invalid_changes_do_not_replace_saved_preferences(tmp_path, preferences):
    preferences.save_model(tmp_path, "codex", "model", "high")
    preferences.save_skill(tmp_path, "codex", "code-review")
    with pytest.raises(ValueError):
        preferences.save_model(tmp_path, "codex", "invalid model", None)
    with pytest.raises(ValueError):
        preferences.save_skill(tmp_path, "codex", "invalid-skill")
    assert preferences.load(tmp_path, "codex") == {"model": "model", "effort": "high", "skill": "code-review"}


@pytest.mark.parametrize("raw", [
    "not json",
    json.dumps({"model": "bad model", "effort": None}),
    json.dumps({"model": "model", "effort": "persistent"}),
    json.dumps({"model": "model"}),
    json.dumps({"model": "model", "effort": None, "extra": "not a preference"}),
    '{"model":"model","model":"other","effort":null}',
])
def test_invalid_stored_model_is_ignored_without_losing_skill(tmp_path, preferences, raw):
    preferences.save_model(tmp_path, "codex", "model", "high")
    preferences.save_skill(tmp_path, "codex", "code-review")
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE ledger_meta SET value=? WHERE key=?", (raw, "anaconda_console_preferences:codex:model"))
    assert preferences.load(tmp_path, "codex") == {"skill": "code-review"}


def test_invalid_stored_skill_is_ignored_without_losing_model(tmp_path, preferences):
    preferences.save_model(tmp_path, "codex", "model", None)
    preferences.save_skill(tmp_path, "codex", "code-review")
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE ledger_meta SET value=? WHERE key=?", (
            json.dumps({"skill": "not-a-skill"}), "anaconda_console_preferences:codex:skill",
        ))
    assert preferences.load(tmp_path, "codex") == {"model": "model", "effort": None}


def test_preference_writes_leave_checkpoints_unchanged(tmp_path, preferences):
    store = _store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        ledger_schema.migrate(conn, "session")
        conn.execute("""INSERT INTO anaconda_session_state
            (repository, commit_id, scope, model, budget_tokens, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)""", ("repo", "commit", "src", "model", 123, "today"))
        before = tuple(conn.execute("SELECT * FROM anaconda_session_state").fetchone())
    preferences.save_model(tmp_path, "codex", "new-model", "high")
    preferences.save_skill(tmp_path, "codex", "code-review")
    with store.read_only() as conn:
        assert tuple(conn.execute("SELECT * FROM anaconda_session_state").fetchone()) == before


def test_preference_writes_do_not_create_a_checkpoint(tmp_path, preferences):
    preferences.save_model(tmp_path, "codex", "model", None)
    preferences.save_skill(tmp_path, "codex", None)
    with _store(tmp_path).read_only() as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='anaconda_session_state'").fetchone() is None


def test_protected_profile_access_always_goes_through_its_connection(tmp_path, preferences, monkeypatch):
    preferences.save_model(tmp_path, "codex", "model", "high")
    calls = []
    locked = True

    @contextmanager
    def protected_connect(path, mode, timeout, *, rows):
        calls.append(mode)
        if locked:
            raise LedgerError("profile_locked", "locked")
        with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                                     timeout=timeout, isolation_level=None)) as conn:
            if rows:
                conn.row_factory = sqlite3.Row
            yield conn

    monkeypatch.setattr(encrypted_profile, "protected", lambda path: True)
    monkeypatch.setattr(encrypted_profile, "connect", protected_connect)
    with pytest.raises(LedgerError, match="locked"):
        preferences.load(tmp_path, "codex")
    with pytest.raises(LedgerError, match="locked"):
        preferences.save_skill(tmp_path, "codex", "code-review")
    locked = False
    preferences.save_skill(tmp_path, "codex", "code-review")
    assert preferences.load(tmp_path, "codex") == {"model": "model", "effort": "high", "skill": "code-review"}
    assert calls == ["ro", "rw", "rw", "ro"]


@pytest.mark.parametrize("convert_existing", [False, True])
def test_preferences_respect_encrypted_profile(tmp_path, preferences, convert_existing):
    password = "synthetic passphrase for isolated test"
    if convert_existing:
        preferences.save_model(tmp_path, "codex", "synthetic-model-42", "high")
    encrypted_profile.protect(tmp_path, password)
    with pytest.raises(LedgerError):
        preferences.load(tmp_path, "codex")
    with encrypted_profile.unlock(tmp_path, password):
        if not convert_existing:
            preferences.save_model(tmp_path, "codex", "synthetic-model-42", "high")
        preferences.save_skill(tmp_path, "codex", "code-review")
        assert preferences.load(tmp_path, "codex") == {
            "model": "synthetic-model-42", "effort": "high", "skill": "code-review",
        }
    assert b"synthetic-model-42" not in _store(tmp_path).path.read_bytes()
    with encrypted_profile.unlock(tmp_path, password):
        assert preferences.load(tmp_path, "codex")["skill"] == "code-review"
