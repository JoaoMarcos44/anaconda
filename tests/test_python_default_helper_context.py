"""Bounded Python excerpts retain a uniquely defined function used as a default."""

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import contract_source


PADDING = "".join(f"# unrelated warehouse inventory and delivery record {number}\n" for number in range(220))


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(("parameters", "called"), [
    ("worker=standby", "worker"),
    ("worker=standby, /", "worker"),
    ("*, worker=standby", "worker"),
    ("standby=standby", "standby"),
], ids=["positional", "positional-only", "keyword-only", "same-name"])
def test_bounded_slice_keeps_a_function_captured_as_a_default(asynchronous, parameters, called):
    prefix, wait = ("async def", "await ") if asynchronous else ("def", "")
    default = f"{prefix} standby():\n    return 47\n"
    target = f"{prefix} dispatch({parameters}):\n    return {wait}{called}()\n"
    source = default + PADDING + target
    budget = len((default + target).encode("utf-8"))

    rows, size, external = contract_source(source, "dispatch", budget)

    assert list(rows.values()) == (default + target).splitlines()
    assert size == budget
    assert "standby" in external


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("offset", [-1, 0], ids=["one-byte-short", "exact-fit"])
def test_default_definition_is_an_optional_whole_group_at_the_byte_boundary(newline, offset):
    default = "async def standby():\n    return 'ação'\n".replace("\n", newline)
    target = "async def dispatch(worker=standby):\n    return await worker()\n".replace("\n", newline)
    source = default + PADDING.replace("\n", newline) + target
    budget = len((default + target).encode("utf-8")) + offset

    rows, size, _ = contract_source(source, "dispatch", budget)

    expected = default + target if offset == 0 else target
    assert list(rows.values()) == expected.splitlines()
    assert size == len(expected.encode("utf-8")) <= budget


@pytest.mark.parametrize("prefix", [
    "async def standby():\n    return 47\nstandby = replacement\n",
    "from other import standby\nasync def standby():\n    return 47\n",
    "async def standby():\n    return 47\nasync def standby():\n    return 51\n",
    "from other import *\nasync def standby():\n    return 47\n",
    "@decorate\nasync def standby():\n    return 47\n",
    "if enabled:\n    async def standby():\n        return 47\n",
], ids=["rebound", "competing-import", "duplicate", "wildcard", "decorated", "conditional"])
def test_ambiguous_default_does_not_add_a_function_body(prefix):
    target = "async def dispatch(worker=standby):\n    return await worker()\n"
    rows, size, _ = contract_source(prefix + PADDING + target, "dispatch", 2048)

    assert list(rows.values()) == target.splitlines()
    assert size == len(target.encode("utf-8"))


def test_default_does_not_resolve_to_a_function_defined_after_the_target():
    target = "async def dispatch(worker=standby):\n    return await worker()\n"
    later = "async def standby():\n    return 47\n"
    rows, size, _ = contract_source(target + PADDING + later, "dispatch", 2048)

    assert list(rows.values()) == target.splitlines()
    assert size == len(target.encode("utf-8"))


@pytest.mark.parametrize(("parameters", "body"), [
    ("worker=standby", "return 9"),
    ("worker=standby", "return worker"),
    ("worker=standby", "return handler.worker()"),
    ("worker=standby", "worker = replacement\n    return worker()"),
    ("worker=standby", "def nested(worker): return worker()\n    return nested(other)"),
    ("worker=standby", "return [worker() for worker in others]"),
    ("worker=standby", "def change():\n        nonlocal worker\n        worker = other\n    change()\n    return worker()"),
    ("worker=standby, retry=other", "return worker(), retry()"),
], ids=["unused", "value", "attribute", "rebound", "nested", "comprehension", "nonlocal", "multiple"])
def test_unproven_or_multiple_default_calls_do_not_expand_the_excerpt(parameters, body):
    defaults = "def standby(): return 47\ndef other(): return 93\n"
    target = f"def dispatch({parameters}):\n    {body}\n"

    rows, size, _ = contract_source(defaults + PADDING + target, "dispatch", 2048)

    assert list(rows.values()) == target.splitlines()
    assert size == len(target.encode("utf-8"))


@pytest.mark.parametrize("parameters", [
    "required, /, worker=standby, unused=other",
    "required, worker=standby, /, *, another, unused=other",
    "required, *, unused=other, another, worker=standby",
])
def test_only_the_called_parameter_contributes_its_default_definition(parameters):
    default = "def standby(): return 47\n"
    target = f"def dispatch({parameters}):\n    return worker()\n"
    source = default + "def other(): return 93\n" + PADDING + target

    rows, size, _ = contract_source(source, "dispatch", 2048)

    assert list(rows.values()) == (default + target).splitlines()
    assert size == len((default + target).encode("utf-8"))


def test_an_existing_direct_helper_keeps_priority_when_only_one_helper_fits():
    default = "async def standby():\n    return 47\n"
    direct = "def normalize(value):\n    return value + 1\n"
    target = "async def dispatch(worker=standby):\n    return normalize(await worker())\n"
    budget = len((direct + target).encode("utf-8"))

    rows, size, _ = contract_source(default + direct + PADDING + target, "dispatch", budget)

    assert list(rows.values()) == (direct + target).splitlines()
    assert size == budget


@pytest.mark.parametrize("budget", [5400, 32000], ids=["bounded", "larger"])
def test_conversation_keeps_the_local_default_without_following_a_shadowed_import(tmp_path, budget):
    path, remote, catalog = "warehouse/dispatch.py", "warehouse/network.py", "warehouse/catalog.py"
    source = ("from .network import fetch as worker\n"
              "async def standby():\n    return 47\n"
              "async def dispatch(worker=standby):\n    return await worker()\n" + PADDING)
    files = {
        path: source,
        remote: "from .catalog import retrieve\nasync def fetch():\n    return await retrieve()\n" + PADDING,
        catalog: "async def retrieve():\n    return 93\n" + PADDING,
    }
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Warehouse local default")
    scope = GitScope(repo, ".", tmp_path / "profile")
    question = "Qual valor volta de `dispatch()` em `warehouse/dispatch.py` ao executar `await dispatch()`?"

    preview = Conversation().preview(question, ChatSettings(budget=budget), scope)

    assert len(source.encode("utf-8")) > 5400
    assert preview.prompt_bytes <= budget
    selected = dict(preview.lines_by_path)
    assert set(selected) == {path}
    assert selected[path] is not None
    assert {2, 3, 4, 5}.issubset(selected[path])
    assert 1 not in selected[path]

    if budget == 5400:
        exact = Conversation().preview(question, ChatSettings(budget=preview.prompt_bytes), scope)
        reduced = Conversation().preview(question, ChatSettings(budget=preview.prompt_bytes - 1), scope)
        assert exact.lines_by_path == preview.lines_by_path
        assert exact.prompt_bytes <= preview.prompt_bytes
        assert reduced.prompt_bytes <= preview.prompt_bytes - 1
        reduced_rows = dict(reduced.lines_by_path)
        assert set(reduced_rows) == {path}
        assert reduced_rows[path] is not None
        assert {4, 5}.issubset(reduced_rows[path])
        assert {1, 2, 3}.isdisjoint(reduced_rows[path])
