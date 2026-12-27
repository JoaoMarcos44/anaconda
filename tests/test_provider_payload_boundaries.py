"""Use only local adapters and synthetic markers. Check the CLI, receipts and sealed trial output."""
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4

import pytest

from anaconda_harness import claude_code, cli, experiment, i18n, ledger, providers
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError


def _absent(profile, marker, shown):
    assert not any(marker in text for text in (shown.out, shown.err, json.dumps(ledger.recent_attempts(profile))))
    for path in profile.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert not any(marker.encode(encoding) in data for encoding in ("utf-8", "utf-16le", "utf-16be"))


def _ask(profile, provider, question):
    return cli.main(["--prompt", question, "--authorized", "--provider", provider,
                     "--ledger-dir", str(profile), "--format", "json"])


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("lang,warning", [("en", "sensitive data"), ("pt", "dados sensíveis")])
@pytest.mark.parametrize("shape", ["text", "list", "object", "bytes", "prompt", "changed", "many", "public"])
def test_provider_diagnostic_cannot_print_a_payload(tmp_path, monkeypatch, capsys, provider, lang, warning, shape):
    marker = uuid4().hex
    private = "senha=" + marker
    question = "Explain " + marker
    public = "Service unavailable (503)."
    usage = {"input_tokens": 2 ** 63 + 7, "output_tokens": 0}
    digests = []

    def reject(prompt, *args, **kwargs):
        assert question in prompt
        message = {"text": private, "list": [private], "object": {"password": marker},
                   "bytes": private.encode(), "prompt": prompt}.get(shape, public)
        error = ProviderError("incomplete_response", message, usage={**usage, "notes": marker})
        if shape in ("changed", "many"):
            error.args = (private,) if shape == "changed" else (public, private)
        digests.append(sha256(prompt.encode()).hexdigest())
        error.execution = {"prompt_sha256": digests[0], "provider_calls": 1, "prompt": prompt,
                           "debug": private, "usage": {"cached_input_tokens": marker}}
        raise error

    adapter = providers.codex if provider == "codex" else providers.claude_code
    monkeypatch.setattr(adapter, "complete", reject)
    with i18n.using(lang):
        assert _ask(tmp_path, provider, question) == 1
    shown = capsys.readouterr()
    _absent(tmp_path, marker, shown)
    assert (public if shape == "public" else warning) in shown.err
    row, = ledger.recent_attempts(tmp_path)
    assert row["state"] == "failed" and row["audit_id"] is None and row["receipt_seal"]
    execution = row["provider_execution"]
    assert execution["usage"] == usage and execution["prompt_sha256"] == digests[0]
    assert execution["category"] == "incomplete_response" and execution["provider_calls"] == 1


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("shape", ["null", "object", "short", "string", "prompt"])
def test_unstructured_reply_cannot_supply_answer_text(tmp_path, monkeypatch, capsys, provider, shape):
    marker = uuid4().hex
    adapter = providers.codex if provider == "codex" else providers.claude_code

    def reply(prompt, *args, **kwargs):
        if shape == "prompt":
            return (prompt, None) if provider == "codex" else Reply(prompt)
        return {"null": None, "object": {marker: 0, "usage": {}}, "short": (marker,), "string": "OK"}[shape]

    monkeypatch.setattr(adapter, "complete", reply)
    assert _ask(tmp_path, provider, "Explain " + marker) == 1
    _absent(tmp_path, marker, capsys.readouterr())
    row, = ledger.recent_attempts(tmp_path)
    assert row["state"] == "failed"
    assert row["provider_execution"]["outcome"] == "invalid_response"


@pytest.mark.parametrize("mode", ["complete", "partial", "invalid-execution", "missing-execution", "private"])
def test_audit_discards_diagnostics_but_preserves_usage_and_digests(tmp_path, monkeypatch, capsys, mode):
    marker = uuid4().hex
    private = "password=" + marker
    profile, repo = tmp_path / "profile", tmp_path / "repo"
    fixture_repository(repo, {"app.py": "value = 4\n"}, "synthetic")
    summary = private if mode == "private" else "Review complete."
    text = private if mode == "partial" else json.dumps({"summary": summary, "limitations": [], "findings": []})
    usage = {"input_tokens": 12345678901, "output_tokens": 2}
    details = {"reported_model": "sample", "provider_calls": 1, "diagnostic": private, "prompt": marker}
    reply = Reply(text, {**usage, "cached_input_tokens": private, "reasoning_output_tokens": True},
                  [private] if mode == "invalid-execution" else details)
    if mode == "missing-execution":
        del reply.execution
    monkeypatch.setattr(claude_code, "review", lambda *args, **kwargs: reply)
    options = ["--ledger-dir", str(profile), "--format", "json"]
    code = cli.main(["--repo", str(repo), "--scope", "app.py", "--provider", "claude-code", "--model", "sample",
                     "--authorized", *options])
    shown = capsys.readouterr()
    _absent(profile, marker, shown)
    row, = ledger.recent_attempts(profile)
    assert row["receipt_integrity"]["status"] == "verified"
    execution = row["provider_execution"]
    assert execution["usage"] == usage
    if mode in ("invalid-execution", "missing-execution"):
        assert execution["outcome"] == "invalid_response" and "response_sha256" not in execution
    else:
        assert execution["response_sha256"] == sha256(text.encode()).hexdigest()
    if mode == "complete":
        assert code == 0 and row["state"] == "completed"
        report = json.loads(shown.out)
        assert report["audit_id"] == row["audit_id"] and report["provider_usage"] == usage
        assert report == ledger.load(profile, row["audit_id"])
        assert cli.main(["--report", row["audit_id"], "--ledger-dir", str(profile), "--format", "markdown"]) == 0
        markdown = capsys.readouterr()
        _absent(profile, marker, markdown)
        assert report["summary"] == summary and r"Review complete\." in markdown.out
    else:
        assert code == 1 and row["state"] == "failed" and row["audit_id"] is None


@pytest.mark.parametrize("shape", ["sensitive", "object", "missing", "long", "none", "public", "partial", "non-tuple"])
def test_trial_failure_has_only_a_valid_reason_and_no_diagnostic(tmp_path, shape):
    marker = uuid4().hex
    catalog = {"entries": [{"model": "sample", "transport": "codex", "status": "eligible"}]}
    design = experiment.plan(catalog, ["sample"], "development", 1, 2, 320)
    journal = tmp_path / "summary.jsonl"

    def transport(*args):
        if shape == "non-tuple":
            return None
        error = ProviderError("network_error", "offline", usage={"input_tokens": 17, "diagnostic": marker})
        if shape == "missing":
            del error.kind
        elif shape == "partial":
            del error.execution, error.reported_model
        elif shape != "public":
            error.kind = {"sensitive": "senha=" + marker, "object": {"diagnostic": marker},
                          "long": "x" * 81, "none": None}[shape]
        raise error

    result = experiment.run(design, tmp_path, journal, 1, transport=transport)
    saved = journal.read_text(encoding="utf-8")
    assert not any(marker in text for text in (saved, json.dumps(result)))
    trial = json.loads(saved.splitlines()[-2])
    kind = {"public": "network_error", "partial": "network_error", "non-tuple": "invalid_response"}.get(shape, "provider_error")
    assert trial["reason"] == trial["status"] == kind and result["state"] == "stopped_" + kind
    assert trial["evaluation_status"] == "inconclusive" and "score" not in trial
    if shape != "non-tuple":
        assert trial["usage"] == {"input_tokens": 17}
    assert experiment.verify_journal(journal)["status"] == "verified"


@pytest.mark.parametrize("content", [True, 7, None, "text", {"block": 1}])
def test_non_list_error_content_does_not_hide_observed_usage(content):
    marker = uuid4().hex
    event = {"type": "assistant", "error": "unknown", "message": {
        "content": content, "usage": {"output_tokens": 5, "input_tokens": marker}, "diagnostic": marker}}
    reply = Reply()
    with pytest.raises(ProviderError) as caught:
        claude_code._read_events(BytesIO(json.dumps(event).encode()), "sample", reply)
    assert caught.value.kind == "provider_error" and marker not in str(caught.value)
    assert reply.usage == {"output_tokens": 5}


def test_invalid_limit_timestamp_does_not_replace_the_provider_error():
    event = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 10 ** 400}}
    with pytest.raises(ProviderError) as caught:
        claude_code._read_events(BytesIO(json.dumps(event).encode()), "sample", Reply())
    assert caught.value.kind == "usage_limit" and str(10 ** 400) not in str(caught.value)


@pytest.mark.parametrize("form", ["text", "pair", "wrapped", "bytes", "public", "empty"])
def test_revised_diagnostic_has_safe_plain_and_debug_representations(form):
    from traceback import format_exception_only

    marker = uuid4().hex
    private = "password=" + marker
    public = "Service unavailable (503)."
    error = ProviderError("transport_error", public)
    error.args = {"text": (private,), "pair": (public, private), "wrapped": ({"detail": private},),
                  "bytes": (private.encode(),), "public": (public,), "empty": ()}[form]
    with i18n.using("en"):
        expected = public if form == "public" else "Possible sensitive data. The provider diagnostic was withheld."
        assert str(error) == expected
        assert repr(error) == f"ProviderError({expected!r})"
        rendered = [str(error), repr(error), repr([error]), "%r" % error, "".join(format_exception_only(error))]
    assert all(expected in line and marker not in line for line in rendered)
