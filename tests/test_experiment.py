import hashlib
import io
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, experiment, experiment_models
from anaconda_harness.experiment_context import context, prepare
from anaconda_harness.experiment_data import ENTRY, case_repository, cases, digest, labels
from anaconda_harness.experiment_offline import offline
from anaconda_harness.experiment_score import adjudicate, summarize
from anaconda_harness.review import ProviderError
from anaconda_harness.slicing import physical_lines


def json_file(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def catalog(tmp_path):
    native = json_file(
        tmp_path / "cli.json",
        {
            "models": [
                {"slug": "gpt-6.2-sol", "visibility": "list"},
                {"slug": "gpt-6.2-astra", "visibility": "list"},
                {"slug": "gpt-daybreak-blue-latest", "visibility": "hide"},
            ]
        },
    )
    api = json_file(
        tmp_path / "api.json",
        {
            "object": "list",
            "data": [
                {"id": name}
                for name in (
                    "gpt-6.2-sol",
                    "gpt-daybreak-blue-latest",
                    "gpt-8-mini",
                    "gpt-image-9",
                    "text-embedding-x",
                    "ft:gpt-a:b",
                )
            ],
        },
    )
    return experiment_models.catalog(native, api)


def test_complete_inventory_and_matched_schedule(catalog):
    entries = {r["model"]: r for r in catalog["entries"]}
    assert entries["gpt-6.2-sol"]["catalogs"] == ["codex", "openai_api", "openai_docs"]
    assert entries["gpt-8-mini"]["transport"] == "openai_responses"
    assert entries["gpt-image-9"]["status"] == "different_task_or_modality"
    assert entries["gpt-daybreak-blue-latest"]["status"] == "reserved"
    assert entries["babbage-002"]["status"] == "shut_down"
    assert entries["ft:gpt-a:b"]["status"] == "reserved_or_custom"
    assert catalog["sha256"] == digest(catalog["entries"])
    assert sum("openai_docs" in r["catalogs"] for r in catalog["entries"]) == 108
    d = experiment.plan(catalog, ["gpt-6.2-sol", "gpt-6.2-astra"], "evaluation", 3, 17, 320)
    ordered = list(experiment.schedule(d))
    assert len(ordered) == d["planned_trials"] == 120
    assert len({tuple(r.values()) for r in ordered}) == len(ordered)
    assert ordered == list(experiment.schedule(d))
    assert ordered != list(experiment.schedule({**d, "seed": 77}))
    for a, b in zip(ordered[::2], ordered[1::2]):
        assert {a["arm"], b["arm"]} == set(experiment.ARMS)
        assert [a[k] for k in ("case", "model", "repetition")] == [
            b[k] for k in ("case", "model", "repetition")
        ]
    assert experiment.plan(catalog, None, "evaluation", 3, 17, 320)["planned_trials"] == 180
    with pytest.raises(ValueError):
        experiment.plan(catalog, ["gpt-daybreak-blue-latest"], "evaluation", 3, 0, 10)


def test_no_gold_or_split_leakage_and_shared_budget(tmp_path):
    dev, final = cases("development"), cases("evaluation")
    assert len(dev) == 6 and len(final) == 10 and not (dev.keys() & final.keys())
    assert {v["function"] for v in dev.values()}.isdisjoint(v["function"] for v in final.values())
    repo = tmp_path / "repo"
    case_repository(repo, final)
    for key, value in final.items():
        assert all(
            1 <= n <= len(physical_lines(value["files"][ENTRY])) for n in labels("evaluation")[key]["lines"]
        )
    case = prepare(repo, "e02", final["e02"], tmp_path / "profile", 190)
    for treatment in (False, True):
        view = context(case, planning=treatment, slicing=treatment)
        assert (
            case.contract in view["prompt"]
            and "expected_findings" not in view["prompt"]
            and "e02" not in view["prompt"]
        )
        assert sum(len(case.files[p].encode()) for p in view["selected"]) <= 190
        assert view["prompt_sha256"] == hashlib.sha256(view["prompt"].encode()).hexdigest()
        assert all(
            text == physical_lines(case.files[p])[n - 1]
            for p, lines in view["lines"].items()
            for n, text in lines.items()
        )
    assert not list(repo.rglob("*oracle*"))


def test_adjudication_checks_the_label_and_the_actually_presented_line():
    shown = {ENTRY: {2: "    return x + 2"}}
    cite = {"path": ENTRY, "line": 2, "quote": "return x + 2"}

    def score(verdict, gold, refs):
        return adjudicate(
            json.dumps({"verdict": verdict, "explanation": "Explicação do caso.", "citations": refs}),
            shown,
            {"verdict": gold, "lines": [2]},
        )

    correct = score("violated", "violated", [cite])
    assert correct["correct_with_evidence"]
    for bad in ({**cite, "line": 3}, {**cite, "path": "outside.py"}, {**cite, "quote": "x"}):
        item = score("violated", "violated", [bad])
        assert item["literal_citations"] == 0 and not item["correct_with_evidence"]
    scores = [correct, score("violated", "satisfied", [cite]), score("inconclusive", "violated", [])]
    rows = [{"status": "scored", "score": s, "usage": {"input_tokens": 5}} for s in scores]
    group = summarize(rows, 3)
    assert (group["metrics"]["tp"], group["metrics"]["fp"], group["metrics"]["fn"]) == (1, 1, 1)
    assert group["metrics"]["f1"] == 0.5 and group["metrics"]["correct_with_evidence_rate"] == 1 / 3
    assert (
        group["tokens"]["input_tokens"]["total"] == 15 and group["tokens"]["output_tokens"]["total"] is None
    )
    assert (
        summarize(rows, 4)["metrics"] is None and summarize([], 3)["tokens"]["input_tokens"]["total"] is None
    )
    with pytest.raises(ValueError):
        adjudicate(
            '{"verdict":"satisfied","verdict":"violated"}', shown, {"verdict": "violated", "lines": [2]}
        )


@pytest.mark.parametrize(
    "kind,code", [("authentication_rejected", 401), ("access_rejected", 403), ("rate_limited", 429)]
)
def test_one_failed_call_stops_every_model_and_preserves_journal(catalog, tmp_path, kind, code):
    design = experiment.plan(catalog, None, "development", 1, 8, 320)

    def refusal(*args):
        raw = io.BytesIO()
        raw.write(
            json.dumps({"type": "turn.failed", "error": {"message": f"HTTP {code} private_detail"}}).encode()
        )
        codex.check_events(raw, returncode=1)

    transport = Mock(side_effect=refusal)
    output = tmp_path / "live.jsonl"
    result = experiment.run(design, tmp_path, output, 30, transport=transport)
    assert result["state"] == "stopped_" + kind and transport.call_count == result["attempted"] == 1
    assert result["unattempted"] == design["planned_trials"] - 1
    assert all(v["anaconda_minus_conventional"] is None for v in result["paired"].values())
    content = output.read_text(encoding="utf-8")
    assert "private_detail" not in content
    rows = [json.loads(line) for line in content.splitlines()]
    assert [r["type"] for r in rows] == ["manifest", "context", "trial_started", "trial_finished", "summary"]
    assert rows[-2]["usage"] is None and "score" not in rows[-2] and rows[-2]["status"] == kind
    another = tmp_path / "another"
    another.mkdir()
    with pytest.raises(FileExistsError):
        experiment.run(design, another, output, 30, transport=transport)
    assert transport.call_count == 1


def test_real_marks_are_never_inferred_from_a_cap_or_invalid_reply(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320)
    transport = Mock(return_value=("invalid", {"input_tokens": 7}, None))
    result = experiment.run(design, tmp_path, tmp_path / "cap.jsonl", 1, transport=transport)
    assert result["state"] == "call_limit" and result["attempted"] == 1
    group = next(v for v in result["groups"]["gpt-6.2-sol"].values() if v["attempted"])
    assert group["metrics"] is None and group["tokens"]["input_tokens"] == {
        "observed_trials": 1,
        "observed_sum": 7,
        "total": None,
    }


def test_live_ablation_plan_and_each_single_factor_contrast(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320, context_ablations=True)
    assert design["planned_trials"] == 24 and len(list(experiment.schedule(design))) == 24
    sample = json.dumps({"verdict": "inconclusive", "explanation": "Medição de protocolo.", "citations": []})
    call = Mock(return_value=(sample, None, None))
    result = experiment.run(design, tmp_path, tmp_path / "ablations.jsonl", 24, transport=call)
    contrasts = result["paired"]["gpt-6.2-sol"]["ablations"]
    for reference, value in contrasts.items():
        assert value["complete_pairs"] == 6
        assert value["anaconda_minus_" + reference]["input_tokens"] is None
        assert value["anaconda_minus_" + reference]["f1"] == 0


def test_interruption_leaves_an_uncompleted_start(catalog, tmp_path):
    design = experiment.plan(catalog, None, "development", 1, 0, 320)
    journal = tmp_path / "interrupted.jsonl"
    with pytest.raises(KeyboardInterrupt):
        experiment.run(design, tmp_path, journal, 1, transport=Mock(side_effect=KeyboardInterrupt))
    record = [json.loads(v)["type"] for v in journal.read_text(encoding="utf-8").splitlines()]
    assert record == ["manifest", "context", "trial_started"]


@pytest.mark.parametrize(
    "status, kind",
    [
        (401, "authentication_rejected"),
        (403, "access_rejected"),
        (404, "unavailable_or_unauthorized"),
        (429, "rate_limited"),
    ],
)
def test_api_http_failures_are_typed_and_sanitized(monkeypatch, status, kind):
    from unittest.mock import MagicMock

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-example-only")
    connection = MagicMock()
    response = connection.return_value.getresponse.return_value.__enter__.return_value
    response.status = status
    monkeypatch.setattr(experiment_models, "HTTPSConnection", connection)
    with pytest.raises(ProviderError) as problem:
        experiment_models.api_inventory()
    assert problem.value.kind == kind and "synthetic-example-only" not in str(problem.value)
    connection.assert_called_once_with("api.openai.com", timeout=experiment_models.TIMEOUT_SECONDS)
    response.read.assert_not_called()


def test_completed_pairs_have_per_model_deltas_and_unknown_counters(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 7, 320)
    answer = json.dumps({"verdict": "satisfied", "explanation": "Controle sintético.", "citations": []})
    transport = Mock(return_value=(answer, {"input_tokens": 10, "output_tokens": 7}, "pinned-v1"))
    result = experiment.run(design, tmp_path, tmp_path / "complete.jsonl", 12, transport=transport)
    assert result["state"] == "completed" and result["attempted"] == transport.call_count == 12
    pair = result["paired"]["gpt-6.2-sol"]
    assert pair["complete_pairs"] == 6 and pair["anaconda_minus_conventional"]["f1"] == 0
    assert pair["anaconda_minus_conventional"]["input_tokens"] == 0
    assert pair["anaconda_minus_conventional"]["cached_input_tokens"] is None


def test_offline_ablations_and_scope_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(codex, "complete", Mock(side_effect=AssertionError("network")))
    result = offline(tmp_path, 320)
    assert (
        result["provider_calls"] == 0 and result["provider_usage"] is None and result["model_quality"] is None
    )
    for arms in result["context_ablations"].values():
        assert len(arms["full"]["samples"]) == 3
        assert arms["full"]["prompt_bytes"] <= arms["without_slice"]["prompt_bytes"]
    for sample in result["component_repetitions"]:
        assert sample["cache"]["warm_cache"]["ast_cache_hits"] == 1 and sample["cache"]["same_findings"]
        assert sample["ledger"]["same_evidence"] and sample["ledger"]["integrity"] == "verified"
        assert sample["evidence_graph"]["graph_contradiction_edges"] == 1
    cap = result["capture"]
    assert (
        cap["captured"] == 32
        and cap["skipped"]["file_limit"] == 9
        and cap["volume_skipped"]["total_size"] == 1
    )
    assert cap["target_in_explicit_scope"] and not cap["target_in_first_batch"]
    assert cap["targeted_privacy_skips"] == 1 and not cap["private_file_scanned"]
    assert not cap["outside_in_inventory"] and not cap["denied_in_inventory"]


def test_responses_transport_preserves_observed_usage_and_is_text_only(monkeypatch):
    outgoing = Mock(
        return_value={
            "status": "completed",
            "model": "gpt-test-1",
            "usage": {"input_tokens": 9, "output_tokens": 4, "input_tokens_details": {"cached_tokens": 3}},
            "output": [
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}
            ],
        }
    )
    monkeypatch.setattr(experiment_models, "_api", outgoing)
    assert experiment_models.submit("gpt-test", "openai_responses", "sintético") == (
        "ok",
        {"input_tokens": 9, "output_tokens": 4, "cached_input_tokens": 3},
        "gpt-test-1",
    )
    method, path, body = outgoing.call_args.args
    assert (method, path) == ("POST", "/v1/responses") and body["store"] is False and body["tools"] == []
    outgoing.return_value = {"status": "completed", "output": [{"type": "function_call"}]}
    with pytest.raises(ProviderError, match="ação"):
        experiment_models.submit("gpt-test", "openai_responses", "sintético")


def test_missing_api_key_and_offline_cli_never_request_inference(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    connection = Mock(side_effect=AssertionError("network"))
    monkeypatch.setattr(experiment_models, "HTTPSConnection", connection)
    assert experiment.main(["api-catalog"]) == 1 and "OPENAI_API_KEY" in capsys.readouterr().err
    local = json_file(tmp_path / "cli.json", {"models": [{"slug": "gpt-6.2-sol", "visibility": "list"}]})
    assert experiment.main(["plan", "--codex-catalog", str(local), "--split", "evaluation"]) == 0
    assert json.loads(capsys.readouterr().out)["planned_trials"] == 60
    connection.assert_not_called()


def test_failed_api_response_keeps_reported_tokens_and_halts_global_run(catalog, tmp_path, monkeypatch):
    reply = {
        "status": "failed",
        "model": "gpt-8-mini-001",
        "error": {"code": "permission_denied"},
        "usage": {"input_tokens": 11, "output_tokens": 0},
    }
    monkeypatch.setattr(experiment_models, "_api", Mock(return_value=reply))
    design = experiment.plan(catalog, ["gpt-8-mini"], "development", 1, 2, 320)
    journal = tmp_path / "reported.jsonl"
    result = experiment.run(design, tmp_path, journal, 12)
    assert result["state"] == "stopped_access_rejected" and result["attempted"] == 1
    done = [json.loads(r) for r in journal.read_text(encoding="utf-8").splitlines()][-2]
    assert done["usage"] == {"input_tokens": 11, "output_tokens": 0}
    assert done["reported_model"] == "gpt-8-mini-001" and "score" not in done
