"""Claude Code calls run without the operator's instruction files, memory or attachments."""
import json

import pytest

from anaconda_harness import claude_code as cc
from anaconda_harness.review import ProviderError

FLAGS = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
         "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1", "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1"}


def test_settings_turn_off_git_instructions():
    assert json.loads(cc._SETTINGS)["includeGitInstructions"] is False


def test_every_subprocess_gets_isolation_flags_and_keeps_the_environment(monkeypatch):
    monkeypatch.setenv("ANACONDA_CLAUDE_AUTH_MODE", "client")
    monkeypatch.setenv("ANACONDA_SENTINELA", "preservada")
    calls = []

    def fake(argv, cwd, data, reader, deadline, **options):
        calls.append((argv, options.get("env")))
        if argv[-1] == "--version":
            return "2.1.300"
        if argv[-2:] == ["auth", "status"]:
            return {"auth_method": "claude.ai", "logged_in": True}
        raise ProviderError("provider_error", "parada sintética")

    monkeypatch.setattr(cc, "_capture", fake)
    monkeypatch.setattr(cc, "verified_binary", lambda: (["claude"], "0" * 64))
    with pytest.raises(ProviderError) as exc:
        cc.complete("pergunta", "claude-opus-4-1", authorized=True)
    assert [argv[1] for argv, _ in calls] == ["--version", "auth", "-p"]
    for _, env in calls:
        assert env is not None and FLAGS.items() <= env.items()
        assert env["ANACONDA_SENTINELA"] == "preservada"
    assert exc.value.execution["isolation_env"] == sorted(FLAGS)
