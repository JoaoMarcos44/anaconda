"""A numeric model ID cannot be replayed as a position in a refreshed catalog."""
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, console_preferences
from tests.test_console_choices import catalog, session  # noqa: F401 - fixtures


@pytest.mark.parametrize("inline", [False, True], ids=["line", "tui"])
@pytest.mark.parametrize("entry, error", [("high", "supported level"), ("m", "Several options")])
def test_retry_after_login_requires_reconfirming_numeric_model(session, catalog, monkeypatch, inline, entry, error):
    session.inline_choices = inline
    login = Mock()
    monkeypatch.setattr(codex, "login_chatgpt", login)
    catalog.return_value["models"][1] = {"id": "1", "reasoning_efforts": ["minimal", "medium"]}
    session.execute("/effort")
    session.execute("2")
    assert session.picker.model == "1"
    with pytest.raises(ValueError, match=error):
        session.execute(entry)

    session.execute("/login sign-in")
    login.assert_called_once_with()
    assert not session.model_ids
    catalog.return_value["models"] = [
        {"id": "gpt-other", "reasoning_efforts": ["high"]},
        {"id": "gpt-small", "reasoning_efforts": ["low"]},
        {"id": "1", "reasoning_efforts": ["high"]},
    ]
    session.execute("try again")
    assert session.picker is not None and session.picker.kind == "effort-model"
    assert session.picker.values == ("gpt-other", "gpt-small", "1")
    assert (session.model, session.effort) == ("gpt-small", "low")
    assert not session.data_dir.exists()

    session.execute("3")
    session.execute("high")
    assert (session.model, session.effort) == ("1", "high")
    expected = {"model": "1", "effort": "high"} if inline else {}
    assert console_preferences.load(session.data_dir, "codex") == expected
    session.ask.assert_not_called()
