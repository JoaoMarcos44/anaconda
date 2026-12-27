"""Preserve the actual conditional skips and typed paths of existing cases."""
import pytest

from tests.test_rsi import environment
from tests.test_rsi_collection_parity import _assert_decision
from tests.test_rsi_existing_suite_evidence import _cycle


@pytest.mark.parametrize("condition, body, accepted", [
    pytest.param("True, condition=changed", "assert not changed", False, id="new-keyword-skip"),
    pytest.param("False, condition=True", "assert False", True, id="existing-keyword-skip"),
    pytest.param("True, condition=False", "pass", True, id="inactive-keyword-condition"),
])
def test_keyword_condition_takes_precedence_over_positional_conditions(environment, condition, body, accepted):
    source = (f"@pytest.mark.skipif({condition}, reason='other platform')\n"
              f"def test_existing(): {body}\n"
              "def test_anchor(): pass\n")
    cycle, fake = _cycle(environment, source)
    _assert_decision(cycle, fake, accepted=accepted)


@pytest.mark.parametrize("dynamic_mask", [False, True], ids=["declared-skip", "fixture-skip"])
def test_a_fixture_cannot_disguise_its_skip_as_an_existing_skipif(environment, dynamic_mask):
    source = (
        "@pytest.fixture(autouse=True)\n"
        "def mask(request):\n"
        f"    if changed and {dynamic_mask!r} and request.node.name == 'test_existing':\n"
        "        request.node.add_marker(pytest.mark.skipif(True, reason='other platform'))\n"
        "        pytest.skip('other platform')\n"
        f"@pytest.mark.skipif(not changed or not {dynamic_mask!r}, reason='other platform')\n"
        "def test_existing(): assert False\n"
        "def test_anchor(): pass\n"
    )
    cycle, fake = _cycle(environment, source)
    _assert_decision(cycle, fake, accepted=not dynamic_mask)


@pytest.mark.parametrize("variant, accepted", [
    pytest.param("same", True, id="same-pure-path"),
    pytest.param("relative-change", False, id="different-file"),
    pytest.param("type-change", False, id="pure-to-concrete"),
])
def test_native_pure_path_fixture_preserves_file_and_type(environment, variant, accepted):
    source = (
        "from pathlib import Path, PurePath\n"
        "root = Path(__file__).resolve().parent.parent\n"
        f"target = root / ('calc.py' if changed and {variant == 'relative-change'!r} else 'nivel.json')\n"
        f"value = target if changed and {variant == 'type-change'!r} else PurePath(target)\n"
        "@pytest.fixture(params=[value], ids=['stable'])\n"
        "def file_path(request): return request.param\n"
        "def test_input(file_path): assert Path(file_path).is_file()\n"
    )
    cycle, fake = _cycle(environment, source)
    _assert_decision(cycle, fake, accepted=accepted)
