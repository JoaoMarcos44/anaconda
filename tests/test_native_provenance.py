"""Receipt invariants independent of installed clients, accounts and provider access."""
from hashlib import sha256
import io
import json
import os
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import claude_code, codex, snapshot
from anaconda_harness.claims import claim_graph
from anaconda_harness.integrity import merkle
from anaconda_harness.ledger import save
from anaconda_harness.provenance import Reply, begin, failure_category, finish, require_identity
from anaconda_harness.review import ProviderError


MODEL = "fixture-model"


def test_only_documented_fields_and_typed_measurements_survive_a_reply():
    metadata = begin("codex-exec", MODEL, {"budget": 50})
    session = "00000000-0000-0000-0000-000000000001"
    metadata.update(reported_model=MODEL, provider_session_id=session, provider_calls=0, estimated_cost_usd=0.0,
                    prompt_sha256="0" * 64, observed_plan="max", cli_version="2.1.285", logged_in=False,
                    duration_ms=-1, duration_api_ms=True, observed_skills_count="1", diagnostics="unstructured",
                    usage_source="not_an_adapter_source", binary_sha256="secret", auth_method="password=demo",
                    isolation_env=["CLAUDE_CODE_DISABLE_ATTACHMENTS", "key=value"])
    reply = finish(Reply("ok", {"output_tokens": 0, "input_tokens": True, "extra": 12}, metadata), MODEL)
    assert reply.usage == {"output_tokens": 0}
    assert reply.execution["isolation_env"] == ["CLAUDE_CODE_DISABLE_ATTACHMENTS"]
    assert reply.execution["identity_status"] == "matched" and reply.execution["evaluation_status"] == "verified"
    for key in ("client", "invocation_id", "provider_session_id", "configuration_sha256", "prompt_sha256",
                "reported_model", "requested_model", "provider_calls", "estimated_cost_usd", "logged_in",
                "observed_plan", "cli_version"):
        assert reply.execution[key] == metadata[key]
    for key in ("duration_ms", "duration_api_ms", "observed_skills_count", "diagnostics", "usage_source",
                "binary_sha256", "auth_method"):
        assert key not in reply.execution
    first = dict(reply.execution)
    assert finish(reply, MODEL).execution == first


def test_digest_covers_exact_text_and_detects_changes():
    reply = Reply("função\n", execution=begin("claude-code-cli", MODEL, {"budget": 50}))
    reply.execution["reported_model"] = MODEL
    finish(reply, MODEL)
    assert reply.execution["response_sha256"] == sha256("função\n".encode()).hexdigest()
    assert reply.execution["provider_session_id"] is None
    assert begin("claude-code-cli", MODEL, {"budget": 50})["invocation_id"] != reply.execution["invocation_id"]
    reply.text = "função"
    for previous in (reply.execution["response_sha256"], "á", 17):
        reply.execution["response_sha256"] = previous
        with pytest.raises(ProviderError) as caught:
            finish(reply, MODEL)
        assert caught.value.kind == "integrity_mismatch"


@pytest.mark.parametrize("text", ["", " \n", "\ud800", None])
def test_incomplete_text_cannot_be_verified(text):
    with pytest.raises(ProviderError) as caught:
        finish(Reply(text, execution={"reported_model": MODEL}), MODEL)
    assert caught.value.kind == "invalid_response"


def test_init_and_self_identification_are_insufficient():
    events = [{"type": "system", "subtype": "init", "model": MODEL, "tools": []},
              {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn", "num_turns": 1,
               "result": json.dumps({"model": MODEL, "findings": []})}]
    reply = Reply(execution=begin("claude-code-cli", MODEL, {}))
    claude_code._read_events(io.BytesIO(b"\n".join(json.dumps(e).encode() for e in events)), MODEL, reply)
    finish(reply, MODEL)
    assert reply.execution["reported_model"] is None and reply.execution["evaluation_status"] == "inconclusive"
    with pytest.raises(ProviderError) as caught:
        require_identity(MODEL, reply.execution)
    assert caught.value.kind == "model_unverified"


def test_changed_codex_binary_never_reaches_login(tmp_path, monkeypatch):
    candidate = tmp_path / "codex"
    header = b"MZ00" if os.name == "nt" else b"\xcf\xfa\xed\xfe" if sys.platform == "darwin" else b"\x7fELF"
    candidate.write_bytes(header + b"synthetic bytes")
    monkeypatch.setattr(codex, "installed_path", lambda: str(candidate))
    monkeypatch.setenv("ANACONDA_CODEX_SHA256", sha256(candidate.read_bytes()).hexdigest())
    candidate.write_bytes(candidate.read_bytes() + b"changed")
    check = Mock(side_effect=AssertionError("unexpected client launch"))
    monkeypatch.setattr(codex, "_login_status", check)
    with pytest.raises(ProviderError) as caught:
        codex.native("pergunta sintética", MODEL, False)
    assert caught.value.kind == "binary_integrity" and caught.value.execution["requested_model"] == MODEL
    check.assert_not_called()


def test_git_never_reads_oauth_environment_values(monkeypatch):
    class PlatformEnvironment(dict):
        def items(self):
            raise AssertionError("unexpected enumeration of environment values")

        def get(self, name, default=None):
            assert name not in {"CLAUDE_CODE_OAUTH_TOKEN", "CODEX_ACCESS_TOKEN"}
            return super().get(name, default)

    monkeypatch.setattr(snapshot.os, "environ", PlatformEnvironment(PATH="/example", CODEX_ACCESS_TOKEN="synthetic"))
    environment = snapshot._environment()
    assert environment["PATH"] == "/example" and "CODEX_ACCESS_TOKEN" not in environment


@pytest.mark.parametrize("kind,category", [("timeout", "infrastructure"), ("rate_limit", "usage_limit"),
                                           ("authentication_rejected", "authentication"), ("access_rejected", "authorization"),
                                           ("incomplete_response", "incomplete_response"), ("provider_refusal", "safety_refusal")])
def test_failure_categories_are_distinct(kind, category):
    assert failure_category(kind) == category


def test_historical_graph_still_matches_its_original_external_root(tmp_path):
    profile = tmp_path / "ledger"
    commit = "1" * 40
    report = save(profile, {"repository": str(tmp_path), "commit": commit, "scope": ".", "model": MODEL,
                            "provider": "claude-code-cli", "provider_execution": {"reported_model": MODEL},
                            "summary": "Histórico sintético", "findings": [], "limitations": []})
    original = merkle([{"kind": "claims-v1", "audit_id": report["audit_id"], "commit": commit}])
    graph = claim_graph(profile, report["audit_id"], expected_root=original["root"])
    assert graph["nodes"] == [] and graph["graph_seal"] == original


@pytest.mark.parametrize("observed,provider,kind", [(None, "claude-code-cli", "model_unverified"),
                                                   ("outro", "claude-code-cli", "model_mismatch"),
                                                   (MODEL, "codex-exec", "integrity_mismatch")])
def test_store_rejects_native_report_bound_to_a_different_model_or_client(tmp_path, observed, provider, kind):
    receipt = begin("claude-code-cli", MODEL, {})
    receipt["reported_model"] = observed
    with pytest.raises(ProviderError) as error:
        save(tmp_path / "profile", {"repository": str(tmp_path), "commit": "1" * 40, "scope": ".",
                                    "model": MODEL, "provider": provider, "provider_execution": receipt, "findings": []})
    assert error.value.kind == kind and not (tmp_path / "profile").exists()
