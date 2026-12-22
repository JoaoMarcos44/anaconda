import asyncio
import math
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress

from anaconda_harness.slicing import slice_text


def _function(source):
    namespace = {}
    exec(source, namespace)
    return namespace["f"]


def _data_sources(source, line):
    result = slice_text(source, line)
    nodes = {node["id"]: node["line"] for node in result["graph"]["nodes"]}
    sources = {nodes[edge["from"]] for edge in result["graph"]["edges"]
               if edge["kind"] == "data" and nodes[edge["to"]] == line}
    return sources, {row["line"] for row in result["lines"]}


def test_suppressed_explicit_raise_keeps_actual_value_definition():
    source = ("def f(cm):\n    x = 0\n    with cm:\n        x = 1\n"
              "        raise ValueError()\n    return x\n")
    assert _function(source)(suppress(ValueError)) == 1
    sources, lines = _data_sources(source, 6)
    assert 4 in sources and 4 in lines


def test_suppressed_call_and_normal_continuation_keep_both_values():
    source = ("def f(cm, text):\n    x = 0\n    with cm:\n        x = 1\n        int(text)\n"
              "        x = 2\n    return x\n")
    f = _function(source)
    assert f(suppress(ValueError), "bad") == 1
    assert f(suppress(ValueError), "2") == 2
    sources, lines = _data_sources(source, 7)
    assert {4, 6} <= sources and {4, 6} <= lines


def test_async_context_suppresses_exception_before_continuation():
    @asynccontextmanager
    async def manager():
        try:
            yield
        except ValueError:
            pass

    source = ("async def f(cm):\n    x = 0\n    async with cm:\n        x = 1\n"
              "        raise ValueError()\n    return x\n")
    assert asyncio.run(_function(source)(manager())) == 1
    sources, lines = _data_sources(source, 6)
    assert 4 in sources and 4 in lines


def test_nested_contexts_resume_at_the_manager_that_suppressed():
    source = ("def f(outer, inner, text):\n    x = 0\n    with outer:\n        with inner:\n"
              "            x = 1\n            int(text)\n        x = 2\n    return x\n")
    f = _function(source)
    assert f(suppress(ValueError), suppress(ValueError), "bad") == 2
    assert f(suppress(ValueError), nullcontext(), "bad") == 1
    sources, lines = _data_sources(source, 8)
    assert {5, 7} <= sources and {5, 7} <= lines


def test_outer_context_can_suppress_failure_in_inner_exit():
    class Inner:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            raise ValueError()

    source = ("def f(outer, inner):\n    x = 0\n    with outer:\n        with inner:\n"
              "            x = 1\n        x = 2\n    return x\n")
    assert _function(source)(suppress(ValueError), Inner()) == 1
    sources, lines = _data_sources(source, 7)
    assert 5 in sources and 5 in lines


def test_inner_exit_failure_can_cancel_a_return():
    class Inner:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            raise ValueError()

    source = ("def f(outer, inner):\n    x = 0\n    with outer:\n        with inner:\n"
              "            x = 1\n            return 0\n    return x\n")
    assert _function(source)(suppress(ValueError), Inner()) == 1
    sources, lines = _data_sources(source, 7)
    assert 5 in sources and 5 in lines


def test_cleanup_runs_before_suppression_and_unreachable_body_stays_out():
    source = ("def f(cm):\n    x = 0\n    with cm:\n        try:\n            raise ValueError()\n"
              "        finally:\n            x = 1\n        x = 2\n    return x\n")
    assert _function(source)(suppress(ValueError)) == 1
    sources, lines = _data_sources(source, 9)
    assert 7 in sources and 7 in lines
    assert 8 not in sources and 8 not in lines


def test_cleanup_and_normal_continuation_both_reach_return():
    source = ("def f(cm, fail):\n    x = 0\n    with cm:\n        try:\n            if fail:\n"
              "                raise ValueError()\n        finally:\n            x = 1\n"
              "        x = 2\n    return x\n")
    f = _function(source)
    assert f(suppress(ValueError), True) == 1
    assert f(suppress(ValueError), False) == 2
    sources, lines = _data_sources(source, 10)
    assert {8, 9} <= sources and {8, 9} <= lines


def test_suppression_in_a_later_finally_does_not_reopen_an_earlier_try():
    source = ("def f(cm, fail):\n    x = 0\n    try:\n        x = 1\n    finally:\n        pass\n"
              "    with cm:\n        try:\n            if fail:\n                raise ValueError()\n"
              "        finally:\n            pass\n        x = 2\n    return x\n")
    f = _function(source)
    assert (f(suppress(ValueError), False), f(suppress(ValueError), True)) == (2, 1)
    sources, lines = _data_sources(source, 14)
    assert sources == {4, 13} and 2 not in lines


def test_handled_exception_continues_after_finally_inside_context():
    source = ("def f(cm):\n    x = 0\n    with cm:\n        try:\n            raise ValueError()\n"
              "        except ValueError:\n            pass\n        finally:\n            x = 1\n"
              "        x = 2\n    return x\n")
    assert _function(source)(suppress(ValueError)) == 2
    sources, lines = _data_sources(source, 11)
    assert 10 in sources and 10 in lines


def test_inner_suppression_continues_through_finally():
    source = ("def f(outer, inner):\n    x = 0\n    with outer:\n        try:\n            with inner:\n"
              "                raise ValueError()\n        finally:\n            x = 1\n"
              "        x = 2\n    return x\n")
    f = _function(source)
    assert f(suppress(ValueError), suppress(ValueError)) == 2
    assert f(suppress(ValueError), nullcontext()) == 1
    sources, lines = _data_sources(source, 10)
    assert {8, 9} <= sources and {8, 9} <= lines


def test_earlier_manager_can_suppress_later_entry_failure():
    @contextmanager
    def first():
        try:
            yield 7
        except ValueError:
            pass

    class Second:
        def __enter__(self):
            raise ValueError()

        def __exit__(self, *_):
            return False

    source = ("def f(first, second):\n    x = 0\n    with first as x, second:\n"
              "        return -1\n    return x\n")
    assert _function(source)(first(), Second()) == 7
    sources, lines = _data_sources(source, 5)
    assert 3 in sources and 3 in lines


def test_inner_entry_and_exit_failures_reach_different_definitions():
    @contextmanager
    def inner(failure):
        if failure == "enter":
            raise ValueError("enter")
        yield 41
        if failure == "exit":
            raise ValueError("exit")

    for body, exit_value, exit_line in (("", 41, 4), ("            x = 27\n", 27, 5)):
        source = ("def f(outer, inner):\n    x = 0\n    with outer:\n        with inner as x:\n"
                  + body + "            return -1\n    return x\n")
        f = _function(source)
        assert f(suppress(ValueError), inner("enter")) == 0
        assert f(suppress(ValueError), inner("exit")) == exit_value
        assert f(suppress(ValueError), inner(None)) == -1
        sources, _ = _data_sources(source, len(source.splitlines()))
        assert sources == {2, exit_line}


def test_partial_context_target_can_be_bound_before_suppression():
    class Manager:
        def __enter__(self):
            return 7, 2

        def __exit__(self, exc_type, *_):
            return exc_type is AttributeError

    class ReadOnly:
        @property
        def attr(self):
            return 0

    source = ("def f(cm, obj):\n    x = 0\n    with cm as (x, obj.attr):\n"
              "        return -1\n    return x\n")
    assert _function(source)(Manager(), ReadOnly()) == 7
    sources, lines = _data_sources(source, 5)
    assert 3 in sources and 3 in lines


def test_unreachable_statement_is_still_a_selectable_criterion():
    source = ("def f(cm, value):\n    x = 0\n    with cm:\n        try:\n            raise ValueError()\n"
              "        finally:\n            x = 1\n        x = value\n        return x\n    return x\n")
    assert _function(source)(suppress(ValueError), 9) == 1
    inside, _ = _data_sources(source, 9)
    after, lines = _data_sources(source, 10)
    assert 8 in inside
    assert 7 in after and 8 not in after and 8 not in lines and 9 not in lines


def test_suppression_does_not_reach_a_later_statement_inside_context():
    source = ("def f(cm, fail):\n    x = 0\n    with cm:\n        if fail:\n            x = 1\n"
              "            raise ValueError()\n        result = x\n    return result\n")
    assert _function(source)(suppress(ValueError), False) == 0
    sources, _ = _data_sources(source, 7)
    assert 2 in sources and 5 not in sources


def test_nonraising_return_does_not_reach_context_continuation():
    source = ("def f(cm, early):\n    x = 0\n    with cm:\n        if early:\n            x = 1\n"
              "            return 0\n        x = 2\n    return x\n")
    f = _function(source)
    assert f(suppress(ValueError), True) == 0
    assert f(suppress(ValueError), False) == 2
    sources, _ = _data_sources(source, 8)
    assert 7 in sources and 5 not in sources


def test_failed_assignment_does_not_publish_its_unbound_target():
    source = ("def f(cm, early, text):\n    x = 0\n    with cm:\n        if early:\n            x = int(text)\n"
              "            return 0\n        x = 2\n    return x\n")
    f = _function(source)
    assert f(suppress(ValueError), True, "bad") == 0
    assert f(suppress(ValueError), True, "5") == 0
    assert f(suppress(ValueError), False, "5") == 2
    sources, _ = _data_sources(source, 8)
    assert {2, 7} <= sources and 5 not in sources


def test_a_partial_import_can_bind_before_a_later_name_fails():
    for statement, value in (
        ("import math as x, _missing_anaconda_example", math),
        ("from math import sqrt as x, missing_name", math.sqrt),
        ("from math import missing_name as x", None),
    ):
        source = (f"def f(cm):\n    x = None\n    with cm:\n        {statement}\n"
                  "        return -1\n    return x\n")
        assert _function(source)(suppress(ImportError)) is value
        sources, lines = _data_sources(source, 6)
        if value is None:
            assert sources == {2}
        else:
            assert 4 in sources and 4 in lines


def test_an_unrelated_context_does_not_change_the_selected_function():
    source = "def f(flag):\n    x = 1\n    if flag:\n        return 0\n        x = 2\n    return x\n"
    unrelated = "\ndef g(cm):\n    with cm:\n        pass\n"
    for snippet in (source, source + unrelated):
        f = _function(snippet)
        assert (f(False), f(True)) == (1, 0)
        sources, lines = _data_sources(snippet, 6)
        assert sources == {2} and 5 not in lines
        assert "exception_flow" not in slice_text(snippet, 6)["graph"]["approximations"]


def test_nested_function_body_is_not_run_by_context_manager():
    source = ("def f(cm):\n    x = 0\n    with cm:\n        def inner():\n            x = 1\n"
              "            raise ValueError()\n    return x\n")
    assert _function(source)(suppress(ValueError)) == 0
    sources, _ = _data_sources(source, 7)
    assert 2 in sources and 5 not in sources


def test_plain_code_continues_to_drop_overwritten_values():
    source = "def f():\n    x = 0\n    x = 1\n    return x\n"
    assert _function(source)() == 1
    sources, lines = _data_sources(source, 4)
    assert sources == {3} and 2 not in lines
