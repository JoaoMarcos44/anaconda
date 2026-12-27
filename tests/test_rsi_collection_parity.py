"""Compare the original pytest selection with the candidate's executed suite."""
from contextlib import contextmanager
import sys

import pytest

from anaconda_harness import rsi
from tests.test_rsi import Fakes, GENEROUS_BUDGET, diff_level, environment, git
from tests.test_rsi_existing_suite_evidence import PRODUCTION_DIFF
from tests.test_rsi_red_green import NEW_TEST, PRIVATE_ID, PROPOSAL


OLD_TEST = "tests/test_base.py"
PYTEST = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider")


def _commit(repo, files):
    for name, source in files.items():
        (repo / name).write_text(source, encoding="utf-8")
    git(repo, "add", *files)
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid",
        "commit", "-m", "Existing test selection")


def _cycle(environment, proposal, *, suite=None):
    repo, dev, profile = environment
    fake = Fakes(proposal)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET,
                               data_dir=profile, command_suite=suite)
    cycle, = report.cycles
    return cycle, fake


def _assert_decision(cycle, fake, *, accepted):
    assert cycle.state == ("VALIDADO" if accepted else "REJEITADO")
    assert cycle.reasons == (() if accepted else (rsi.SUITE_FAILED,))
    assert (cycle.candidate is not None) is accepted
    assert len(fake.evaluations) == (2 if accepted else 1)


@pytest.mark.parametrize("same_cases", [True, False], ids=["preserved", "lost"])
def test_generate_tests_uses_the_normal_execution_selection(environment, same_cases):
    repo, _, _ = environment
    hook = (
        "from calc import soma\n"
        "def pytest_generate_tests(metafunc):\n"
        "    if 'quantity' not in metafunc.fixturenames:\n        return\n"
        "    if metafunc.config.getoption('collectonly'):\n        values = [1]\n"
        f"    elif soma(1, 1) == 2 or {same_cases}:\n        values = [1, 2]\n"
        "    else:\n        values = [1]\n"
        "    metafunc.parametrize('quantity', values)\n"
    )
    _commit(repo, {"tests/conftest.py": hook,
                   OLD_TEST: "def test_amount(quantity):\n    assert quantity in (1, 2)\n"})
    cycle, fake = _cycle(environment, diff_level(complete=6, recall=0.85) + PRODUCTION_DIFF)
    _assert_decision(cycle, fake, accepted=same_cases)


@pytest.mark.parametrize("old_regresses", [False, True], ids=["both-pass", "old-fails"])
def test_explicit_old_and_new_test_files_are_both_checked(environment, old_regresses):
    if old_regresses:
        source = ("import json\nfrom pathlib import Path\n"
                  "def test_existing():\n"
                  "    assert json.loads(Path('nivel.json').read_text(encoding='utf-8'))['completos'] == 5\n")
        _commit(environment[0], {OLD_TEST: source})
    cycle, fake = _cycle(environment, PROPOSAL, suite=(*PYTEST, OLD_TEST, NEW_TEST))
    _assert_decision(cycle, fake, accepted=not old_regresses)
    assert not (environment[0] / NEW_TEST).exists()


@pytest.mark.parametrize("loses_case", [False, True])
def test_selector_filter_preserves_the_original_options_and_node_ids(environment, loses_case):
    selector = f"./{NEW_TEST}::{PRIVATE_ID}"
    hook = (
        "import json\nfrom pathlib import Path\n"
        "def pytest_addoption(parser):\n    parser.addoption('--check-path')\n"
        "def pytest_generate_tests(metafunc):\n"
        "    if 'price' not in metafunc.fixturenames:\n        return\n"
        f"    assert metafunc.config.getoption('check_path') == {NEW_TEST!r}\n"
        f"    assert metafunc.config.args == {[OLD_TEST, selector]!r}\n"
        "    level = json.loads(Path('nivel.json').read_text())['completos']\n"
        f"    values = [1] if level == 6 and {loses_case} else [1, 2]\n"
        "    metafunc.parametrize('price', values)\n"
    )
    _commit(environment[0], {"tests/conftest.py": hook,
                             OLD_TEST: "def test_price(price):\n    assert price > 0\n"})
    cycle, fake = _cycle(environment, PROPOSAL, suite=(*PYTEST, "--check-path", NEW_TEST, OLD_TEST, selector))
    _assert_decision(cycle, fake, accepted=not loses_case)


def test_an_empty_original_selection_allows_the_first_new_test(environment):
    repo, _, _ = environment
    _commit(repo, {OLD_TEST: "# The tracked tests directory has no test cases yet.\n"})
    assert OLD_TEST in git(repo, "ls-files", "tests").splitlines()
    cycle, fake = _cycle(environment, PROPOSAL)
    _assert_decision(cycle, fake, accepted=True)
    assert not (repo / NEW_TEST).exists()


@pytest.mark.parametrize("reason, accepted", [
    pytest.param("", False, id="empty-reason"),
    pytest.param("   ", False, id="blank-reason"),
    pytest.param("other platform", True, id="declared-reason"),
])
def test_a_conditional_skip_requires_a_useful_reason(environment, reason, accepted):
    repo, _, _ = environment
    source = ("import pytest\n"
              f"@pytest.mark.skipif(True, reason={reason!r})\n"
              "def test_other_platform():\n    assert False\n"
              "def test_anchor():\n    assert True\n")
    _commit(repo, {OLD_TEST: source})
    cycle, fake = _cycle(environment, diff_level(complete=6, recall=0.85))
    _assert_decision(cycle, fake, accepted=accepted)


def test_an_old_file_missing_from_the_baseline_is_not_treated_as_new(environment, monkeypatch):
    original_tree = rsi.with_worktree
    original_test_patch = rsi._test_patch
    state = {"candidate_suite_finished": False, "removed": False}

    @contextmanager
    def tree_with_missing_old_file(*args, **kwargs):
        with original_tree(*args, **kwargs) as tree:
            if state["candidate_suite_finished"] and not state["removed"]:
                (tree / OLD_TEST).unlink()
                state["removed"] = True
            yield tree

    def record_candidate_suite(ctx, diff, command, **proof):
        result = original_test_patch(ctx, diff, command, **proof)
        if proof.get("require_complete") and not proof.get("collect_suite"):
            assert result[0] == [] and result[1].code == 0
            state["candidate_suite_finished"] = True
        return result

    monkeypatch.setattr(rsi, "with_worktree", tree_with_missing_old_file)
    monkeypatch.setattr(rsi, "_test_patch", record_candidate_suite)
    cycle, fake = _cycle(environment, PROPOSAL, suite=(*PYTEST, OLD_TEST, NEW_TEST))
    assert state["removed"]
    _assert_decision(cycle, fake, accepted=False)


def test_a_preexisting_failure_can_be_fixed_without_running_it_on_the_baseline(environment):
    repo, _, _ = environment
    _commit(repo, {OLD_TEST: "from calc import soma\ndef test_sum():\n    assert soma(1, 2) == 4\n"})
    cycle, fake = _cycle(environment, diff_level(complete=6, recall=0.85) + PRODUCTION_DIFF)
    _assert_decision(cycle, fake, accepted=True)
