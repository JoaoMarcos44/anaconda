import pytest

from anaconda_harness.slicing import slice_text


def _lines(source, line):
    return [row["line"] for row in slice_text(source, line)["lines"]]


def test_if_else_keeps_else_line():
    source = "def f(ok):\n    if ok:\n        n = 1\n    else:\n        n = 2\n    return n\n"
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]
    assert _lines(source, 5) == [1, 2, 4, 5]


def test_else_line_absent_when_nothing_in_else_block_is_selected():
    source = "def f(ok):\n    if ok:\n        n = 1\n    else:\n        n = 2\n    return n\n"
    assert _lines(source, 3) == [1, 2, 3]


def test_for_else_keeps_else_line():
    source = ("def f(xs):\n    total = 0\n    for x in xs:\n        total += x\n"
              "    else:\n        total = -total\n    return total\n")
    assert _lines(source, 7) == [1, 2, 3, 4, 5, 6, 7]


def test_async_for_else_keeps_else_line():
    source = "async def f(xs):\n    async for x in xs:\n        pass\n    else:\n        x = 0\n    return x\n"
    assert _lines(source, 6) == [1, 2, 4, 5, 6]


def test_while_else_keeps_else_line():
    source = "def f(n):\n    while n > 0:\n        n -= 1\n    else:\n        n = 10\n    return n\n"
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_try_else_keeps_else_line():
    source = ("def f(texto):\n    try:\n        n = int(texto)\n    except ValueError:\n        n = 0\n"
              "    else:\n        n = n + 1\n    return n\n")
    assert _lines(source, 8) == [1, 2, 3, 4, 5, 6, 7, 8]


def test_try_finally_keeps_finally_line_only_when_finally_block_is_selected():
    source = ("def f(recurso):\n    try:\n        dado = recurso.ler()\n    finally:\n"
              "        recurso.fechar()\n    return dado\n")
    assert _lines(source, 5) == [1, 2, 4, 5]
    assert _lines(source, 6) == [1, 2, 3, 6]


def test_try_star_else_and_finally_lines():
    source = ("def f(g):\n    try:\n        n = g()\n    except* ValueError:\n        n = 0\n"
              "    else:\n        n = 1\n    finally:\n        m = 2\n    return n\n")
    assert _lines(source, 7) == [1, 2, 6, 7]
    assert _lines(source, 9) == [1, 2, 8, 9]


def test_elif_is_not_an_introducer_even_after_a_conditional_expression():
    source = "def f(a, b):\n    if a:\n        n = 1 if b else 2\n    elif b:\n        n = 3\n    return n\n"
    assert _lines(source, 5) == [1, 2, 4, 5]


def test_elif_chain_without_else_adds_no_line():
    source = "def f(a, b):\n    n = 0\n    if a:\n        n = 1\n    elif b:\n        n = 2\n    return n\n"
    assert _lines(source, 7) == [1, 2, 3, 4, 5, 6, 7]
    assert _lines(source, 6) == [1, 3, 5, 6]


def test_else_followed_by_nested_if_keeps_else_line():
    source = "def f(a, b):\n    if a:\n        n = 1\n    else:\n        if b:\n            n = 2\n    return n\n"
    assert _lines(source, 6) == [1, 2, 4, 5, 6]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_else_after_comments_and_blank_lines_with_space_and_trailing_comment(newline):
    source = newline.join(["def f(ok):", "    if ok:", "        n = 1", "        # else: not here", "",
                           "    # else: neither here", "    else :  # fallback", "        n = 2", "    return n", ""])
    assert _lines(source, 8) == [1, 2, 7, 8]
    assert _lines(source, 9) == [1, 2, 3, 7, 8, 9]


def test_finally_with_space_before_colon():
    source = "def f(g):\n    try:\n        g()\n    # finally: no\n    finally :\n        m = 2\n    return m\n"
    assert _lines(source, 6) == [1, 2, 5, 6]


def test_same_line_body_adds_nothing_new():
    source = "def f(ok):\n    try: n = int(ok)\n    finally: m = 0\n    return m\n"
    assert _lines(source, 4) == [1, 2, 3, 4]


def test_outer_else_is_found_after_nested_inner_else():
    source = ("def f(a, b):\n    if a:\n        if b:\n            n = 1\n        else:\n            n = 2\n"
              "    else:\n        n = 3\n    return n\n")
    assert _lines(source, 8) == [1, 2, 7, 8]
    assert _lines(source, 6) == [1, 2, 3, 5, 6]


def test_stacked_decorators_of_selected_definition():
    source = "def deco(f):\n    return f\n\n@deco\n@deco\ndef g():\n    return 1\n\ndef h():\n    return g()\n"
    assert _lines(source, 10) == [1, 4, 5, 6, 9, 10]


def test_multiline_decorator_of_enclosing_function():
    source = "import functools\n\n@functools.lru_cache(\n    maxsize=8,\n)\ndef dobro(v):\n    return v * 2\n"
    assert _lines(source, 7) == [1, 3, 4, 5, 6, 7]


def test_class_decorator():
    source = "import dataclasses\n\n@dataclasses.dataclass\nclass Ponto:\n    x: int = 0\n\ndef f():\n    return Ponto()\n"
    assert _lines(source, 8) == [1, 3, 4, 7, 8]


def test_criterion_on_decorator_line_selects_definition():
    source = "import functools\n\n@functools.lru_cache(\n    maxsize=8,\n)\ndef dobro(v):\n    return v * 2\n"
    assert _lines(source, 3) == [1, 3, 4, 5, 6]
    assert _lines(source, 4) == [1, 3, 4, 5, 6]


def test_graph_keeps_definition_line_for_decorated_node():
    source = "import functools\n\n@functools.cache\ndef taxa():\n    return 2\n\ndef f(v):\n    return v * taxa()\n"
    part = slice_text(source, 8)
    assert [row["line"] for row in part["lines"]] == [1, 3, 4, 7, 8]
    assert {node["line"] for node in part["graph"]["nodes"]} == {1, 4, 7, 8}
    assert part["selected_text_bytes"] == sum(len(row["text"].encode("utf-8")) for row in part["lines"])


def test_criterion_on_else_line_still_rejected():
    source = "def f(ok):\n    if ok:\n        n = 1\n    else:\n        n = 2\n    return n\n"
    with pytest.raises(ValueError, match="Escolha uma linha que contenha uma instrução Python."):
        slice_text(source, 4)
