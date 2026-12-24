"""Local conversation recovery across preview, consent and provider failures."""
from unittest.mock import Mock

import pytest

from anaconda_harness import providers
from anaconda_harness import conversation
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.review import ProviderError
from anaconda_harness.terminal import Session


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/a.py": "value_a = 1\n", "src/b.py": "value_b = 2\n"}, "local fixture")
    return GitScope(repo, "src", tmp_path / "profile")


@pytest.mark.parametrize("failure", ["provider", "interrupt", "empty", "oversized"])
def test_failed_turn_keeps_approved_history_for_a_short_retry(source, monkeypatch, failure):
    bad = {
        "provider": ProviderError("unavailable", "falha local simulada"),
        "interrupt": KeyboardInterrupt(),
        "empty": (" ", None),
        "oversized": ("x" * (conversation.MAX_REPLY_BYTES + 1), None),
    }[failure]
    usage = {"cached_input_tokens": 7}
    transport = Mock(side_effect=[("resposta inicial", usage), bad, ("resposta final", None)])
    monkeypatch.setattr(providers.codex, "complete", transport)
    settings = ChatSettings(budget=4096)
    chat = Conversation()
    confirm = Mock(return_value=True)
    first = "Explique src/a.py"
    chat.ask(first, settings, source, confirm=confirm)
    history = chat.history.copy()
    context = chat.context
    previous_size = chat.last_prompt_bytes
    previous_window = chat.last_history_window

    short = "Mais detalhes? "
    short_preview = chat.preview(short, settings, source)
    assert short_preview.turns == 1
    long = short + "x" * (settings.budget - short_preview.prompt_bytes + 1)
    long_preview = chat.preview(long, settings, source)
    assert long_preview.turns == 0
    error = KeyboardInterrupt if failure == "interrupt" else ProviderError
    with pytest.raises(error):
        chat.ask(long, settings, source, confirm=confirm)

    assert chat.history == history and chat.context is context and chat.approved
    assert chat.last_usage == usage and chat.last_prompt_bytes == previous_size
    assert chat.last_history_window == previous_window
    result = chat.ask(short, settings, source, confirm=confirm)
    sent = transport.call_args.args[0]
    assert first in sent and "resposta inicial" in sent and long not in sent
    assert result["prompt_bytes"] == short_preview.prompt_bytes == len(sent.encode("utf-8"))
    assert chat.history == [*history, (short, "resposta final")]
    assert chat.last_history_window == (1, 1)
    confirm.assert_called_once_with(context)


def test_preview_and_declined_new_target_do_not_authorize_a_later_retry(source, monkeypatch):
    transport = Mock(return_value=("resposta local", None))
    monkeypatch.setattr(providers.codex, "complete", transport)
    settings = ChatSettings()
    chat = Conversation()
    accepted = Mock(return_value=True)
    denied = Mock(return_value=False)
    chat.ask("Explique src/a.py", settings, source, confirm=accepted)
    first_context, first_history = chat.context, chat.history.copy()

    question = "Explique src/b.py"
    preview = chat.preview(question, settings, source)
    assert preview.turns == 0 and preview.lines_by_path == (("src/b.py", None),)
    assert chat.context is first_context and chat.history == first_history and chat.approved
    with pytest.raises(conversation.Cancelled):
        chat.ask(question, settings, source, confirm=denied)
    assert transport.call_count == 1 and not chat.approved and not chat.history
    assert chat.context.paths == ("src/b.py",)

    result = chat.ask(question, settings, source, confirm=accepted)
    sent = transport.call_args.args[0]
    assert result["selected"] == ["src/b.py"]
    assert result["prompt_bytes"] == preview.prompt_bytes == len(sent.encode("utf-8"))
    assert "value_b = 2" in sent and "value_a = 1" not in sent
    assert "Explique src/a.py" not in sent
    assert chat.history == [(question, "resposta local")]
    assert accepted.call_count == 2 and denied.call_count == 1


@pytest.mark.parametrize("failure", ["provider", "interrupt"])
def test_first_failed_submission_requires_new_consent(source, monkeypatch, failure):
    bad = (ProviderError("unavailable", "falha local simulada")
           if failure == "provider" else KeyboardInterrupt())
    transport = Mock(side_effect=[bad, ("recuperado", None)])
    monkeypatch.setattr(providers.codex, "complete", transport)
    chat = Conversation()
    settings = ChatSettings()
    confirm = Mock(return_value=True)
    question = "Explique src/a.py"
    error = ProviderError if failure == "provider" else KeyboardInterrupt
    with pytest.raises(error):
        chat.ask(question, settings, source, confirm=confirm)
    assert not chat.history and not chat.approved and chat.last_prompt_bytes is None
    preview = chat.preview(question, settings, source)
    result = chat.ask(question, settings, source, confirm=confirm)
    assert confirm.call_count == 2 and transport.call_count == 2
    assert result["prompt_bytes"] == preview.prompt_bytes
    assert chat.approved and chat.history == [(question, "recuperado")]


@pytest.mark.parametrize("use_sources", [False, True])
def test_switching_providers_and_back_never_revives_old_turns(source, monkeypatch, use_sources):
    session = Session(repo=source.location, scope=source.scope, data_dir=source.profile, use_sources=use_sources)
    usage = {"input_tokens": 19}
    transport = Mock(side_effect=[("resposta anterior", usage), ("nova resposta", None)])
    consent = Mock(return_value=True)
    monkeypatch.setattr(providers.codex, "complete", transport)
    monkeypatch.setattr(session, "confirm_sources", consent)
    session.execute("pergunta anterior")
    session.execute("/provedor codex")
    assert session.chat.history == [("pergunta anterior", "resposta anterior")]

    session.execute("/provedor claude-code")
    session.execute("/provedor codex")
    assert session.chat.last_usage == usage
    preview = session.chat.preview("nova pergunta", session.chat_settings(), session.chat_source())
    session.execute("nova pergunta")
    sent = transport.call_args.args[0]
    assert "pergunta anterior" not in sent and "resposta anterior" not in sent
    assert preview.turns == 0 and preview.prompt_bytes == len(sent.encode("utf-8"))
    assert session.chat.history == [("nova pergunta", "nova resposta")]
    assert consent.call_count == (2 if use_sources else 0)
