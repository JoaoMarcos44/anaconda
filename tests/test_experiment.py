import hashlib
import io
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, experiment, experiment_models
from anaconda_harness.experiment_context import context, prepare
from anaconda_harness.experiment_data import ENTRY, case_repository, cases, digest, fixture_repository, labels
from anaconda_harness.experiment_offline import offline
from anaconda_harness.experiment_score import adjudicate, summarize
from anaconda_harness.review import ProviderError
from anaconda_harness.slicing import physical_lines


def json_file(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("path", [".git/config", "nested/../.GIT/config"])
def test_fixture_repository_rejects_git_metadata_before_initializing(tmp_path, path):
    repo = tmp_path / "repo"
    with pytest.raises(ValueError, match=r"\.git"):
        fixture_repository(repo, {"src/app.py": "value = 1\n", path: "[filter \"run\"]\n"}, "fixture")
    assert not repo.exists()


def test_fixture_repository_preserves_regular_hidden_and_nested_files(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "value = 1\n", ".github/config.yml": "name: fixture\n"}, "fixture")
    assert (repo / "src/app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert (repo / ".github/config.yml").read_text(encoding="utf-8") == "name: fixture\n"


def test_each_fixture_selects_git_once_without_sharing_it_between_cases(tmp_path, monkeypatch):
    from anaconda_harness import experiment_data

    resolve = Mock(wraps=experiment_data._git_executable)
    monkeypatch.setattr(experiment_data, "_git_executable", resolve)
    files = {"src/app.py": "def total(): return 42\n"}
    first = fixture_repository(tmp_path / "first", files, "fixture")
    assert resolve.call_count == 1
    second = fixture_repository(tmp_path / "second", files, "fixture")
    assert resolve.call_count == 2
    assert first == second and len(first) == 40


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
    assert entries["gpt-8-mini"]["status"] == "inventory_only"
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
    assert experiment.plan(catalog, None, "evaluation", 3, 17, 320)["planned_trials"] == 120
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
        assert view["source_bytes"] <= 190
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
    "kind,code", [("authentication_rejected", 401), ("access_rejected", 403), ("rate_limited", 429), ("provider_refusal", 400)]
)
def test_one_failed_call_stops_every_model_and_preserves_journal(catalog, tmp_path, kind, code):
    design = experiment.plan(catalog, None, "development", 1, 8, 320)

    def refusal(*args):
        raw = io.BytesIO()
        detail = "safety_refusal" if kind == "provider_refusal" else f"HTTP {code}"
        raw.write(
            json.dumps({"type": "turn.failed", "error": {"message": f"{detail} private_detail"}}).encode()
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
    assert rows[-2]["evaluation_status"] == "inconclusive"
    assert rows[-2]["category"] == {"authentication_rejected": "authentication", "access_rejected": "authorization",
                                   "rate_limited": "usage_limit", "provider_refusal": "safety_refusal"}[kind]
    another = tmp_path / "another"
    another.mkdir()
    with pytest.raises(FileExistsError):
        experiment.run(design, another, output, 30, transport=transport)
    assert transport.call_count == 1


def test_open_circuit_keeps_the_trial_without_charging_a_transport_call(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320)
    refusal = ProviderError("circuit_open", "O provedor está temporariamente suspenso.")
    refusal.execution["provider_calls"] = 0
    journal = tmp_path / "blocked.jsonl"
    summary = experiment.run(design, tmp_path, journal, 1, transport=Mock(side_effect=refusal))
    assert summary["state"] == "stopped_circuit_open"
    assert summary["attempted"] == 1 and summary["transport_calls"] == 0
    rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["design"]["metrics_version"] == experiment.METRICS_VERSION
    assert "total_input_tokens" in summary["groups"]["gpt-6.2-sol"]["conventional"]["tokens"]
    trial = next(row for row in rows if row["type"] == "trial_finished")
    assert not trial["transport_invoked"] and trial["provider_elapsed_ms"] is None
    assert experiment.verify_journal(journal)["status"] == "verified"


def test_real_marks_are_never_inferred_from_a_cap_or_invalid_reply(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320)
    transport = Mock(return_value=("invalid", {"input_tokens": 7}, "gpt-6.2-sol"))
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
    call = Mock(return_value=(sample, None, "gpt-6.2-sol"))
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


def test_native_catalog_never_requests_api_credentials():
    from unittest.mock import patch
    with patch("socket.socket", side_effect=AssertionError("network")), pytest.raises(ProviderError, match="retirado"):
        experiment_models.api_inventory()


def test_completed_pairs_have_per_model_deltas_and_unknown_counters(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 7, 320)
    answer = json.dumps({"verdict": "satisfied", "explanation": "Controle sintético.", "citations": []})
    transport = Mock(return_value=(answer, {"input_tokens": 10, "output_tokens": 7}, "gpt-6.2-sol"))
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
    coverage = result["evaluation_context"]
    assert coverage["cases"] == 10 and coverage["complete_targets"] == {"conventional": 10, "anaconda": 10}
    for arms in result["context_ablations"].values():
        assert len(arms["full"]["samples"]) == 3
        for arm in arms.values():
            assert arm["target_complete"] and arm["source_bytes"] <= 320
            assert arm["prompt_bytes"] >= arm["source_bytes"]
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


def test_only_native_clients_can_submit_and_legacy_inventory_remains_read_only(catalog, tmp_path):
    with pytest.raises(ProviderError, match="nativo"):
        experiment_models.submit("gpt-test", "openai_responses", "sintético")
    with pytest.raises(ValueError):
        experiment.plan(catalog, ["gpt-8-mini"], "development", 1, 2, 320)


def test_offline_cli_and_live_authorization(tmp_path, monkeypatch, capsys):
    import socket
    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("network")))
    assert experiment.main(["api-catalog"]) == 1 and "retirado" in capsys.readouterr().err
    local = json_file(tmp_path / "cli.json", {"models": [{"slug": "gpt-6.2-sol", "visibility": "list"}]})
    assert experiment.main(["plan", "--codex-catalog", str(local), "--split", "evaluation"]) == 0
    assert json.loads(capsys.readouterr().out)["planned_trials"] == 60
    assert experiment.main(["run", "--codex-catalog", str(local), "--model", "gpt-6.2-sol",
                            "--max-calls", "1", "--output", str(tmp_path / "journal")]) == 1
    assert "--authorized" in capsys.readouterr().err and not (tmp_path / "journal").exists()


@pytest.mark.parametrize("observed,reason", [(None, "model_unverified"), ("different", "model_mismatch")])
def test_unknown_or_switched_model_never_scores_even_a_perfect_answer(catalog, tmp_path, observed, reason):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320)
    answer = json.dumps({"verdict": "satisfied", "explanation": "fixture", "citations": []})
    transport = Mock(return_value=(answer, {"input_tokens": 11}, observed))
    journal = tmp_path / "identity.jsonl"
    result = experiment.run(design, tmp_path, journal, 12, transport=transport)
    row = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()][-2]
    assert row["status"] == row["evaluation_status"] == "inconclusive" and row["reason"] == reason
    assert row["reported_model"] == observed and row["usage"] == {"input_tokens": 11} and "score" not in row
    assert row["fixture_commit"] and row["configuration_sha256"] and row["response_sha256"]
    assert result["paired"]["gpt-6.2-sol"]["complete_pairs"] == 0 and transport.call_count == 1


@pytest.mark.parametrize("version", [
    "senha=demo", "codex-cli 0.1.2\nuser@example.test", "x" * 115 + " password=demo",
])
def test_codex_version_omits_diagnostics_before_truncation(version, monkeypatch):
    read = Mock(return_value=version.encode("utf-8"))
    monkeypatch.setattr(experiment_models, "_local_codex_metadata", read)
    assert experiment_models.codex_version() is None
    read.return_value = b"codex-cli 0.1.2\n"
    assert experiment_models.codex_version() == "codex-cli 0.1.2"


@pytest.mark.parametrize("outcome", ["tuple", "reply", "error", "kind"])
def test_experiment_does_not_journal_untrusted_adapter_fields(outcome, catalog, tmp_path):
    from uuid import uuid4

    from anaconda_harness.provenance import Reply, begin

    marker = uuid4().hex
    secret = "senha=" + marker
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320)
    usage = {"input_tokens": 11, "output_tokens": secret, "notes": marker}
    response = json.dumps({"verdict": "satisfied", "explanation": "fixture", "citations": []})

    def transport(model, client, prompt):
        if outcome == "tuple":
            return response, usage, secret
        details = begin("codex-exec", model, {})
        details.update(reported_model=secret, diagnostic=marker, elapsed_ms=12)
        if outcome in ("error", "kind"):
            kind = "network_error" if outcome == "error" else secret
            failure = ProviderError(kind, "offline", usage=usage, reported_model=secret)
            failure.execution = details
            raise failure
        return Reply(response, usage, details)

    journal = tmp_path / "metrics.jsonl"
    result = experiment.run(design, tmp_path, journal, 1, transport=transport)
    saved = journal.read_text(encoding="utf-8")
    assert marker not in saved and marker not in json.dumps(result)
    trial = json.loads(saved.splitlines()[-2])
    assert trial["reported_model"] is None and "score" not in trial
    assert trial["usage"] == {"input_tokens": 11}
    assert trial["evaluation_status"] == "inconclusive"
    experiment.verify_journal(journal)


def test_benchmark_never_combines_runs_slots_or_provider_identities(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320)
    response = json.dumps({"verdict": "inconclusive", "explanation": "fixture", "citations": []})
    journal = tmp_path / "journal"
    experiment.run(design, tmp_path, journal, 2, transport=Mock(return_value=(response, None, "gpt-6.2-sol")))
    records = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert records[0]["mode"] == records[-1]["mode"] == "synthetic_transport"
    a, b = [row for row in records if row["type"] == "trial_finished"]
    assert experiment.results(design, [a, b])["paired"]["gpt-6.2-sol"]["complete_pairs"] == 1
    with pytest.raises(ValueError, match="selo"):
        experiment.results(design, [a, {**b, "response_sha256": "0" * 64}])
    for other in (a, {**b, "run_id": "another"}, {**b, "reported_model": None}, {**b, "split": "evaluation"},
                  {**b, "transport": "claude-code"}, {**b, "design_sha256": "other"}, {**b, "fixture_commit": "different"},
                  {**b, "mode": "live"}, {**b, "trial_id": a["trial_id"]}, {**b, "provider_execution": a["provider_execution"]},
                  {**b, "response_sha256": "0" * 64}):
        with pytest.raises(ValueError):
            experiment.results(design, [a, {**other, "trial_integrity": experiment.trial_seal(other)}])


def test_verify_persisted_journal_without_provider_access(catalog, tmp_path, monkeypatch, capsys):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "development", 1, 2, 320)
    answer = json.dumps({"verdict": "inconclusive", "explanation": "Caso sintético.", "citations": []})
    journal = tmp_path / "journal.jsonl"
    result = experiment.run(design, tmp_path, journal, 2, transport=Mock(return_value=(answer, None, "gpt-6.2-sol")))
    root = result["run_integrity"]["root"]
    monkeypatch.setattr(experiment, "catalog", Mock(side_effect=AssertionError("unexpected lookup")))
    monkeypatch.setattr(experiment, "run", Mock(side_effect=AssertionError("unexpected provider")))
    assert experiment.main(["verify", str(journal), "--expected-root", root]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert (checked["mode"], checked["attempted"], checked["run_integrity"]) == ("synthetic_transport", 2, result["run_integrity"])
    assert experiment.main(["verify", str(journal), "--expected-root", "0" * 64]) == 1
    records = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    for index, field in ((0, "fixture_commit"), (1, "selected"), (-2, "response_sha256"), (-1, "state")):
        changed = list(records)
        changed[index] = {**changed[index], field: "alterado"}
        journal.write_text("\n".join(json.dumps(row) for row in changed), encoding="utf-8")
        assert experiment.main(["verify", str(journal)]) == 1
    journal.write_text("\n".join(json.dumps(row) for row in records[:-1]), encoding="utf-8")
    assert experiment.main(["verify", str(journal)]) == 1 and "incompleto" in capsys.readouterr().err


@pytest.mark.parametrize("budget", [320, 4096])
def test_complete_contracts_keep_early_returns_mutations_and_source_coordinates(tmp_path, budget):
    inputs = cases("evaluation")
    repo = tmp_path / "repo"
    case_repository(repo, inputs)
    for key, expected in {"e03": ("if total > 100:", "return total - 10"),
                          "e06": ("copia.update(novos)",),
                          "e10": ("if texto.startswith(prefixo):", "return texto[len(prefixo):]")}.items():
        case = prepare(repo, key, inputs[key], tmp_path / "ledger", budget)
        for arm in experiment.CONTEXTS.values():
            view = context(case, **arm)
            assert view["coverage"]["target_complete"]
            assert view["source_bytes"] <= budget
            rows = view["lines"][ENTRY]
            for statement in expected:
                line = next(i for i, text in enumerate(physical_lines(case.files[ENTRY]), 1) if text.strip() == statement)
                assert rows[line].strip() == statement


def test_insufficient_context_never_calls_transport_or_scores(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "evaluation", 1, 2, 1)
    transport = Mock(side_effect=AssertionError("missing contract sent"))
    result = experiment.run(design, tmp_path, tmp_path / "tiny.jsonl", 1, transport=transport)
    transport.assert_not_called()
    assert all(group["metrics"] is None for group in result["groups"]["gpt-6.2-sol"].values())
    rows = [json.loads(line) for line in (tmp_path / "tiny.jsonl").read_text().splitlines()
            if json.loads(line)["type"] == "trial_finished"]
    assert len(rows) == result["attempted"] == design["planned_trials"] and result["transport_calls"] == 0
    assert all(row["evaluation_status"] == "inconclusive" and row["reason"] == "context_incomplete"
               and row["transport_invoked"] is False and row["provider_elapsed_ms"] is None for row in rows)
    assert experiment.verify_journal(tmp_path / "tiny.jsonl")["status"] == "verified"
    with pytest.raises(ValueError, match="bytes"):
        experiment.verify_journal(tmp_path / "tiny.jsonl", max_bytes=20)


def test_real_codex_preflight_before_fixture_or_journal(catalog, tmp_path):
    design = experiment.plan(catalog, ["gpt-6.2-sol"], "evaluation", 1, 2, 320)
    with pytest.raises(ProviderError) as failure:
        experiment.run(design, tmp_path, tmp_path / "unused.jsonl", 1)
    assert failure.value.kind == "model_unverified" and failure.value.execution["provider_calls"] == 0
    assert not (tmp_path / "unused.jsonl").exists()
