"""Compare local A/B observations without recording identifiers or per-case measurements."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Callable

from .rsi_metrics import ARM, CaseOutcomes, CaseScores, InconsistentMetrics, Metrics, check_breakdown
from .rsi_reasons import (CASE_COUNT_CHANGED, CASE_PRECISION_LOST, CASE_RECALL_LOST, CASE_RELEVANT_RECALL_LOST,
                          FEWER_COMPLETE, LOWER_PRECISION, LOWER_RECALL, MORE_FAILURES, NO_IMPROVEMENT,
                          UNSTABLE_MEASUREMENT)


COUNT_ERROR = "Choose a measurement count from 1 to 5."


def valid_count(value: int) -> bool:
    return type(value) is int and 1 <= value <= 5


_NOTICES = {
    "result_changed": "Measurement {} produced different results.",
    "reference_changed": "The reference results changed in measurement {}.",
    "invalid_result": "Measurement {} returned inconsistent metrics.",
    "evaluation_failed": "Measurement {} could not be completed.",
    "outside_worktree": "The evaluator could not load the confirmed worktree for measurement {}.",
    "apply_failed": "The patch did not pass the application checks for measurement {}.",
}


@dataclass(frozen=True)
class Instability:
    """Public context for a failed repetition, without messages from the evaluator."""
    observation: int
    cause: str

    def __post_init__(self):
        if not valid_count(self.observation) or self.observation == 1:
            raise ValueError("Choose a repetition number from 2 to 5.")
        if type(self.cause) is not str or self.cause not in _NOTICES:
            raise ValueError("Unknown reason for the failed measurement.")

    def to_record(self) -> dict[str, int | str]:
        return {"observation": self.observation, "cause": self.cause}

    def notice(self) -> str:
        return _NOTICES[self.cause].format(self.observation)


class UnstableMeasurement(ValueError):
    """A valid first measurement could not be reproduced."""

    def __init__(self, instability: Instability | None = None):
        super().__init__(UNSTABLE_MEASUREMENT)
        self.instability = instability if type(instability) is Instability else None


class ReferenceMismatch(InconsistentMetrics):
    """The confirmed baseline must use the pinned reference results."""

    def __str__(self):
        return "The baseline does not match the expected reference results."


@dataclass(frozen=True)
class WithCaseDetails:
    """Collect one comparison per stable phase, independent of the number of repetitions."""
    evaluate: Callable
    collect: Callable

    def __call__(self, evaluator, worktree, dev_set):
        return self.evaluate(evaluator, worktree, dev_set)


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


def reference_digest(data: dict) -> str:
    """Keep the pinned reference format independent of case order and ANACONDA scores."""
    def fixed(arms):
        return {name: values for name, values in arms.items() if name != ARM}

    cases = sorted(_digest([case.get("id"), case.get("linguagem"), case.get("defeito"), fixed(case["bracos"])])
                   for case in data["casos"])
    totals = data["agregados"]
    languages = {lang: fixed(arms) for lang, arms in totals.get("por_linguagem", {}).items()}
    return _digest([data.get("orcamento_bytes"), fixed(totals["geral"]), languages, cases])


@dataclass(frozen=True)
class Measurement:
    data: dict = field(repr=False)
    metrics: Metrics
    cases: CaseOutcomes = field(repr=False)
    reference: str

    @classmethod
    def read(cls, data: dict, expected_reference: str) -> Measurement:
        metrics = Metrics.from_ab(data)
        # Validate a baseline before trusting the shape of its groups. On a
        # candidate the existing reference check takes precedence over pairing.
        if not expected_reference:
            return cls(data, metrics, check_breakdown(data), reference_digest(data))
        reference = reference_digest(data)
        if reference != expected_reference:
            raise ReferenceMismatch
        return cls(data, metrics, check_breakdown(data), reference)

    def fingerprint(self) -> str:
        """Snapshot before the next callback. Error presence matters, its diagnostic does not."""
        cases = []
        for row in self.data["casos"]:
            arm = row["bracos"][ARM]
            observed = {key: value for key, value in arm.items() if key != "erro"}
            cases.append(_digest([row.get("id"), "erro" in arm, observed]))
        totals = self.data["agregados"]
        groups = {lang: arms[ARM] for lang, arms in totals.get("por_linguagem", {}).items()}
        return _digest([self.reference, totals["geral"][ARM], groups, sorted(cases)])


@dataclass(frozen=True)
class Guard:
    """Require a strict aggregate gain with no loss of completeness, recall or precision."""

    def decide(self, base: Metrics, candidate: Metrics) -> tuple[bool, str]:
        if candidate.cases != base.cases:
            return False, CASE_COUNT_CHANGED
        if candidate.failures > base.failures:
            return False, MORE_FAILURES
        b, c = base.key(), candidate.key()
        if c[0] < b[0]:
            return False, FEWER_COMPLETE
        if c[1] < b[1]:
            return False, LOWER_RECALL
        if candidate.precision < base.precision:
            return False, LOWER_PRECISION
        if c > b:
            return True, "melhora lexicográfica estrita (completos, recall essencial, precisão, -bytes)"
        return False, NO_IMPROVEMENT


def score_loss(base: CaseScores, candidate: CaseScores) -> str | None:
    """Check every paired ID before choosing a reason independently of row order."""
    losses = set()
    for name, (recall, precision, relevant) in candidate.items():
        old_recall, old_precision, old_relevant = base[name]
        if recall < old_recall:
            losses.add(CASE_RECALL_LOST)
        if precision < old_precision:
            losses.add(CASE_PRECISION_LOST)
        if old_relevant is not None:
            if relevant is None:
                raise InconsistentMetrics
            if relevant < old_relevant:
                losses.add(CASE_RELEVANT_RECALL_LOST)
    priority = (CASE_RECALL_LOST, CASE_PRECISION_LOST, CASE_RELEVANT_RECALL_LOST)
    return next((reason for reason in priority if reason in losses), None)
