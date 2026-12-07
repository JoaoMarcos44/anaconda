"""Offline, provider-independent capabilities exposed by the native transports."""

import json
import socket
import subprocess

import pytest

from anaconda_harness import codex, local_tools, review
from anaconda_harness.review import ProviderError


@pytest.mark.parametrize("provider,chat_identity,audit_supported,audit_check", [
    ("codex", "unavailable", False, "preflight"),
    ("claude-code", "response", True, "response"),
])
def test_capabilities_describe_actual_transport(provider, chat_identity, audit_supported, audit_check):
    capabilities = review.provider_capabilities(provider)
    assert capabilities["conversation"]["supported"] is True
    assert capabilities["conversation"]["identity_check"] == chat_identity
    assert capabilities["formal_audit"]["supported"] is audit_supported
    assert capabilities["formal_audit"]["identity_check"] == audit_check
    assert all(isinstance(item["reason"], str) and item["reason"] for item in capabilities.values())
    capabilities["formal_audit"]["supported"] = not audit_supported
    assert review.provider_capabilities(provider)["formal_audit"]["supported"] is audit_supported


def test_unknown_provider_is_not_reported_as_supported():
    with pytest.raises(ValueError):
        review.provider_capabilities("unknown")


def test_doctor_reuses_capabilities_without_starting_clients_or_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected client or network access")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(local_tools, "_git_executable", lambda: None)
    monkeypatch.setattr(local_tools.codex, "installed_path", lambda: None)
    monkeypatch.setattr(local_tools.claude_code, "installed_path", lambda: None)
    report = local_tools.doctor()
    for provider in ("codex", "claude-code"):
        assert report["providers"][provider]["capabilities"] == review.provider_capabilities(provider)
        assert report["providers"][provider]["cli_available"] is False
    json.dumps(report)


def test_codex_formal_audit_still_stops_at_identity_preflight(monkeypatch):
    def forbidden():
        pytest.fail("Codex was started despite missing identity transport")
    monkeypatch.setattr(codex, "verified_binary", forbidden)
    with pytest.raises(ProviderError) as error:
        codex.review({"example.py": "value = 1\n"}, "test-model", False)
    assert error.value.kind == "model_unverified" and error.value.execution["provider_calls"] == 0
