"""Keep the proven origin of a direct return through a root Python module."""
import pytest

from anaconda_harness import conversation, rsi_example
from anaconda_harness.chat_prompt import Prompt, _within_confirmed
from anaconda_harness.conversation import GitScope
from anaconda_harness.experiment_data import fixture_repository
from tests.test_ab_context import ab as ab_contexto


PADDING = "# unrelated padding\n" * 80


def project(tmp_path, *, root="", module="fees", symbol="charge", entry="checkout", caller=None, extra=None):
    target = f"{root}order.py"
    dependency = f"{root}{module}.py"
    if caller is None:
        caller = f"from {module} import {symbol}\ndef {entry}(value):\n    return {symbol}(value)\n"
    files = {
        target: caller + PADDING,
        dependency: f"def {symbol}(value):\n    return value * 0.9\n",
        **(extra or {}),
    }
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Absolute import provenance")
    return GitScope(repo, ".", tmp_path / "profile"), target, dependency


def context(scope, target, entry="checkout", budget=5400):
    question = f"Explique {entry}() em `{target}`."
    return conversation._build_context(scope.revision(), budget, conversation._question_target(question),
                                       question=question)


def test_rsi_example_reaches_its_original_five_line_oracle(tmp_path):
    folder = tmp_path / "example"
    rsi_example.create_example(folder)
    case, = ab_contexto.load_cases(folder)

    assert case.essential == {("calculo.py", 1), ("calculo.py", 4), ("calculo.py", 5),
                              ("desconto.py", 1), ("desconto.py", 2)}
    assert case.relevant == case.essential
    selected = ab_contexto.select_anaconda(case, 5400, tmp_path / "measurement")
    result = ab_contexto.calculate_metrics(selected, case, lambda _: 0)

    assert selected.lines == case.essential
    assert result["recall_essenciais"] == result["precisao_relevantes"] == 1
    assert result["completo"] and result["bytes_prompt"] <= 5400


@pytest.mark.parametrize("budget", [5400, 32000])
def test_parameter_shadowing_in_the_historical_probe_does_not_assert_a_false_origin(
        tmp_path, monkeypatch, budget):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from benchmarks.medir_contexto_python import cases

    sample, = (case for case in cases() if case.id == "export-3")
    assert sample.essential == {("shop/app.py", 1), ("shop/app.py", 2)}
    selected = ab_contexto.select_anaconda(sample, budget, tmp_path / "measurement")
    assert selected.lines == {("shop/app.py", 2)}
    assert "def checkout(price): return price()" in selected.text
    assert "from shop import price" not in selected.text and "return 17" not in selected.text
    metrics = ab_contexto.calculate_metrics(selected, sample, lambda _: 0)
    assert not metrics["completo"] and metrics["recall_essenciais"] == 0.5
    assert metrics["precisao_relevantes"] == 1.0 and metrics["bytes_prompt"] <= budget


@pytest.mark.parametrize("root,module,symbol,entry", [
    ("", "fees", "charge", "checkout"),
    ("src/", "discounts", "apply_rate", "settle"),
])
def test_root_module_keeps_the_call_origin_and_its_definition(tmp_path, root, module, symbol, entry):
    scope, target, dependency = project(tmp_path, root=root, module=module, symbol=symbol, entry=entry)
    result = context(scope, target, entry)

    assert result.lines_by_path == ((target, (1, 2, 3)), (dependency, (1, 2)))
    assert f"from {module} import {symbol}" in result.text
    assert f"return {symbol}(value)" in result.text
    assert "return value * 0.9" in result.text


@pytest.mark.parametrize("root", ["", "src/"])
def test_aliased_import_keeps_its_existing_binding(tmp_path, root):
    caller = "from rates import calculate as amount\ndef checkout(value):\n    return amount(value)\n"
    scope, target, dependency = project(tmp_path, root=root, module="rates", symbol="calculate", caller=caller)
    result = context(scope, target)

    assert result.lines_by_path == ((target, (1, 2, 3)), (dependency, (1, 2)))
    assert "from rates import calculate as amount" in result.text


@pytest.mark.parametrize("module", ["fees", "preços"])
def test_awaited_root_import_keeps_only_the_used_binding(tmp_path, module):
    caller = (f"from {module} import (\n    charge,\n    unrelated,\n)\n"
              "async def checkout(value):\n    return await charge(value)\n")
    source = "async def charge(value):\n    return value * 0.9\n\nunrelated = 1\n"
    scope, target, dependency = project(tmp_path, module=module, caller=caller, extra={f"{module}.py": source})
    result = context(scope, target)

    assert result.lines_by_path == ((target, (1, 2, 4, 5, 6)), (dependency, (1, 2)))
    assert f"from {module} import (" in result.text and "unrelated" not in result.text
    assert result.fallback_context and _within_confirmed(result.fallback_context, result)


@pytest.mark.parametrize("definition", [
    "def charge(value):\n    return value\n",
    "async def charge(value):\n    yield value\n",
    "@decorate\nasync def charge(value):\n    return value\n",
])
def test_unproved_awaited_target_does_not_gain_origin(tmp_path, definition):
    caller = "from fees import charge\nasync def checkout(value):\n    return await charge(value)\n"
    scope, target, dependency = project(tmp_path, caller=caller, extra={"fees.py": definition})
    result = context(scope, target)

    assert dependency not in result.paths or 1 not in dict(result.lines_by_path)[target]


@pytest.mark.parametrize("caller", [
    "from fees import charge\ndef checkout(charge):\n    return charge(1)\n",
    "from fees import charge\ndef checkout(value):\n    charge = lambda item: 7\n    return charge(value)\n",
    "from fees import charge\ncharge = lambda value: 7\ndef checkout(value):\n    return charge(value)\n",
])
def test_shadowed_import_never_adds_the_homonymous_definition(tmp_path, caller):
    scope, target, dependency = project(tmp_path, caller=caller)
    result = context(scope, target)

    assert result.paths == (target,)
    assert dependency not in result.paths and "return value * 0.9" not in result.text


def test_unrelated_homonym_cannot_replace_the_imported_function(tmp_path):
    scope, target, dependency = project(
        tmp_path, extra={"other.py": "def charge(value):\n    return 999\n"})
    result = context(scope, target)

    assert result.lines_by_path == ((target, (1, 2, 3)), (dependency, (1, 2)))
    assert "other.py" not in result.paths and "return 999" not in result.text


@pytest.mark.parametrize("collision", ["src/fees.py", "fees/__init__.py"])
def test_ambiguous_root_module_never_claims_either_definition(tmp_path, collision):
    scope, target, dependency = project(
        tmp_path, extra={collision: "def charge(value):\n    return 999\n"})
    result = context(scope, target)

    assert result.paths == (target,)
    assert dependency not in result.paths and collision not in result.paths
    assert "from fees import charge" in result.text
    assert "return value * 0.9" not in result.text and "return 999" not in result.text


def test_relative_import_keeps_its_existing_compact_selection(tmp_path):
    caller = "from .fees import charge\ndef checkout(value):\n    return charge(value)\n"
    scope, target, dependency = project(tmp_path, root="shop/", caller=caller)
    result = context(scope, target)

    assert result.lines_by_path == ((target, (2, 3)), (dependency, (1, 2)))
    assert result.restorable == ((target, (1,)),)
    assert "from .fees import charge" not in result.text


@pytest.mark.parametrize("body,expected", [
    ("    answer = charge(value)\n    return answer\n", (2, 3, 4)),
    ("    return charge(value) + 1\n", (2, 3)),
])
def test_indirect_return_keeps_its_existing_compact_selection(tmp_path, body, expected):
    caller = "from fees import charge\ndef checkout(value):\n" + body
    scope, target, dependency = project(tmp_path, caller=caller)
    result = context(scope, target)

    assert result.lines_by_path == ((target, expected), (dependency, (1, 2)))
    assert result.restorable == ((target, (1,)),)
    assert "from fees import charge" not in result.text


def test_origin_is_optional_at_the_byte_boundary_and_fallbacks_stay_confirmed(tmp_path):
    scope, target, dependency = project(tmp_path)
    full = context(scope, target)
    assert full.lines_by_path == ((target, (1, 2, 3)), (dependency, (1, 2)))
    assert context(scope, target, budget=full.size_bytes).text == full.text

    compact = full.fallback_context
    assert compact and compact.lines_by_path == ((target, (2, 3)), (dependency, (1, 2)))
    assert compact.restorable == ((target, (1,)),)
    assert _within_confirmed(compact, full)
    smaller = context(scope, target, budget=full.size_bytes - 1)
    assert smaller.text == compact.text and smaller.size_bytes <= full.size_bytes - 1

    target_only = compact.fallback_context
    assert target_only and target_only.paths == (target,)
    assert dict(target_only.lines_by_path)[target] == (1, 2, 3)
    assert _within_confirmed(target_only, full)
    for fallback in (compact, target_only):
        prompt = Prompt("system", full, [{"role": "user", "content": "question"}])
        limit = prompt.size() - full.size_bytes + fallback.size_bytes
        assert prompt.fit_history([], limit) <= limit
        assert prompt.sources is fallback and _within_confirmed(prompt.sources, full)


def test_file_scope_never_adds_the_sibling_definition(tmp_path):
    scope, target, dependency = project(tmp_path)
    scoped = GitScope(scope.location, target, scope.profile)
    result = context(scoped, target)

    assert result.paths == (target,) and dependency not in result.paths
    assert "from fees import charge" in result.text
