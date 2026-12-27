"""Offline RSI decisions with a synthetic evaluator, generator and worktrees."""
from contextlib import nullcontext
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, ledger, rsi
from anaconda_harness.implementation import validated_diff
from anaconda_harness.policy import ScopePolicy
from tests.rsi_suite_support import PASSED_SUITE
from tests.test_rsi import ab, diff_level, journal


@pytest.fixture
def trial(tmp_path, monkeypatch):
    repo, profile, dev = tmp_path / "repo", tmp_path / "profile", tmp_path / "dev"
    repo.mkdir()
    dev.mkdir()
    (dev / "case.txt").write_bytes(b"sample")
    rsi.seal_dataset(dev)
    evaluator = tmp_path / "evaluator.py"
    evaluator.write_bytes(b"# synthetic")
    monkeypatch.setattr(rsi, "repository_root", lambda _: repo)
    monkeypatch.setattr(rsi, "_head", lambda _: "a" * 40)
    monkeypatch.setattr(rsi, "freeze_evaluator", lambda *_: (evaluator, sha256(evaluator.read_bytes()).hexdigest()))
    monkeypatch.setattr(rsi, "_inventory", lambda *_: {"nivel.json"})
    monkeypatch.setattr(rsi, "policy_for", lambda *_: ScopePolicy())
    worktree = Mock(side_effect=lambda *_: nullcontext(tmp_path))
    apply = Mock(return_value=[])
    suite = Mock(return_value=PASSED_SUITE)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    monkeypatch.setattr(rsi, "_apply_checked", apply)
    monkeypatch.setattr(rsi, "execute", suite)
    diff = diff_level(complete=6)
    generate = Mock(return_value=rsi.Proposal(diff, 17, 0.01))
    evaluate = Mock(return_value=ab(5, 0.8, 0.5, 1000))
    review = Mock(return_value=True)

    def run(cycles):
        return rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=evaluate, approve_patch=review,
                                 budget=rsi.Budget(cycles, 10_000, 1.0, 60), data_dir=profile)

    return SimpleNamespace(run=run, profile=profile, diff=diff, generate=generate, evaluate=evaluate,
                           review=review, worktree=worktree, apply=apply, suite=suite)


def transitions(row):
    return [event["estado"] for event in row["transicoes"]]


@pytest.mark.parametrize("answer", [None, 0, 1, "false", (False,), {"approved": False}])
def test_non_boolean_review_aborts_before_candidate_work_or_another_request(trial, answer):
    trial.review.return_value = answer
    trial.evaluate.side_effect = [ab(5, 0.8, 0.5, 1000)] + [ab(6, 0.8, 0.5, 1000)] * 3

    with pytest.raises(ValueError, match="approve_patch") as caught:
        trial.run(3)

    with i18n.using("en"):
        assert i18n.tr(str(caught.value)) == "approve_patch must return True or False."
    with i18n.using("pt"):
        assert i18n.tr(str(caught.value)) == "approve_patch deve retornar True ou False."
    trial.review.assert_called_once_with(trial.diff, sha256(trial.diff.encode()).hexdigest())
    trial.generate.assert_called_once()
    trial.worktree.assert_called_once()  # Only the baseline.
    trial.evaluate.assert_called_once()
    trial.apply.assert_not_called()
    trial.suite.assert_not_called()
    row, = ledger.patches(trial.profile)
    assert transitions(row) == ["PROPOSTO", "REJEITADO"]
    assert row["estado"] == "REJEITADO"
    with pytest.raises(ValueError, match="rejeitado"):
        validated_diff(trial.profile, row["id"])
    entries = journal(trial.profile)
    assert [e["tipo"] for e in entries] == ["inicio", "base", "abortado"]
    assert entries[-1]["dados"] == {"erro": "ValueError", "ciclos": 0, "tokens": 17, "custo_usd": 0.01}


@pytest.mark.parametrize("field", ["recall_essenciais_medio", "precisao_relevantes_media"])
@pytest.mark.parametrize("offset, expected", [
    (0.0, "tie"),
    (4e-10, "tie"),
    (9e-10, "inconsistent"),
    (-9e-10, "inconsistent"),
])
def test_reporting_noise_alone_cannot_break_a_tie(trial, field, offset, expected):
    candidate = ab(5, 0.8, 0.5, 1000)
    candidate["agregados"]["geral"][rsi.ARM][field] += offset
    trial.evaluate.side_effect = [ab(5, 0.8, 0.5, 1000), candidate]

    report = trial.run(1)

    result, = report.cycles
    row, = ledger.patches(trial.profile)
    assert result.state == row["estado"] == "REJEITADO"
    assert transitions(row) == ["PROPOSTO", "REJEITADO"]
    assert journal(trial.profile)[-2]["dados"]["estado"] == "REJEITADO"
    if expected == "tie":
        assert result.candidate.key() == report.base.key()
        assert result.reasons == ("sem melhora estrita em (completos, recall essencial, precisão, -bytes)",)
    else:
        assert result.candidate is None
        assert result.reasons == (rsi.METRICS_INCONSISTENT,)


def test_decline_tie_real_gain_and_regression_are_independent_decisions(trial):
    proposals = [rsi.Proposal(diff_level(precision=p), 17, 0.01) for p in (0.6, 0.5, 0.5000000009, 0.4999999991)]
    trial.generate.side_effect = proposals
    trial.review.side_effect = [False, True, True, True]
    trial.evaluate.side_effect = [
        ab(5, 0.8, 0.5, 1000), ab(5, 0.8, 0.5, 1000),
        ab(5, 0.8, 0.5000000009, 1000), ab(5, 0.8, 0.4999999991, 999),
    ]

    report = trial.run(4)

    assert report.stop == "max_ciclos"
    assert (report.tokens, report.cost_usd) == (68, 0.04)
    assert trial.generate.call_count == trial.review.call_count == 4
    assert trial.apply.call_count == 6 and trial.suite.call_count == 6 and trial.evaluate.call_count == 4
    assert [call.kwargs for call in trial.suite.call_args_list] == [
        {"require_complete": True}, {"require_complete": True, "collect_suite": True},
    ] * 3
    declined, tie, gain, loss = report.cycles
    assert declined.candidate is None and declined.reasons == (rsi.REVIEW_REJECTED,)
    assert tie.candidate == report.base and tie.reasons == (rsi.NO_IMPROVEMENT,)
    assert loss.reasons == (rsi.LOWER_PRECISION,)
    assert gain.candidate.key() > report.base.key() > loss.candidate.key()
    assert gain.reasons == ()
    assert validated_diff(trial.profile, gain.patch_id)[1] == proposals[2].diff
    rows = ledger.patches(trial.profile)[::-1]
    entries = journal(trial.profile)
    assert rsi.verify_journal(rsi.journal_path(trial.profile)) == len(entries) == 7
    assert [e["tipo"] for e in entries] == ["inicio", "base", "ciclo", "ciclo", "ciclo", "ciclo", "fim"]
    states = ["REJEITADO", "REJEITADO", "VALIDADO", "REJEITADO"]
    for result, row, entry, state in zip(report.cycles, rows, entries[2:-1], states, strict=True):
        assert row["id"] == result.patch_id == entry["dados"]["patch_id"]
        assert transitions(row) == ["PROPOSTO", state]
        assert row["estado"] == result.state == entry["dados"]["estado"] == state
        assert row["desfechos"]["motivos"] == list(result.reasons) == entry["dados"]["motivos"]


@pytest.mark.parametrize("stage", ["review", "suite", "collection", "evaluation"])
def test_interrupt_ends_only_the_pending_attempt_and_keeps_the_first_validation(trial, stage):
    trial.review.side_effect = [True, KeyboardInterrupt if stage == "review" else True]
    if stage in ("suite", "collection"):
        trial.suite.side_effect = [PASSED_SUITE] * (2 if stage == "suite" else 3) + [KeyboardInterrupt]
    trial.evaluate.side_effect = [ab(5, 0.8, 0.5, 1000), ab(6, 0.85, 0.5, 1000), KeyboardInterrupt]

    with pytest.raises(KeyboardInterrupt):
        trial.run(3)

    assert trial.generate.call_count == trial.review.call_count == 2
    assert trial.apply.call_count == {"review": 2, "suite": 3, "collection": 3, "evaluation": 4}[stage]
    assert trial.suite.call_count == {"review": 2, "suite": 3, "collection": 4, "evaluation": 4}[stage]
    assert [call.kwargs.get("collect_suite", False) for call in trial.suite.call_args_list] == (
        [False, True] * 2)[:trial.suite.call_count]
    assert trial.evaluate.call_count == (3 if stage == "evaluation" else 2)
    pending, first = ledger.patches(trial.profile)
    assert transitions(first) == ["PROPOSTO", "VALIDADO"]
    assert transitions(pending) == ["PROPOSTO", "REJEITADO"]
    assert validated_diff(trial.profile, first["id"])[1] == trial.diff
    assert pending["motivo"] == "erro: KeyboardInterrupt"
    entries = journal(trial.profile)
    assert rsi.verify_journal(rsi.journal_path(trial.profile)) == len(entries) == 4
    assert [e["tipo"] for e in entries] == ["inicio", "base", "ciclo", "abortado"]
    assert entries[-2]["dados"]["patch_id"] == first["id"]
    assert entries[-1]["dados"] == {"erro": "KeyboardInterrupt", "ciclos": 1, "tokens": 34, "custo_usd": 0.02}


def test_lower_recall_cannot_be_hidden_by_rounding_the_report_or_gaining_complete_cases(trial):
    candidate = ab(6, 0.7999999991, 0.5, 999)
    candidate["agregados"]["geral"][rsi.ARM]["recall_essenciais_medio"] = 0.8
    trial.evaluate.side_effect = [ab(5, 0.8, 0.5, 1000), candidate]

    result, = trial.run(1).cycles

    assert result.state == "REJEITADO" and result.reasons == (rsi.METRICS_INCONSISTENT,)
    row, = ledger.patches(trial.profile)
    assert transitions(row) == ["PROPOSTO", "REJEITADO"]


def _measured(complete):
    data = ab(complete, 0.85 if complete == 6 else 0.8, 0.5, 1000)
    data["orcamento_bytes"] = 16000
    reference = ab(3, 0.6, 0.4, 5000)
    for i, (case, sample) in enumerate(zip(data["casos"], reference["casos"], strict=True)):
        case["id"] = f"fixture-held-out-{i}"
        case["defeito"] = f"fixture-group-{i % 2}"
        case["bracos"]["arquivo_alvo"] = sample["bracos"][rsi.ARM]
    data["agregados"]["por_linguagem"]["py"]["arquivo_alvo"] = dict(data["agregados"]["geral"]["arquivo_alvo"])
    return data


@pytest.mark.parametrize("change", [
    "id", "duplicate", "language", "category", "budget", "missing-arm", "extra-arm", "extra-aggregate",
    "swap-reference", "language-aggregate", "typed-count", "reordered", "unchanged",
])
def test_comparison_preserves_case_identity_and_the_same_reference_for_each_case(trial, change):
    base, candidate = _measured(5), _measured(6)
    cases = candidate["casos"]
    first, last = cases[0], cases[-1]
    if change == "id":
        first["id"] = "fixture-replacement"
    elif change == "duplicate":
        first["id"] = last["id"]
    elif change == "language":
        first["linguagem"] = "js"
    elif change == "category":
        first["defeito"] = last["defeito"]
    elif change == "budget":
        candidate["orcamento_bytes"] += 1
    elif change == "missing-arm":
        del first["bracos"]["arquivo_alvo"]
    elif change == "extra-arm":
        first["bracos"]["second"] = first["bracos"]["arquivo_alvo"]
    elif change == "extra-aggregate":
        totals = candidate["agregados"]["geral"]
        totals["second"] = totals["arquivo_alvo"]
    elif change == "swap-reference":
        a, b = first["bracos"], last["bracos"]
        a["arquivo_alvo"], b["arquivo_alvo"] = b["arquivo_alvo"], a["arquivo_alvo"]
    elif change == "language-aggregate":
        candidate["agregados"]["por_linguagem"]["py"]["arquivo_alvo"]["completos"] -= 1
    elif change == "typed-count":
        candidate["agregados"]["geral"]["arquivo_alvo"]["falhas"] = False
    elif change == "reordered":
        cases.reverse()
        for case in cases:
            case["bracos"] = dict(reversed(case["bracos"].items()))
    trial.evaluate.side_effect = [base, candidate]

    report = trial.run(1)
    outcome, = report.cycles
    row, = ledger.patches(trial.profile)
    assert report.tokens == 17 and report.cost_usd == 0.01
    assert trial.evaluate.call_count == 2 and trial.suite.call_count == 2
    assert trial.suite.call_args_list[0].kwargs == {"require_complete": True}
    assert trial.suite.call_args_list[1].kwargs == {"require_complete": True, "collect_suite": True}
    if change in {"reordered", "unchanged"}:
        assert outcome.state == "VALIDADO" and outcome.candidate.complete == 6
        assert not outcome.reasons
    else:
        assert outcome.state == "REJEITADO"
        assert outcome.reasons == (rsi.SCALE_CHANGED,) and outcome.candidate is None
    assert transitions(row) == ["PROPOSTO", outcome.state]
    assert journal(trial.profile)[-2]["dados"]["estado"] == outcome.state
    for part in ("fixture-held-out-", "fixture-group-", "fixture-replacement"):
        assert part not in str(trial.generate.call_args)
        assert all(part.encode() not in p.read_bytes() for p in trial.profile.rglob("*") if p.is_file())


@pytest.mark.parametrize("location", ["aggregate-ratio", "case-ratio", "aggregate-count"])
@pytest.mark.parametrize("baseline", [False, True])
def test_numeric_overflow_is_reported_as_inconsistent_measurement(trial, location, baseline):
    invalid = _measured(6)
    totals = invalid["agregados"]["geral"][rsi.ARM]
    if location == "aggregate-count":
        totals["completos"] = float("inf")
    elif location == "aggregate-ratio":
        totals["precisao_relevantes_media"] = 10**400
    else:
        invalid["casos"][-1]["bracos"][rsi.ARM]["recall_essenciais"] = 10**400
    trial.evaluate.side_effect = [invalid] if baseline else [_measured(5), invalid]
    if baseline:
        with pytest.raises(rsi.InconsistentMetrics):
            trial.run(1)
        trial.generate.assert_not_called()
        assert ledger.patches(trial.profile) == []
        assert journal(trial.profile)[-1]["dados"]["erro"] == "InconsistentMetrics"
    else:
        outcome, = trial.run(1).cycles
        assert outcome.state == "REJEITADO" and outcome.candidate is None
        assert outcome.reasons == (rsi.METRICS_INCONSISTENT,)
        row, = ledger.patches(trial.profile)
        assert transitions(row) == ["PROPOSTO", "REJEITADO"]


def test_an_inconsistent_baseline_aborts_before_any_proposal(trial):
    baseline = ab(5, 0.8, 0.50000000049, 1000)
    baseline["agregados"]["geral"][rsi.ARM]["precisao_relevantes_media"] = 0.50000000051
    trial.evaluate.return_value = baseline

    with pytest.raises(rsi.InconsistentMetrics):
        trial.run(2)

    assert ledger.patches(trial.profile) == []
    trial.generate.assert_not_called()
    trial.review.assert_not_called()
    trial.apply.assert_not_called()
    trial.suite.assert_not_called()
    entries = journal(trial.profile)
    assert [e["tipo"] for e in entries] == ["inicio", "abortado"]
    assert entries[-1]["dados"] == {"erro": "InconsistentMetrics", "ciclos": 0, "tokens": 0, "custo_usd": 0.0}


def _two_languages(complete):
    data = ab(complete, 0.85 if complete == 6 else 0.8, 0.5, 1000)
    groups = data["agregados"]["por_linguagem"]
    groups.clear()
    for start, lang in [(0, "C#"), (5, "Português")]:
        cases = data["casos"][start:start + 5]
        for case in cases:
            case["linguagem"] = lang
        group = [case["bracos"][rsi.ARM] for case in cases]
        groups[lang] = {rsi.ARM: {"casos": len(group), "completos": sum(line["completo"] for line in group),
                                  "recall_essenciais_medio": sum(line["recall_essenciais"] for line in group) / 5,
                                  "precisao_relevantes_media": 0.5, "falhas": 0, "bytes_total": 500}}
    return data


@pytest.mark.parametrize("field,value", [
    ("completos", 0), ("casos", 10), ("bytes_total", 501), ("falhas", False),
    ("precisao_relevantes_media", 0.50000000051), ("recall_essenciais_medio", 1),
    ("bytes_total", "[privado]fixture-summary[/privado]"),
])
@pytest.mark.parametrize("baseline", [True, False])
def test_per_language_results_must_agree_with_the_cases_even_when_global_scores_match(trial, field, value, baseline):
    broken = _two_languages(6)
    broken["agregados"]["por_linguagem"]["Português"][rsi.ARM][field] = value
    trial.evaluate.side_effect = [broken] if baseline else [_two_languages(5), broken]
    if baseline:
        with pytest.raises(rsi.InconsistentMetrics):
            trial.run(2)
        trial.generate.assert_not_called()
        trial.review.assert_not_called()
        trial.apply.assert_not_called()
        assert ledger.patches(trial.profile) == []
        assert [entry["tipo"] for entry in journal(trial.profile)] == ["inicio", "abortado"]
    else:
        result = trial.run(1)
        outcome, = result.cycles
        assert (outcome.state, outcome.reasons, outcome.candidate) == ("REJEITADO", (rsi.METRICS_INCONSISTENT,), None)
        row, = ledger.patches(trial.profile)
        assert transitions(row) == ["PROPOSTO", "REJEITADO"]
        assert (result.tokens, result.cost_usd) == (17, 0.01)
    assert "fixture-summary" not in rsi.journal_path(trial.profile).read_text(encoding="utf-8")


@pytest.mark.parametrize("change", [
    "duplicate-id", "blank-id", "one-id-missing", "non-text-id", "one-language-missing", "extra-language",
    "missing-anaconda", "group-not-a-map", "groups-not-a-map", "label-line", "label-private", "swapped",
])
def test_incomplete_or_ambiguous_baseline_never_generates_a_request(trial, change):
    base = _two_languages(5)
    cases, groups = base["casos"], base["agregados"]["por_linguagem"]
    if change == "duplicate-id":
        cases[1]["id"] = cases[2]["id"]
    elif change == "blank-id":
        cases[1]["id"] = " \t"
    elif change == "one-id-missing":
        del cases[0]["id"]
    elif change == "non-text-id":
        cases[0]["id"] = ["fixture-field"]
    elif change == "one-language-missing":
        del groups["Português"]
    elif change == "extra-language":
        groups["extra"] = groups["C#"]
    elif change == "missing-anaconda":
        groups["C#"] = {}
    elif change == "groups-not-a-map":
        base["agregados"]["por_linguagem"] = None
    elif change == "group-not-a-map":
        groups["C#"] = []
    elif change == "swapped":
        groups["C#"], groups["Português"] = groups["Português"], groups["C#"]
    else:
        name = "C#\nfixture-field" if change == "label-line" else "[privado]fixture-field[/privado]"
        for case in cases[:5]:
            case["linguagem"] = name
        groups[name] = groups.pop("C#")
    trial.evaluate.return_value = base
    with pytest.raises(rsi.InconsistentMetrics):
        trial.run(1)
    trial.generate.assert_not_called()
    trial.review.assert_not_called()
    trial.suite.assert_not_called()
    assert ledger.patches(trial.profile) == []
    assert journal(trial.profile)[-1]["dados"] == {"erro": "InconsistentMetrics", "ciclos": 0, "tokens": 0, "custo_usd": 0.0}
    assert "fixture-field" not in rsi.journal_path(trial.profile).read_text(encoding="utf-8")


def test_measured_groups_follow_the_language_even_when_the_cases_are_interleaved(trial):
    baseline, candidate = _two_languages(5), _two_languages(6)
    records = candidate["casos"]
    candidate["casos"] = [case for pair in zip(records[5:], records[:5], strict=True) for case in pair]
    trial.evaluate.side_effect = [baseline, candidate]
    result = trial.run(1)
    assert result.cycles[0].state == "VALIDADO" and result.cycles[0].candidate.complete == 6
    request, = trial.generate.call_args.args
    assert "linguagem C#: completos 5/5, recall essencial médio 1.000" in request
    assert "linguagem Português: completos 0/5, recall essencial médio 0.600" in request
    assert all(case["id"] not in request for case in records)
