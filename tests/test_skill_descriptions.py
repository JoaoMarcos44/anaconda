"""English review focuses retain their original scope and evidence requirements."""

import pytest

from anaconda_harness.review import SKILLS


EXPECTED_CONCEPTS = {
    "context-builder": ("relevant contracts", "supplied files", "context gaps"),
    "threat-modeling": ("assets", "trust boundaries", "expected protections", "scope"),
    "security-invariants": ("documented security properties", "conditions checked by the code"),
    "code-review": ("contracts", "edge cases", "error handling", "local fixes"),
    "permission-audit": ("authorization decisions", "identity", "requested resource"),
    "data-isolation": (
        "identity", "owner", "operation", "follow the identity", "decision", "resource access",
        "binding is enforced", "recorded results", "different identities", "hypothesis", "opposing control",
        "remains to be verified",
    ),
    "path-validation": (
        "allowed directory", "platform", "path contract", "representation", "decision", "final operation",
        "normalization", "links", "both points", "recorded controls", "allowed resource", "outside",
        "assumptions", "correctness",
    ),
    "redirect-credentials": (
        "origin", "redirect", "restricted fields", "allowed fields", "code", "policy", "recorded controls",
        "same origin", "different origin", "only synthetic labels", "static inference", "independent observation",
        "transfer",
    ),
    "evidence-review": ("citation", "observation", "missing information"),
    "paired-evidence": (
        "positive", "negative control", "same signal", "evidence", "false positive", "omission", "inconclusive",
    ),
    "false-positive-check": ("validations", "contracts", "alternative explanations", "hypothesis"),
    "regression-review": ("behaviors", "fix", "preserve", "test cases"),
    "responsible-disclosure": ("observation", "maintainer", "minimal evidence", "uncertainty", "fix"),
}


def test_skill_ids_and_order_are_stable():
    assert tuple(SKILLS) == tuple(EXPECTED_CONCEPTS)


@pytest.mark.parametrize(("skill", "concepts"), EXPECTED_CONCEPTS.items())
def test_skill_descriptions_are_in_english_and_preserve_the_focus(skill, concepts):
    description = SKILLS[skill].lower()
    for concept in concepts:
        assert concept in description
