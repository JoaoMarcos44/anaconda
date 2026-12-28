"""A stable pytest node must not disguise a different test definition."""
import json
from pathlib import Path
from textwrap import indent

import pytest

from anaconda_harness import rsi
from tests.test_rsi import diff_level, environment
from tests.test_rsi_collection_parity import _assert_decision, _commit, _cycle
from tests.test_rsi_existing_suite_evidence import PRODUCTION_DIFF
from tests.test_rsi_subtest_identity import TARGETS, TEST_FILE, _decision, _run


COLLECTION_HOOK = """\
import json
from pathlib import Path

def pytest_collection_modifyitems(items):
    records = []
    for item in items:
        if hasattr(item, 'callspec') and 'value' in item.callspec.params:
            records.append({
                'nodeid': item.nodeid,
                'name': item.obj.__name__,
                'params': item.callspec.params,
                'line': item.obj.__code__.co_firstlineno,
            })
    Path('collection.json').write_text(json.dumps(records), encoding='utf-8')
"""

PRELUDE = """\
import inspect
import json
from pathlib import Path
import pytest
from calc import soma

changed = soma(1, 1) == 3
values = [pytest.param(1, id='one'), pytest.param(2, id='two')]

def remember(request):
    item = request.node
    # The invocation observer temporarily wraps item.obj. Check the running test itself.
    running = inspect.currentframe().f_back.f_code
    assert running is inspect.unwrap(item.obj).__code__
    record = {
        'nodeid': item.nodeid,
        'name': item.obj.__name__,
        'params': item.callspec.params,
        'line': running.co_firstlineno,
    }
    with Path('visited.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record) + '\\n')
"""


def _source(*, method, variant, proof):
    arguments = "self, value, request" if method else "value, request"
    expected = "value + 2" if proof else "value"
    if variant == "replacement":
        body = f"""\
if changed:
    @pytest.mark.parametrize('value', values)
    def test_amount({arguments}):
        remember(request)
        assert soma(value, 0) != {expected}
        assert value in (1, 2)
else:
    @pytest.mark.parametrize('value', values)
    def test_amount({arguments}):
        remember(request)
        assert soma(value, 0) == {expected}
"""
    else:
        parameters = "values[::-1] if changed else values" if variant == "order" else "values"
        expected = "value + 1" if proof else "value + int(changed)"
        body = f"""\
@pytest.mark.parametrize('value', {parameters})
def test_amount({arguments}):
    remember(request)
    assert soma(value, 0) == {expected}
"""
        if variant == "guard":
            body += """\
selected = test_amount
if changed:
    test_amount = selected
else:
    test_amount = selected
"""
    return PRELUDE + ("\nclass TestAmount:\n" + indent(body, "    ") if method else "\n" + body)


def _check_records(before, after, *, path, method, replacement, reordered):
    prefix = f"{path}::"
    case = "TestAmount::test_amount" if method else "test_amount"
    expected = {
        (f"{case}[one]", "test_amount", 1),
        (f"{case}[two]", "test_amount", 2),
    }
    for records in (before, after):
        assert len(records) == 2
        observed = set()
        for record in records:
            assert prefix in record["nodeid"]
            assert set(record["params"]) == {"value"}
            observed.add((record["nodeid"].split(prefix, 1)[1],
                          record["name"], record["params"]["value"]))
        assert observed == expected
        assert len({record["line"] for record in records}) == 1
    assert (before[0]["line"] != after[0]["line"]) is replacement
    assert [record["params"]["value"] for record in before] == [1, 2]
    assert [record["params"]["value"] for record in after] == ([2, 1] if reordered else [1, 2])


VARIANTS = [
    pytest.param(False, "replacement", id="replacement-function"),
    pytest.param(True, "replacement", id="replacement-method"),
    pytest.param(False, "guard", id="same-function-conditional-binding"),
    pytest.param(False, "order", id="same-function-reordered-parameters"),
]


@pytest.mark.parametrize("method, variant", VARIANTS)
def test_existing_suite_preserves_the_selected_definition(environment, monkeypatch, method, variant):
    repo, _, _ = environment
    source = _source(method=method, variant=variant, proof=False)
    _commit(repo, {"tests/conftest.py": COLLECTION_HOOK, "tests/test_base.py": source})
    observations = {}
    execute = rsi.execute

    def observe(command, cwd, timeout_s, **kwargs):
        result = execute(command, cwd, timeout_s, **kwargs)
        if kwargs.get("require_complete"):
            phase = "baseline" if kwargs.get("collect_suite") else "candidate"
            assert phase not in observations
            assert (Path(cwd) / "tests/test_base.py").read_text(encoding="utf-8") == source
            records = json.loads((Path(cwd) / "collection.json").read_text(encoding="utf-8"))
            observations[phase] = (result, records)
        return result

    monkeypatch.setattr(rsi, "execute", observe)
    cycle, fake = _cycle(environment, diff_level(complete=6, recall=0.85) + PRODUCTION_DIFF)
    assert set(observations) == {"baseline", "candidate"}
    baseline, old_records = observations["baseline"]
    candidate, new_records = observations["candidate"]
    assert (baseline.code, baseline.timed_out, candidate.code, candidate.timed_out) == (0, False, 0, False)
    assert baseline.suite is not None and candidate.suite is not None
    _check_records(old_records, new_records, path="tests/test_base.py", method=method,
                   replacement=variant == "replacement", reordered=variant == "order")
    _assert_decision(cycle, fake, accepted=variant != "replacement")


@pytest.mark.parametrize("method, variant", VARIANTS)
def test_red_green_compares_the_selected_definition(tmp_path, monkeypatch, method, variant):
    source = _source(method=method, variant=variant, proof=True)
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    (before / "calc.py").write_text("def soma(a, b):\n    return a + b\n", encoding="utf-8")
    (after / "calc.py").write_text("def soma(a, b):\n    return a + b + 1\n", encoding="utf-8")
    red = _run(before, rows=[], fixed=False, source=source)
    green = _run(after, rows=[], fixed=True, source=source)
    assert (before / TEST_FILE).read_text(encoding="utf-8") == source
    assert (after / TEST_FILE).read_text(encoding="utf-8") == source
    assert (red.code, red.timed_out, green.code, green.timed_out) == (1, False, 0, False), (red.output, green.output)
    assert "AssertionError" in red.output
    assert rsi._test_receipts(red, 1, TARGETS)
    assert rsi._test_receipts(green, 0, TARGETS)
    old_records = [json.loads(line) for line in (before / "visited.jsonl").read_text(encoding="utf-8").splitlines()]
    new_records = [json.loads(line) for line in (after / "visited.jsonl").read_text(encoding="utf-8").splitlines()]
    _check_records(old_records, new_records, path=TEST_FILE, method=method,
                   replacement=variant == "replacement", reordered=variant == "order")
    assert _decision(monkeypatch, red, green) == ([rsi.TEST_CASES_CHANGED] if variant == "replacement" else [])
    assert (red.cases != green.cases) is (variant == "replacement")
