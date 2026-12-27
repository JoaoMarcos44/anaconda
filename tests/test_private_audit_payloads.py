"""The audit store is a privacy boundary even without a provider or a CLI."""
from __future__ import annotations

from copy import deepcopy
import json
from uuid import uuid4

import pytest

from anaconda_harness import ledger, prompt_privacy


def _report(root):
    return {"repository": str(root.resolve()), "commit": "1a" * 20, "scope": "src", "model": "synthetic",
            "summary": "Como trocar minha senha atual?", "limitations": ["Sem acesso à rede."],
            "findings": [{"path": "src/sample.py", "line": 1, "quote": 'senha = os.getenv("DB_PASSWORD")',
                          "observation": "O código só lê a configuração.",
                          "recommendation": "Confira a variável de ambiente.",
                          "references": [{"path": "src/data.py", "role": "context", "line": 3,
                                          "quote": 'api_key = settings.get("API_KEY")'}]}]}


_FIELDS = [
    "summary", "limitations", "notes", "model", "provider", "commit", "selection_id", "started_at",
    "provider_execution", "metadata_key", "coverage_note", "observation", "recommendation", "quote",
    "cause", "impact", "preconditions", "reference", "reference_note", "condition", "metadata_quote",
]


def _taint(report, field, text):
    finding = report["findings"][0]
    if field == "limitations":
        report["limitations"].append(text)
    elif field == "notes":
        report["notes"] = [{"content": text}]
    elif field == "provider_execution":
        report[field] = {"requested_model": text}
    elif field == "metadata_key":
        report["metadata"] = {text: None}
    elif field == "metadata_quote":
        report["metadata"] = {"quote": text}
    elif field == "coverage_note":
        report["coverage"] = {"notes": [text]}
    elif field == "preconditions":
        finding[field] = ["Linux", text]
    elif field == "condition":
        finding["extra"] = {"condition": [text]}
    elif field == "reference":
        finding["references"][0]["quote"] = text
    elif field == "reference_note":
        finding["references"][0]["note"] = text
    elif field in {"observation", "recommendation", "cause", "impact", "quote"}:
        finding[field] = text
    else:
        report[field] = text


def _private(kind):
    marker = "Q7" + uuid4().hex[:18]
    return marker, {"token": "gh" + "p_" + marker + "uF64", "email": marker + "@example.invalid",
                    "assignment": 'senha = "' + marker + '"'}[kind]


def _verify_refusal(profile, report, marker):
    original = deepcopy(report)
    before = {p: p.read_bytes() for p in profile.rglob("*") if p.is_file()}
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        ledger.save(profile, report)
    assert report == original
    assert str(failure.value) == prompt_privacy.BLOCKED
    assert marker not in repr(failure.value)
    assert {p: p.read_bytes() for p in profile.rglob("*") if p.is_file()} == before
    assert all(marker.encode(encoding) not in raw for raw in before.values() for encoding in ("utf-8", "utf-16-le"))


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("kind", ["token", "email", "assignment"])
def test_private_audit_is_refused_before_the_store_exists(tmp_path, capsys, field, kind):
    profile = tmp_path / "profile"
    report = _report(tmp_path)
    marker, text = _private(kind)
    _taint(report, field, text)
    _verify_refusal(profile, report, marker)
    assert not profile.exists()
    out = capsys.readouterr()
    assert marker not in out.err + out.out


@pytest.mark.parametrize("template", [
    {"token": "@M"}, {"name": "API_KEY", "value": "@M"}, {"valor": "@M", "nome": "senha"},
    {"options": [{"key": "db.password", "value": "@M"}]}, {"steps": [["cmd", "--password", "@M"]]},
    {"pin": 4729}, {"args": ["helper", "--pin", 4729]}, {"note": "email=@M%40example.invalid"},
    {"note": "[privado]@M[/privado]"}, {"extra": {"username": "a", "senha": ["@M"]}},
])
@pytest.mark.parametrize("section", ["extra", "provider_execution", "coverage"])
def test_structured_values_never_change_an_existing_store(tmp_path, template, section):
    profile = tmp_path / "profile"
    report = _report(tmp_path)
    good = ledger.save(profile, report)
    encoded = json.dumps(template)
    marker = "J7" + uuid4().hex[:18]
    if "4729" in encoded:
        # Pick an unused PIN. A generated ID can already contain any particular four digits.
        raw = ledger._store(profile).path.read_bytes()
        marker = next(str(n) for n in range(4729, 9999)
                      if all(str(n).encode(charset) not in raw for charset in ("utf-8", "utf-16-le")))
        encoded = encoded.replace("4729", marker)
    report[section] = json.loads(encoded.replace("@M", marker))
    _verify_refusal(profile, report, marker)
    assert ledger.load(profile, good["audit_id"]) == good


@pytest.mark.parametrize("field", _FIELDS)
def test_legacy_audit_cannot_disclose_free_text_on_read(tmp_path, field):
    profile = tmp_path / "profile"
    report = _report(tmp_path)
    good = ledger.save(profile, report)
    marker, text = _private("assignment")
    _taint(report, field, text)
    store = ledger._store(profile)
    saved_finding, = good["findings"]
    finding, = report.pop("findings")
    finding["finding_id"] = saved_finding["finding_id"]
    with store.connect() as db, store.transaction(db):
        db.execute("INSERT INTO anaconda_audits VALUES (?, ?)", ("old", json.dumps(report)))
        db.execute("INSERT INTO anaconda_audit_findings VALUES (?, ?, ?, ?)",
                   ("old", finding["finding_id"], 0, json.dumps(finding)))
    before = store.path.read_bytes()
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        ledger.load(profile, "old")
    assert marker not in repr(failure.value)
    assert store.path.read_bytes() == before
    assert ledger.load(profile, good["audit_id"]) == good


def test_source_references_and_discussion_are_preserved_in_full(tmp_path):
    report = _report(tmp_path)
    report["extra"] = [{"name": "theme", "value": "orange"}, {"name": "API_KEY"}]
    report["provider_execution"] = {"requested_model": "synthetic", "usage": {"input_tokens": 201}}
    original = deepcopy(report)
    saved = ledger.save(tmp_path, report)
    assert report == original
    assert ledger.load(tmp_path, saved["audit_id"]) == saved
    finding, = saved["findings"]
    assert finding.pop("finding_id")
    assert saved.pop("audit_id")
    assert saved.pop("evidence_seal")
    assert saved == original

@pytest.mark.parametrize("count", [0, 1, 42, 12345])
def test_number_of_files_with_secret_names_is_a_count(tmp_path, count):
    report = _report(tmp_path)
    report["coverage"] = {"skipped": {"secret": count, "oversize": 1}}
    saved = ledger.save(tmp_path, report)
    assert ledger.load(tmp_path, saved["audit_id"])["coverage"] == report["coverage"]


@pytest.mark.parametrize("field", ["text", "negative", "sibling", "credential", "other_context"])
def test_only_the_actual_secret_file_count_can_use_the_skip_reason(tmp_path, field):
    report = _report(tmp_path)
    marker = "J7" + uuid4().hex[:18]
    skipped = {"secret": 1}
    report["coverage"] = {"skipped": skipped}
    if field == "text":
        skipped["secret"] = marker
    elif field == "negative":
        skipped["secret"] = -1
    elif field == "sibling":
        skipped["other"] = "token=" + marker
    elif field == "credential":
        skipped["password"] = 1
    else:
        report["metadata"] = {"skipped": {"secret": 1}}
    _verify_refusal(tmp_path / "profile", report, marker)

@pytest.mark.parametrize("area", ["test_counts", "provider_usage", "execution_usage"])
@pytest.mark.parametrize("payload", ["counts", "text", "pin", "outside"])
def test_real_numeric_metrics_are_distinct_from_literals(tmp_path, area, payload):
    report = _report(tmp_path)
    marker = "y8" + uuid4().hex[:17]
    target = {}
    if area == "test_counts":
        report["test_spectrum"] = {"test_counts": target}
        target.update({"pass": 1, "fail": 0, "skip": 1})
        field = "pass"
    else:
        if area == "provider_usage":
            report["provider_usage"] = target
        else:
            report["provider_execution"] = {"usage": target}
        field = "input_tokens"
        target[field] = 2 ** 63 + 5
    if payload == "counts":
        original = deepcopy(report)
        saved = ledger.save(tmp_path, report)
        restored = ledger.load(tmp_path, saved["audit_id"])
        assert restored == saved
        for key in ("test_spectrum", "provider_usage", "provider_execution"):
            assert restored.get(key) == original.get(key)
        return
    if payload == "text":
        target[field] = "senha=" + marker
    elif payload == "pin":
        target["pin"] = 4729
    else:
        report["metadata"] = {"pass": 1}
    _verify_refusal(tmp_path / "profile", report, marker)
