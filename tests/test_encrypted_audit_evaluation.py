"""The experiment CLI consolidates the same local receipts before and after conversion."""
import json
import sys
from unittest.mock import Mock

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import encrypted_profile, experiment, ledger, private_prompt


PASSPHRASE = "Exemplo sintético de três lojas"


def test_evaluate_opens_the_selected_profile_once_for_the_entire_batch(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "loja", tmp_path / "avaliação local"
    case = experiment.create_audit_fixture(repo)["cases"][-1]
    binding = dict(selection_id="a" * 64, commit=case["commit"], provider="fixture",
                   model="fixture", started_at="2025-01-01T00:00:00Z")
    with ledger.audit_attempt(profile, **binding) as completed:
        report = ledger.save(profile, {
            **binding, "repository": str(repo), "scope": "src", "findings": [],
            "finished_at": "2025-01-01T00:00:01Z", "provider_execution": {"response_sha256": "b" * 64},
        }, attempt_id=completed)
    with pytest.raises(KeyboardInterrupt), ledger.audit_attempt(profile, **binding) as interrupted:
        raise KeyboardInterrupt
    records = [
        {"case_id": case["case_id"], "audit_id": report["audit_id"], "response_sha256": "b" * 64},
        {"case_id": case["case_id"], "attempt_id": interrupted},
    ]
    source = tmp_path / "records.json"
    source.write_text(json.dumps({"version": 1, "records": records}), encoding="utf-8")
    args = ["audit-evaluate", "--profile", str(profile), "--input", str(source)]
    hidden = Mock(return_value=PASSPHRASE)
    monkeypatch.setattr(private_prompt, "read_hidden", hidden)
    assert experiment.main(args) == 0
    out, err = capsys.readouterr()
    assert not err
    expected = json.loads(out)
    assert [row["attempt_id"] for row in expected["records"]] == [completed, interrupted]
    hidden.assert_not_called()

    encrypted_profile.protect(profile, PASSPHRASE)
    database = profile / "review-ledger.sqlite3"
    before = database.read_bytes()
    assert experiment.main(args) == 0
    out, err = capsys.readouterr()
    assert not err and PASSPHRASE not in out and json.loads(out) == expected
    hidden.assert_called_once()
    assert hidden.call_args.kwargs["stream"] is sys.stderr
    assert database.read_bytes() == before
    with pytest.raises(LedgerError) as closed:
        ledger.recent_attempts(profile)
    assert closed.value.code == "profile_locked"


def test_cancelled_evaluation_never_opens_the_input_file(tmp_path, monkeypatch, capsys):
    profile = tmp_path / "perfil"
    encrypted_profile.protect(profile, PASSPHRASE)
    hidden = Mock(side_effect=EOFError)
    monkeypatch.setattr(private_prompt, "read_hidden", hidden)
    evaluate = Mock(side_effect=AssertionError("evaluation after cancellation"))
    monkeypatch.setattr(experiment, "evaluate_audits", evaluate)
    assert experiment.main(["audit-evaluate", "--profile", str(profile), "--input", "records.json"]) == 1
    out, err = capsys.readouterr()
    assert not out and err and "Traceback" not in err
    hidden.assert_called_once()
    evaluate.assert_not_called()
