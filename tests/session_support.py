"""An in-memory transport that records submitted prompts and source approvals."""
from unittest.mock import Mock

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository


def _session(tmp_path, monkeypatch, files):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "session")
    sent = []

    def submit(prompt, settings, **kwargs):
        sent.append(prompt.text)
        return "Resposta local.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    chat, scope, confirm = Conversation(), GitScope(repo, "src", tmp_path / "profile"), Mock(return_value=True)

    def ask(question, **settings):
        result = chat.ask(question, ChatSettings(**settings), scope, confirm=confirm)
        assert result["prompt_bytes"] == len(sent[-1].encode())
        return result

    return chat, ask, confirm, sent
