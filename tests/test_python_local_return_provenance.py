"""A direct caller can retain its proven import when a local callable affects the result."""
import pytest

from anaconda_harness import conversation, cross_file
from anaconda_harness.chat_prompt import Prompt, _within_confirmed
from tests.test_python_return_dependency import APP, COST, TAX, project


QUESTION = f"Explique report() em `{APP}`."


def sources(asynchronous, kind):
    prefix, wait = ("async def", "await ") if asynchronous else ("def", "")
    app = f"from .cost import score\n{prefix} report():\n    return {wait}score()\n"
    leaf = f"{prefix} resolve():\n    return 97\n"
    if kind == "default":
        middle = (f"from .tax import resolve\n{prefix} offline():\n    return 71\n"
                  f"{prefix} score(resolve=offline):\n    return {wait}resolve()\n")
    else:
        middle = (f"from .tax import resolve\n{prefix} score():\n"
                  f"    {prefix} resolve():\n        return 73\n    return {wait}resolve()\n")
    return app, middle, leaf


def context(scope, budget=6000):
    return conversation._build_context(scope.revision(), budget, conversation._question_target(QUESTION),
                                       question=QUESTION)


@pytest.mark.parametrize("budget", [5400, 32000], ids=["bounded", "larger"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("kind", ["default", "nested"])
def test_local_return_keeps_proven_caller_origin_and_the_earlier_fallback(
        tmp_path, monkeypatch, budget, asynchronous, kind):
    app, middle, leaf = sources(asynchronous, kind)
    scope = project(tmp_path, app=app, cost=middle, tax=leaf)
    read = cross_file.read_inventory

    def track(index, paths, **options):
        assert TAX not in paths
        return read(index, paths, **options)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    full = context(scope, budget)

    assert full.paths == (APP, COST)
    assert dict(full.lines_by_path) == {APP: (1, 2, 3), COST: (2, 3, 4, 5)}
    assert "from .cost import score" in full.text
    assert "from .tax import resolve" not in full.text and "return 97" not in full.text
    assert ("return 71" if kind == "default" else "return 73") in full.text
    assert full.size_bytes <= budget

    fallback = full.fallback_context
    assert fallback and fallback.paths == (APP, COST)
    assert dict(fallback.lines_by_path) == {APP: (2, 3), COST: (2, 3, 4, 5)}
    assert _within_confirmed(fallback, full)
    assert context(scope, full.size_bytes).text == full.text
    smaller = context(scope, full.size_bytes - 1)
    assert smaller.paths == (APP, COST)
    assert dict(smaller.lines_by_path) == {APP: (2, 3), COST: (2, 3, 4, 5)}
    assert smaller.size_bytes <= full.size_bytes - 1


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("case", ["unused-default", "overridden-default", "indirect-return"])
def test_unproven_or_irrelevant_local_helper_does_not_add_caller_import(tmp_path, asynchronous, case):
    app, middle, leaf = sources(asynchronous, "default")
    prefix, wait = ("async def", "await ") if asynchronous else ("def", "")
    if case == "unused-default":
        middle = middle.replace(f"return {wait}resolve()", "return 13")
    elif case == "overridden-default":
        app = ("from .cost import score\n"
               f"{prefix} report(override):\n    return {wait}score(resolve=override)\n")
    else:
        app = ("from .cost import score\n"
               f"{prefix} report():\n    answer = {wait}score()\n    return answer\n")

    result = context(project(tmp_path, app=app, cost=middle, tax=leaf))

    assert result.paths == (APP, COST)
    assert 1 not in dict(result.lines_by_path)[APP]
    assert 1 not in dict(result.lines_by_path)[COST]
    assert TAX not in result.paths and "return 97" not in result.text


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_shadowed_caller_does_not_gain_provenance_or_a_dependency(tmp_path, asynchronous):
    _, middle, leaf = sources(asynchronous, "default")
    prefix, wait = ("async def", "await ") if asynchronous else ("def", "")
    app = f"from .cost import score\n{prefix} report(score):\n    return {wait}score()\n"
    result = context(project(tmp_path, app=app, cost=middle, tax=leaf))

    assert result.paths == (APP,)
    assert dict(result.lines_by_path) == {APP: (2, 3)}
    assert "from .cost import score" not in result.text and "return 97" not in result.text


@pytest.mark.parametrize("kind", ["default", "nested"])
def test_local_calls_need_no_external_homonym_to_keep_the_import(tmp_path, kind):
    app, middle, leaf = sources(False, kind)
    result = context(project(tmp_path, app=app, cost=middle.partition("\n")[2], tax=leaf))
    assert dict(result.lines_by_path) == {APP: (1, 2, 3), COST: (1, 2, 3, 4)}
    assert "from .cost import score" in result.text and "return 97" not in result.text


@pytest.mark.parametrize("change", [
    "required", "decorated", "overwritten", "generator", "multiple-returns", "wrong-await",
])
def test_unproven_bindings_do_not_enlarge_the_caller(tmp_path, change):
    app, middle, leaf = sources(True, "default")
    if change == "required":
        middle = middle.replace("offline():", "offline(value):")
    elif change == "decorated":
        middle = middle.replace("async def offline", "@wrap\nasync def offline")
    elif change == "overwritten":
        middle = middle.replace("async def score", "offline = another\nasync def score")
    elif change == "generator":
        middle = middle.replace("return 71", "yield 71")
    elif change == "multiple-returns":
        middle = middle.replace("    return await", "    if unknown: return 9\n    return await")
    else:
        middle = middle.replace("return await resolve()", "return resolve()")
    result = context(project(tmp_path, app=app, cost=middle, tax=leaf))
    assert TAX not in result.paths and "return 97" not in result.text
    if COST in result.paths:
        assert 1 not in dict(result.lines_by_path)[APP]
    else:
        assert result.paths == (APP,) and 1 in dict(result.lines_by_path)[APP]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("kind", ["default", "nested"])
def test_grouped_import_fallbacks_stay_within_the_original_confirmation(tmp_path, asynchronous, kind):
    _, middle, leaf = sources(asynchronous, kind)
    prefix, wait = ("async def", "await ") if asynchronous else ("def", "")
    app = ("from .cost import (\n    unrelated,\n    score,\n)\n"
           f"{prefix} report():\n    return {wait}score()\n")
    scope = project(tmp_path, app=app, cost=middle + "unrelated = 12\n", tax=leaf)

    full = context(scope)
    assert full.paths == (APP, COST)
    assert dict(full.lines_by_path) == {APP: (1, 3, 4, 5, 6), COST: (2, 3, 4, 5)}
    assert full.restorable == ((APP, (2,)),)
    assert "    unrelated," not in full.text and "unrelated = 12" not in full.text
    assert full.size_bytes <= 6000

    larger = context(scope, 32000)
    assert larger.lines_by_path == full.lines_by_path and larger.text == full.text

    fallbacks = []
    previous = full
    while fallback := previous.fallback_context:
        assert fallback.size_bytes < previous.size_bytes <= 6000
        assert _within_confirmed(fallback, full)
        fallbacks.append(fallback)
        previous = fallback

    assert fallbacks[0].paths == (APP, COST)
    assert fallbacks[-1].paths == (APP,) and 2 in dict(fallbacks[-1].lines_by_path)[APP]
    for fallback in fallbacks:
        prompt = Prompt("system", full, [{"role": "user", "content": "question"}])
        limit = prompt.size() - full.size_bytes + fallback.size_bytes
        assert prompt.fit_history([], limit) <= limit
        assert prompt.sources is fallback and _within_confirmed(prompt.sources, full)


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_grouped_aliased_import_keeps_its_existing_selection(tmp_path, asynchronous):
    _, middle, leaf = sources(asynchronous, "default")
    prefix, wait = ("async def", "await ") if asynchronous else ("def", "")
    app = ("from .cost import (\n    unrelated,\n    score as total,\n)\n"
           f"{prefix} report():\n    return {wait}total()\n")
    scope = project(tmp_path, app=app, cost=middle + "unrelated = 12\n", tax=leaf)

    full = context(scope)
    assert full.paths == (APP, COST)
    assert dict(full.lines_by_path) == {APP: (1, 2, 3, 4, 5, 6), COST: (2, 3, 4, 5)}
    assert "    unrelated," in full.text and "    score as total," in full.text
    assert "unrelated = 12" not in full.text
    larger = context(scope, 32000)
    assert larger.lines_by_path == full.lines_by_path and larger.text == full.text

    fallback = full.fallback_context
    assert fallback and fallback.size_bytes < full.size_bytes <= 6000
    assert fallback.paths == (APP,) and dict(fallback.lines_by_path)[APP] == (1, 2, 3, 4, 5, 6)
    assert _within_confirmed(fallback, full)


@pytest.mark.parametrize("kind", ["nested", "default"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_layout_blank_does_not_hide_the_called_helper_but_literal_blank_is_retained(
        tmp_path, kind, asynchronous):
    app, middle, leaf = sources(asynchronous, kind)
    indent, value = ("        ", "73") if kind == "nested" else ("    ", "71")
    middle = middle.replace(indent + "return " + value, '\n' + indent + 'return """cost\n\nnet"""')
    result = context(project(tmp_path, app=app, cost=middle, tax=leaf))
    assert result.paths == (APP, COST)
    assert dict(result.lines_by_path)[APP] == (1, 2, 3)
    assert "return 97" not in result.text and "from .tax import" not in result.text
    start = next(n for n, line in enumerate(middle.splitlines(), 1) if '"""cost' in line)
    lines = set(dict(result.lines_by_path)[COST])
    assert start - 1 not in lines and {start, start + 1, start + 2} <= lines


@pytest.mark.parametrize("mutation", [
    "score.__defaults__ = (other,)",
    "score.__kwdefaults__['resolve'] = other",
    "offline.__code__ = other.__code__",
    "del score.__defaults__",
])
def test_replaced_callable_state_does_not_prove_the_original_default(tmp_path, mutation):
    app, middle, leaf = sources(False, "default")
    if "__kwdefaults__" in mutation:
        middle = middle.replace("score(resolve=", "score(*, resolve=")
    middle += "def other():\n    return 88\n" + mutation + "\n"
    result = context(project(tmp_path, app=app, cost=middle, tax=leaf))
    assert result.paths == (APP, COST)
    assert "from .cost import score" not in result.text
    assert "from .tax import resolve" not in result.text and "return 97" not in result.text
