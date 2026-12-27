"""Offline attempts retain the prompt size and the provenance of observed usage."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import audit_evaluation, claude_code, cli, codex, implementation, investigations, ledger
from anaconda_harness.conversation import Cancelled, ChatSettings, Conversation
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.experiment_tokens import estimate_tokens
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError


MODEL = "synthetic-model"
USAGE = {"input_tokens": 17, "cached_input_tokens": 4, "cache_creation_input_tokens": 0, "output_tokens": 3}
ANSWER = json.dumps({"summary": "Simulação.", "findings": [], "limitations": []})
DIAGNOSTIC = "synthetic-diagnostic-must-be-absent"


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/total.py": "def total(value):\n    return value * 0.9\n"}, "fixture")
    return repo, tmp_path / "profile"


def _metrics(source="result"):
    return {"provider_calls": 1, "estimated_cost_usd": 0.00041, "usage_source": source,
            "reported_model": MODEL, "diagnostic": DIAGNOSTIC, "prompt_bytes": 1}


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_chat_receipt_has_local_wire_size_even_on_cancellation(tmp_path, monkeypatch, provider, interrupted):
    settings = ChatSettings(provider=provider, model=MODEL)
    question = 'Conte as letras de "ação" e 🌱.\nQual é o total?'
    chat = Conversation()
    sent = []
    profile = tmp_path / "profile"

    def client(prompt, *args, **kwargs):
        sent.append(prompt)
        if interrupted:
            error = KeyboardInterrupt()
            error.usage, error.execution = USAGE, _metrics("assistant_message")
            raise error
        if provider == "codex":
            kwargs["execution"].update(_metrics())
            return "Resposta.", USAGE
        return Reply("Resposta.", USAGE, _metrics())

    monkeypatch.setattr(codex if provider == "codex" else claude_code, "complete", client)
    preview = chat.preview(question, settings, count_tokens=estimate_tokens)
    if provider == "claude-code":
        with pytest.raises(Cancelled):
            chat.ask(question, settings, confirm=lambda _: False, data_dir=profile)
    assert not sent and not profile.exists()
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            chat.ask(question, settings, confirm=lambda _: True, data_dir=profile)
        assert not chat.history and chat.last_usage is None
    else:
        result = chat.ask(question, settings, confirm=lambda _: True, data_dir=profile)
        assert result["prompt_bytes"] == chat.last_prompt_bytes == preview.prompt_bytes
        assert chat.last_usage == USAGE
    prompt, = sent
    assert preview.prompt_bytes == len(prompt.encode("utf-8"))
    assert preview.prompt_tokens == (preview.prompt_bytes + 3) // 4
    attempt, = ledger.recent_attempts(profile)
    assert attempt["state"] == ("interrupted" if interrupted else "completed")
    receipt = attempt["provider_execution"]
    assert receipt["prompt_bytes"] == preview.prompt_bytes
    assert receipt["estimated_cost_usd"] == 0.00041 and receipt["usage"] == USAGE
    assert DIAGNOSTIC not in repr(attempt) and question not in repr(attempt)


@pytest.mark.parametrize("status", ["completed", "interrupted", "invalid"])
@pytest.mark.parametrize("source", ["result", "assistant_message"])
def test_case_limits_require_final_usage_before_another_call(project, monkeypatch, status, source):
    repo, profile = project
    limits = {key: count + 1 for key, count in USAGE.items()} | {"total_tokens": 25}
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis="Revisar o cálculo.",
                                 contract="Subtrair o desconto.", budgets={**limits, "provider_calls": 2})
    args = ["--repo", str(repo), "--ledger-dir", str(profile), "--case-id", case["id"],
            "--authorized", "--provider", "claude-code", "--model", MODEL]
    sent = []

    def client(prompt, *args, **kwargs):
        sent.append(prompt)
        if status == "interrupted":
            error = ProviderError("interrupted", "Cancelada.", usage=USAGE)
            error.execution = _metrics(source)
            raise error
        return Reply(ANSWER if status == "completed" else " ", USAGE, _metrics(source))

    monkeypatch.setattr(claude_code, "complete", client)
    plans, reports, previews = [], [], []
    assert cli.main([*args, "--plan"], on_json=plans.append) == 0
    assert not sent
    assert cli.main(args, on_json=reports.append) == (0 if status == "completed" else 1)
    prompt, = sent
    attempt, = ledger.recent_attempts(profile)
    assert attempt["state"] == ("failed" if status == "invalid" else status)
    receipt = attempt["provider_execution"]
    assert receipt["prompt_bytes"] == plans[0]["planning"]["prompt_reserve_bytes"] == len(prompt.encode("utf-8"))
    assert receipt["usage"] == USAGE and receipt["estimated_cost_usd"] == 0.00041
    assert receipt["usage_source"] == source
    assert DIAGNOSTIC not in repr(attempt)
    restored = investigations.get(profile, case["id"])
    assert restored["budget_status"]["attempts"]["known"] == 1
    assert restored["budget_status"]["provider_calls"] == {
        "limit": 2, "known": 1, "unknown_receipts": 0, "remaining": 1}
    assert cli.main([*args, "--privacy"], on_json=previews.append) == 0
    preview, = previews
    partial = source == "assistant_message"
    assert preview["allowed_to_send"] is not partial
    assert set(preview["exhausted_budgets"]) == (set(limits) if partial else set())
    for field, limit in limits.items():
        assert restored["budget_status"][field] == {"known": limit - 1, "limit": limit,
                                                    "unknown_receipts": int(partial), "remaining": None if partial else 1}
    if partial:
        assert cli.main(args) == 1
        assert len(sent) == len(ledger.recent_attempts(profile)) == 1


@pytest.mark.parametrize("stage", ["reply", "interrupted", "provider", "identity", "validation"])
def test_patch_receipt_retains_only_measured_usage_across_rejection(project, monkeypatch, stage):
    repo, profile = project
    request = "Atualize o cálculo de desconto em src/total.py. 🌱"
    prepared = implementation.prepare(repo, ".", profile, request, target_paths=("src/total.py",))
    sent = []
    source = "assistant_message" if stage == "interrupted" else "result"
    usage = {**USAGE, "reasoning_output_tokens": False, "comment": DIAGNOSTIC}
    original = KeyboardInterrupt() if stage in ("interrupted", "validation") else ProviderError("timeout", DIAGNOSTIC)

    def client(prompt, *args, **kwargs):
        sent.append(prompt)
        if stage in ("interrupted", "provider"):
            original.execution, original.usage = _metrics(source), usage
            raise original
        metrics = _metrics(source)
        if stage == "identity":
            metrics["reported_model"] = "different-model"
        return Reply("invalid patch", usage, metrics)

    monkeypatch.setattr(claude_code, "complete", client)
    if stage == "validation":
        monkeypatch.setattr(implementation, "_evaluate", Mock(side_effect=original))

    def submit():
        return implementation.implement(prepared, provider="claude-code", model=MODEL, blue=False, data_dir=profile)

    if stage == "reply":
        assert submit().state == "REJEITADO"
    else:
        with pytest.raises(type(original)) as failure:
            submit()
        if stage == "identity":
            assert failure.value.kind == "model_mismatch"
        else:
            assert failure.value is original
    prompt, = sent
    assert prepared.bytes == len(prompt.encode("utf-8"))
    assert prepared.estimated_tokens == (prepared.bytes + 3) // 4
    record, = ledger.patches(profile)
    assert record["estado"] == "REJEITADO" and ledger.verify_patch(record)["status"] == "verified"
    assert [r["estado"] for r in record["transicoes"]] == ["PROPOSTO", "REJEITADO"]
    assert DIAGNOSTIC not in repr(record) and request not in repr(record)
    receipt = record["recibo_provedor"]
    assert receipt["prompt_bytes"] == prepared.bytes
    assert receipt["estimated_cost_usd"] == 0.00041 and receipt["provider_calls"] == 1
    assert receipt["usage_source"] == source
    assert record["desfechos"]["uso"] == USAGE
    if stage != "reply":
        assert set(record["desfechos"]) == {"uso"}
        assert "reported_model" not in receipt and "response_sha256" not in receipt


@pytest.mark.parametrize("partial", [False, True])
def test_audit_evaluation_sums_decimal_costs_once_and_keeps_incomplete_usage(tmp_path, partial):
    profile = tmp_path / "profile"
    case = audit_evaluation.create_fixture(tmp_path / "repo")["cases"][-1]
    records = []
    for index, cost in enumerate((0.1, 0.2, 0.0)):
        error = ProviderError("interrupted", "Simulação", usage=USAGE)
        error.execution = {**_metrics("assistant_message" if partial and index == 0 else "result"),
                           "estimated_cost_usd": cost}
        with pytest.raises(ProviderError):
            with ledger.audit_attempt(profile, selection_id="selection", commit=case["commit"],
                                      provider="claude-code-cli", model=MODEL,
                                      started_at="2026-01-01T00:00:00+00:00", execution={}) as aid:
                raise error
        records.append({"case_id": case["case_id"], "attempt_id": aid})
    path = tmp_path / "evaluations.json"
    path.write_text(json.dumps({"version": 1, "records": records}), encoding="utf-8")
    summary = audit_evaluation.evaluate(profile, path)["summary"]
    assert summary["states"] == {"interrupted": 3}
    assert summary["usage"]["total_tokens"] == {"reported": 3, "observed_sum": 72, "total": None if partial else 72}
    assert summary["estimated_cost_usd"] == {"reported": 3, "observed_sum": 0.3, "total": 0.3}


@pytest.mark.parametrize("interrupted", [False, True])
def test_large_token_counts_cannot_replace_the_patch_result_or_cancellation(project, monkeypatch, interrupted):
    repo, profile = project
    prep = implementation.prepare(repo, ".", profile, "Corrija o cálculo.", target_paths=("src/total.py",))
    usage = {"input_tokens": 2**63 + 5, "output_tokens": 0}
    original = KeyboardInterrupt()

    def client(*args, **kwargs):
        if interrupted:
            original.usage, original.execution = usage, _metrics()
            raise original
        return Reply("invalid patch", usage, _metrics())

    monkeypatch.setattr(claude_code, "complete", client)
    options = {"provider": "claude-code", "model": MODEL, "blue": False, "data_dir": profile}
    if interrupted:
        with pytest.raises(KeyboardInterrupt) as error:
            implementation.implement(prep, **options)
        assert error.value is original
    else:
        assert implementation.implement(prep, **options).state == "REJEITADO"
    record, = ledger.patches(profile)
    assert record["estado"] == "REJEITADO" and record["desfechos"]["uso"] == usage


@pytest.mark.parametrize("outcomes", [
    {"uso": {"input_tokens": "senha=" + DIAGNOSTIC}},
    {"uso": {"input_tokens": 22, "pin": 9876}},
    {"notes": {"uso": {"input_tokens": 2**63 + 5}}},
])
def test_patch_usage_exemption_applies_only_to_the_exact_numeric_counter(tmp_path, outcomes):
    from anaconda_harness.prompt_privacy import SensitivePrompt

    pid = ledger.record_patch(tmp_path, commit_base="c" * 40, request_sha256="a" * 64)
    with pytest.raises(SensitivePrompt):
        ledger.transition_patch(tmp_path, pid, "REJEITADO", outcomes=outcomes)
    assert ledger.patch_record(tmp_path, pid)["desfechos"] is None


@pytest.mark.parametrize("nested", [False, True])
def test_patch_transport_failure_distinguishes_absent_measurements_from_zero(project, monkeypatch, nested):
    repo, profile = project
    prepared = implementation.prepare(repo, ".", profile, "Corrija o total.", target_paths=("src/total.py",))
    error = ProviderError("interrupted", DIAGNOSTIC)
    usage = {"input_tokens": 0, "output_tokens": 0}
    error.execution = {"provider_calls": 0, "estimated_cost_usd": 0.0 if nested else False,
                       "usage": {**usage, "note": DIAGNOSTIC} if nested else {"input_tokens": False},
                       "diagnostic": DIAGNOSTIC, "usage_source": DIAGNOSTIC}
    monkeypatch.setattr(claude_code, "complete", Mock(side_effect=error))
    with pytest.raises(ProviderError) as raised:
        implementation.implement(prepared, provider="claude-code", model=MODEL, blue=False, data_dir=profile)
    assert raised.value is error
    record, = ledger.patches(profile)
    assert record["estado"] == "REJEITADO" and DIAGNOSTIC not in repr(record)
    assert record["desfechos"] == ({"uso": usage} if nested else None)
    expected = {"prompt_bytes": prepared.bytes, "provider_calls": 0}
    if nested:
        expected["estimated_cost_usd"] = 0.0
    assert record["recibo_provedor"] == expected


def test_unrecordable_client_metadata_cannot_replace_patch_cancellation(project, monkeypatch):
    repo, profile = project
    prepared = implementation.prepare(repo, ".", profile, "Corrija o total.", target_paths=("src/total.py",))
    original = KeyboardInterrupt()
    original.usage = USAGE
    original.execution = {"provider_calls": 12345678901, "diagnostic": DIAGNOSTIC, "estimated_cost_usd": 0.07}
    monkeypatch.setattr(claude_code, "complete", Mock(side_effect=original))
    with pytest.raises(KeyboardInterrupt) as raised:
        implementation.implement(prepared, provider="claude-code", model=MODEL, blue=False, data_dir=profile)
    assert raised.value is original
    record, = ledger.patches(profile)
    assert record["estado"] == "REJEITADO" and record["desfechos"] == {"uso": USAGE}
    assert record["recibo_provedor"] == {"prompt_bytes": prepared.bytes, "estimated_cost_usd": 0.07}
    assert DIAGNOSTIC not in repr(record)
