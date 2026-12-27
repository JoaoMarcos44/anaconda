"""Keep the syntax and proof of a returned call through a multiline import."""
import pytest

from anaconda_harness import cross_file, envelope
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.source_layout import lean_rows
from tests.test_python_return_dependency import APP, COST, TAX, COST_SOURCE, TAX_SOURCE, PADDING, project, context


GROUP = "from .cost import (\n    unrelated,\n    calc as total,\n)\n"
CALL = "def checkout():\n    return total()\n"


@pytest.mark.parametrize("awaited", [False, True])
@pytest.mark.parametrize("header", [
    GROUP,
    "from .cost import (\n    calc as total,\n    unrelated,\n)\n",
    "from .cost import (\n    calc as total,\n)\n",
])
def test_import_closing_line_and_complete_chain_fit_and_shrink_together(tmp_path, header, awaited):
    def transform(text):
        return text.replace("def ", "async def ").replace("return ", "return await ") if awaited else text

    app = header + transform(CALL)
    cost = transform(COST_SOURCE) + "unrelated = 12\n"
    tax = TAX_SOURCE.replace("def ", "async def ") if awaited else TAX_SOURCE
    scope = project(tmp_path, app=app, cost=cost, tax=tax)
    selected = context(scope)
    assert selected.paths == (APP, COST, TAX)
    assert "return 17" in selected.text and "unrelated = 12" not in selected.text
    block = envelope.blocks(selected.text, selected.paths)[APP]
    assert block.rows[header.count("\n")] == ")"
    assert block.rows[1] == "from .cost import ("
    assert "    calc as total," in block.rows.values()
    assert tuple(block.rows) == dict(selected.lines_by_path)[APP]
    assert context(scope, selected.size_bytes).text == selected.text
    smaller = context(scope, selected.size_bytes - 1)
    assert smaller.paths == (APP, COST) and _within_confirmed(smaller, selected)
    assert "return 17" not in smaller.text
    assert envelope.blocks(smaller.text, smaller.paths)[APP].rows == block.rows


def test_grouped_caller_chain_stays_minimal_with_a_large_budget(tmp_path):
    app = GROUP + CALL
    scope = project(tmp_path, app=app, cost=COST_SOURCE + "unrelated = 12\n")
    selected = context(scope, 32000)

    assert selected.paths == (APP, COST, TAX)
    assert dict(selected.lines_by_path) == {APP: (1, 2, 3, 4, 5, 6), COST: (1, 2, 3), TAX: (1, 2)}
    assert envelope.blocks(selected.text, selected.paths)[APP].rows == dict(enumerate(app.splitlines(), 1))
    assert "return 17" in selected.text and "unrelated = 12" not in selected.text
    assert "unrelated padding" not in selected.text and selected.size_bytes <= 32000


def test_parameter_shadowing_a_grouped_alias_removes_the_group(tmp_path):
    app = GROUP + "async def checkout(total):\n    return await total()\n"
    cost = COST_SOURCE.replace("def ", "async def ").replace("return ", "return await ")
    tax = TAX_SOURCE.replace("def ", "async def ")
    selected = context(project(tmp_path, app=app, cost=cost, tax=tax))

    assert selected.paths == (APP,)
    assert dict(selected.lines_by_path) == {APP: (5, 6)}
    assert "return await total()" in selected.text
    assert "from .cost import" not in selected.text and "return 17" not in selected.text


def test_unaliased_group_is_restored_in_the_single_file_fallback(tmp_path):
    app = "from .cost import (\n    calc,\n)\nasync def checkout():\n    return await calc()\n"
    selected = context(project(tmp_path, app=app, cost="async def calc():\n    return 17\n"))

    assert selected.paths == (APP, COST)
    assert dict(selected.lines_by_path) == {APP: (4, 5), COST: (1, 2)}
    assert "from .cost import" not in selected.text
    fallback = selected.fallback_context
    assert fallback and fallback.paths == (APP,)
    assert dict(fallback.lines_by_path) == {APP: (1, 2, 3, 4, 5)}
    assert _within_confirmed(fallback, selected)


def test_a_second_module_in_the_first_batch_never_spends_an_extra_read(tmp_path, monkeypatch):
    app = "from .imported import optional\n" + GROUP + CALL
    scope = project(tmp_path, app=app, extra={"shop/imported.py": "optional = 88\n" + PADDING})
    seen = []
    read = cross_file.read_inventory

    def track(index, paths, **kwargs):
        seen.extend(paths)
        return read(index, paths, **kwargs)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    result = context(scope)
    assert set(seen) == {COST, "shop/imported.py"}
    assert TAX not in result.paths and "return 17" not in result.text


@pytest.mark.parametrize("source,expected", [
    (GROUP + CALL, {1, 2, 3, 4, 5, 6}),
    (GROUP + "value = 3\n", {5}),
    ("from .cost import (\n    calc,\n)\nvalue = calc()\n", {1, 2, 3, 4}),
    ("from .cost import (\n    calc,\n)\nvalue = (1 +\n         2\n)\n", {4, 5}),
])
def test_import_closing_delimiters_only_survive_with_their_binding(source, expected):
    rows = dict(enumerate(source.splitlines(), 1))
    assert lean_rows(APP, source, rows) == {n: rows[n] for n in expected}


@pytest.mark.parametrize("sibling,query,keep", [
    ("", "What does checkout() return?", False),
    ("", "Does checkout() use unrelated?", True),
    ("def other(): return unrelated\n", "What does checkout() return?", True),
])
def test_comment_alone_does_not_count_as_a_reference(tmp_path, sibling, query, keep):
    from tests.test_cross_file_r5 import _revision, _collect

    revision = _revision(tmp_path, {
        APP: GROUP + CALL + "# unrelated comment\n" + sibling,
        COST: COST_SOURCE + "unrelated = 12\n",
        TAX: TAX_SOURCE,
        "shop/__init__.py": "",
    })
    deps, _ = _collect(revision, APP, "checkout", query)
    assert len(deps) == 1
    assert ("unrelated = 12" in dict(deps[0].rows).values()) is keep
    assert bool(deps[0].expanded) is not keep
