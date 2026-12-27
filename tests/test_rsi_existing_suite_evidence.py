"""Existing suite evidence must survive a reviewed RSI candidate."""
from io import BytesIO
import json
import sys

import pytest

from anaconda_harness import ledger, rsi, sandbox_git
from tests.test_rsi import Fakes, GENEROUS_BUDGET, diff_level, environment, git, journal
from tests.test_rsi_red_green import NEW_TEST, PRIVATE_ID, PROPOSAL


PRIVATE_NODE = "test_private_existing_3f79"
PRIVATE_VALUE = "private_existing_value_238a"
PRIVATE_REPLACEMENT = "private_replacement_value_1c49"
PRIVATE_REASON = "private_existing_skip_reason_5b61"
PRODUCTION_DIFF = (
    "diff --git a/calc.py b/calc.py\n"
    "--- a/calc.py\n"
    "+++ b/calc.py\n"
    "@@ -1,2 +1,2 @@\n"
    " def soma(a, b):\n"
    "-    return a + b\n"
    "+    return a + b + 1\n"
)

HEADER = (
    "import sys\n"
    "import pytest\n"
    "from calc import soma\n"
    "changed = soma(1, 1) == 3\n"
)


def _cycle(environment, source, *, proof=False):
    repo, dev, profile = environment
    (repo / "tests/test_base.py").write_text(HEADER + source, encoding="utf-8")
    git(repo, "add", "tests/test_base.py")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid",
        "commit", "-m", "Existing suite")
    proposal = (PROPOSAL if proof else diff_level(complete=6, recall=0.85)) + PRODUCTION_DIFF
    fake = Fakes(proposal)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET,
                               data_dir=profile, require_red_green=proof)
    cycle, = report.cycles
    entries = journal(profile)
    patch = ledger.patch_record(profile, cycle.patch_id)
    # The original approved diff is retained for review, including its new test name.
    assert patch["desfechos"].pop("diff") == proposal
    evidence = json.dumps(entries) + json.dumps(patch) + json.dumps(fake.requests)
    for private in (PRIVATE_NODE, PRIVATE_VALUE, PRIVATE_REPLACEMENT, PRIVATE_REASON, PRIVATE_ID):
        assert private not in evidence
    assert cycle.state == entries[-2]["dados"]["estado"] == patch["estado"]
    assert not (repo / NEW_TEST).exists() and not git(repo, "status", "--porcelain")
    assert git(repo, "worktree", "list").count("\n") == 1
    return cycle, fake


@pytest.mark.parametrize("source", [
    pytest.param(
        f"@pytest.mark.skipif(changed, reason={PRIVATE_REASON!r})\n"
        f"def {PRIVATE_NODE}():\n    assert not changed\n"
        "def test_anchor():\n    assert True\n",
        id="new-skipif-on-existing-case",
    ),
    pytest.param(
        f"values = ['stable', {PRIVATE_VALUE!r}] if not changed else ['stable', {PRIVATE_REPLACEMENT!r}]\n"
        "@pytest.mark.parametrize('value', values)\n"
        f"def {PRIVATE_NODE}(value):\n    assert value\n",
        id="lost-node-replaced-at-same-count",
    ),
    pytest.param(
        f"value = {PRIVATE_VALUE!r} if not changed else {PRIVATE_REPLACEMENT!r}\n"
        "@pytest.mark.parametrize('value', [value], ids=['unchanged-id'])\n"
        f"def {PRIVATE_NODE}(value):\n    assert value\n",
        id="changed-parameter-with-same-node-id",
    ),
    pytest.param(
        f"@pytest.mark.skipif(not changed, reason={PRIVATE_REASON!r})\n"
        "def test_first(): pass\n"
        f"@pytest.mark.skipif(changed, reason={PRIVATE_REASON!r})\n"
        f"def {PRIVATE_NODE}(): assert not changed\n",
        id="swapped-skip-at-same-count",
    ),
    pytest.param(
        f"if not changed:\n    def {PRIVATE_NODE}(): pass\n"
        "def test_anchor(): pass\n",
        id="vanished-test",
    ),
])
def test_candidate_cannot_lose_existing_suite_evidence(environment, source):
    cycle, fake = _cycle(environment, source)
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.SUITE_FAILED,)
    assert cycle.reason_code == "suite_failed"
    assert cycle.candidate is None and len(fake.evaluations) == 1


def test_reordered_existing_cases_and_preexisting_platform_skip_allow_real_proof(environment, monkeypatch):
    source = (
        f"values = [{PRIVATE_VALUE!r}, {PRIVATE_REPLACEMENT!r}]\n"
        "@pytest.mark.parametrize('value', values if not changed else values[::-1])\n"
        f"def {PRIVATE_NODE}(value):\n    assert value\n"
        f"@pytest.mark.skipif(sys.platform != 'synthetic-platform', reason={PRIVATE_REASON!r})\n"
        "def test_other_platform():\n    assert False\n"
    )
    execute = rsi.execute
    proof_calls = []

    def record(command, cwd, timeout_s, **kwargs):
        result = execute(command, cwd, timeout_s, **kwargs)
        if tuple(kwargs.get("case_files", ())) == (NEW_TEST,):
            proof_calls.append((kwargs.get("require_red", False), result))
        return result

    monkeypatch.setattr(rsi, "execute", record)
    cycle, fake = _cycle(environment, source, proof=True)
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.candidate is not None and len(fake.evaluations) == 2
    assert [strict for strict, _ in proof_calls] == [True, False]
    red, green = (result for _, result in proof_calls)
    assert (red.code, green.code) == (1, 0)
    assert len(red.cases) == 1 and red.cases == green.cases


def test_newly_executed_and_additional_cases_do_not_mask_or_penalize_existing_ones(environment):
    source = (
        f"@pytest.mark.skipif(not changed, reason={PRIVATE_REASON!r})\n"
        "def test_enabled(): assert changed\n"
        f"values = [{PRIVATE_VALUE!r}] + (['extra'] if changed else [])\n"
        "@pytest.mark.parametrize('value', values)\n"
        f"def {PRIVATE_NODE}(value): assert value\n"
    )
    cycle, fake = _cycle(environment, source)
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.candidate is not None and len(fake.evaluations) == 2


def test_baseline_collection_must_not_execute_the_old_failing_test(tmp_path):
    path = tmp_path / "test_running.py"
    path.write_text("from pathlib import Path\ndef test_broken():\n"
                    "    Path('unwanted').touch()\n    assert False\n", encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", path.name]
    collected = sandbox_git.execute_reviewed(command, tmp_path, 60, require_complete=True, collect_suite=True)
    assert collected.code == 0 and not collected.timed_out
    assert len(collected.suite.collected) == 1 and not collected.suite.skipped
    assert not (tmp_path / "unwanted").exists()
    assert not list(tmp_path.glob(".anaconda-cases-*"))
    assert "test_broken" not in repr(collected.suite)


@pytest.mark.parametrize("kwargs", [
    {"collect_suite": True}, {"collect_suite": 1, "require_complete": True},
    {"collect_suite": "yes", "require_complete": True},
])
def test_requesting_a_baseline_is_distinct_from_running_the_suite(tmp_path, kwargs):
    with pytest.raises(ValueError, match="collect_suite"):
        sandbox_git.execute_reviewed([sys.executable, "-m", "pytest"], tmp_path, 60, **kwargs)


@pytest.mark.parametrize("count,records", [
    (None, b""), (None, b"x" * 3), (1, b""), (0, b"\x00" + b"a" * 32),
    (1, b"\x00" + b"a" * 31), (1, b"\x00" + b"a" * 33),
    (1, b"\x02" + b"a" * 32), (1, b"\x00" * 33),
    (2, (b"\x00" + b"a" * 32) * 2), (2, b"\x01" + b"a" * 32 + b"\x00" + b"a" * 32),
    (2**32 - 1, b""),
])
def test_unreadable_duplicate_or_truncated_receipts_do_not_prove_the_suite(count, records):
    from anaconda_harness.rsi_suite_evidence import read_suite

    header = count.to_bytes(4, "big") if count is not None else b""
    assert read_suite(BytesIO(header + records)) is None


def test_receipts_are_bounded_digests_with_a_distinct_skip_status():
    from anaconda_harness.rsi_suite_evidence import read_suite

    first, second = b"a" * 32, b"b" * 32
    suite = read_suite(BytesIO((2).to_bytes(4, "big") + b"\0" + first + b"\1" + second))
    assert suite.collected == {first, second} and suite.skipped == {second}
    assert "aaa" not in repr(suite) and "bbb" not in repr(suite)
