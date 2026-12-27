"""A successful pytest receipt for the offline RSI decision and deadline tests."""
from anaconda_harness.rsi_suite_evidence import SuiteEvidence
from anaconda_harness.sandbox_git import Outcome


PASSED_SUITE = Outcome(0, "", 0.01, False, suite=SuiteEvidence(frozenset({b"x" * 32}), frozenset()))
