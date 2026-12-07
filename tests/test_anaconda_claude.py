"""Exercise the Messages API boundary locally, including incomplete and rejected replies."""
from __future__ import annotations

from http.client import HTTPException
from io import BytesIO
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import claude
from anaconda_harness.review import ProviderError, render_prompt


ANSWER = {"summary": "Revisão de exemplo.", "limitations": [], "findings": []}
MESSAGE = {"type": "message", "role": "assistant", "stop_reason": "end_turn",
           "content": [{"type": "text", "text": json.dumps(ANSWER)}]}


@pytest.fixture
def connection(monkeypatch):
    client = Mock()
    monkeypatch.setattr(claude, "HTTPSConnection", client)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-key")
    return client


def reply(client, message, status=200):
    response = BytesIO(json.dumps(message).encode("utf-8"))
    response.status = status
    client.return_value.getresponse.return_value = response


def test_prompt_schema_endpoint_and_usage(connection):
    reply(connection, {**MESSAGE, "usage": {"input_tokens": 25, "output_tokens": 15,
                      "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0}})
    files = {"src/valor.py": "valor = 10"}
    answer, usage = claude.review(files, "modelo", skill="code-review")
    connection.assert_called_once_with("api.anthropic.com", timeout=claude.TIMEOUT_SECONDS)
    method, path, body, headers = connection.return_value.request.call_args.args
    assert (method, path) == ("POST", "/v1/messages")
    assert headers["x-api-key"] == "fixture-key"
    assert headers["anthropic-version"] == "2023-06-01"
    payload = json.loads(body)
    assert payload["model"] == "modelo"
    assert payload["cache_control"] == {"type": "ephemeral"}
    assert payload["messages"] == [{"role": "user", "content": render_prompt(files, skill="code-review")}]
    assert payload["output_config"]["format"]["schema"] == json.loads(claude.SCHEMA.read_bytes())
    assert "tools" not in payload and b"fixture-key" not in body
    assert answer == ANSWER
    assert usage == {"input_tokens": 25, "output_tokens": 15, "cached_input_tokens": 3,
                     "cache_creation_input_tokens": 0}
    connection.return_value.close.assert_called_once()


@pytest.mark.parametrize("override", [
    {"stop_reason": "max_tokens"}, {"stop_reason": "refusal"}, {"role": "user"},
    {"content": []}, {"content": [*MESSAGE["content"], {"type": "tool_use"}]},
    {"content": [{"type": "text", "text": "incompleto"}]},
])
def test_incomplete_or_nontext_reply_is_rejected(connection, override):
    reply(connection, {**MESSAGE, **override})
    with pytest.raises(ValueError):
        claude.review({}, "modelo")


@pytest.mark.parametrize("status", [302, 400, 401, 403, 404, 429, 500])
def test_http_error_never_retries_redirects_or_echoes_body(connection, status):
    reply(connection, {"error": "private error details"}, status)
    with pytest.raises(ValueError, match=str(status)) as error:
        claude.review({}, "modelo")
    if status in (401, 403):
        assert isinstance(error.value, ProviderError)
        assert error.value.kind == {401: "authentication_rejected", 403: "access_rejected"}[status]
    assert "private" not in str(error.value)
    assert "fixture-key" not in str(error.value)
    connection.return_value.request.assert_called_once()


def test_transport_failure_size_and_missing_credentials(connection, monkeypatch):
    connection.return_value.getresponse.side_effect = HTTPException("bad response")
    with pytest.raises(ValueError, match="comunicação"):
        claude.review({}, "modelo")
    connection.return_value.getresponse.side_effect = None
    reply(connection, MESSAGE)
    monkeypatch.setattr(claude, "MAX_REPLY_BYTES", 16)
    with pytest.raises(ValueError, match="grande"):
        claude.review({}, "modelo")
    connection.reset_mock()
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        claude.review({}, "modelo")
    connection.assert_not_called()


def test_explicit_review_refusal_is_typed(connection):
    reply(connection, {**MESSAGE, "stop_reason": "refusal"})
    with pytest.raises(ProviderError) as error:
        claude.review({}, "modelo")
    assert error.value.kind == "provider_refusal"
