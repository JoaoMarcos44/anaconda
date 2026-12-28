"""RSI retains comparisons, not a stack of completed evaluator reports."""
from contextlib import nullcontext
from dataclasses import replace
import gc
from weakref import ref

import pytest

from anaconda_harness import rsi
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.rsi_measurements import WithCaseDetails
from tests.test_rsi_decisions import trial
from tests.test_rsi_repeated_measurements import measurement, skip_suite


class CaseRows(list):
    """Keep a weak handle to the actual rows, independent of the outer dict."""


def live_count(rows):
    if any(handle() is not None for handle in rows):
        gc.collect()
    return sum(handle() is not None for handle in rows)


def observed(rows, *, candidate=False):
    data = measurement(candidate=candidate)
    data["casos"] = CaseRows(data["casos"])
    rows.append(ref(data["casos"]))
    return data


@pytest.mark.parametrize("count", [2, 3, 5])
@pytest.mark.parametrize("candidate", [False, True], ids=["baseline", "candidate"])
def test_intermediate_rows_released_before_the_next_checkout(trial, monkeypatch, count, candidate):
    rows, alive, details = [], [], []

    def checkout(*args):
        alive.append(live_count(rows))
        return nullcontext(trial.profile.parent)

    monkeypatch.setattr(rsi, "with_worktree", checkout)
    root = trial.profile.parent
    evaluator = WithCaseDetails(lambda *_: observed(rows, candidate=candidate),
                                lambda data: details.append(ref(data["casos"])))
    ctx = rsi._prepare(root / "repo", root / "dev", trial.profile, evaluator, (), None, measurements=count)
    if candidate:
        ctx = replace(ctx, reference_sha=rsi._reference_digest(measurement()))
    reasons, result = rsi._measure_series(ctx, trial.diff if candidate else None)

    assert reasons == [] and len(rows) == count
    assert result.metrics == rsi.Metrics.from_ab(measurement(candidate=candidate))
    assert len(details) == 1 and details[0]() is result.data["casos"] is rows[-1]()
    assert trial.apply.call_count == (count if candidate else 0)
    assert alive == [0] * count


@pytest.mark.parametrize("count", [1, 2, 5])
@pytest.mark.parametrize("local", [True, False], ids=["local", "synthetic"])
def test_base_rows_released_before_patch_generation_and_review(trial, monkeypatch, count, local):
    root = trial.profile.parent
    repo = root / "repo"
    skip_suite(monkeypatch)
    rows, alive, details = [], [], []

    def previous_rows():
        alive.append(live_count(rows))

    def evaluate(*args):
        previous_rows()
        return observed(rows, candidate=len(rows) >= count)

    def collect(data):
        details.append((len(rows), data["casos"] is rows[-1]()))

    def propose(request):
        previous_rows()
        return trial.generate(request)

    def review(*args):
        previous_rows()
        return trial.review(*args)

    if local:
        generate = rsi.LocalDiff(repo, "a" * 40, ScopePolicy(), ("nivel.json",), trial.diff, 60)
    else:
        generate = propose
    report = rsi.execute_cycle(repo, root / "dev", generate_patch=generate, evaluate=WithCaseDetails(evaluate, collect),
                               approve_patch=review, budget=None if local else rsi.Budget(1, 10_000, 1.0, 60),
                               data_dir=trial.profile, measurements=count)

    [cycle] = report.cycles
    assert cycle.state == "VALIDADO"
    assert report.base == rsi.Metrics.from_ab(measurement())
    assert cycle.candidate == rsi.Metrics.from_ab(measurement(candidate=True))
    assert details == [(count, True), (2 * count, True)]
    if local:
        trial.generate.assert_not_called()
    else:
        trial.generate.assert_called_once_with(rsi.metrics_request(measurement()))
    trial.review.assert_called_once()
    assert alive == [0] * (2 * count + (1 if local else 2))


def test_late_mismatch_never_collects_a_partial_baseline(trial):
    rows, details = [], []
    root = trial.profile.parent

    def evaluate(*args):
        return observed(rows, candidate=len(rows) == 4)

    evaluator = WithCaseDetails(evaluate, details.append)
    ctx = rsi._prepare(root / "repo", root / "dev", trial.profile, evaluator, (), None, measurements=5)
    with pytest.raises(rsi.UnstableMeasurement):
        rsi._measure_series(ctx)
    gc.collect()
    assert len(rows) == 5 and all(handle() is None for handle in rows)
    assert details == [] and trial.worktree.call_count == 5
