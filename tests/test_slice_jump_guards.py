from anaconda_harness.slicing import StatementGraph, parse_source, physical_lines, slice_text


def _slice(source, line):
    part = slice_text(source, line)
    return [row["line"] for row in part["lines"]], part["graph"]["unresolved_names"]


def _lines(source, line):
    return _slice(source, line)[0]


# Positive cases: a jump in an earlier sibling decides whether the criterion runs.

def test_return_guard_enters_slice_of_later_statement():
    source = "def f(x):\n    if x is None:\n        return 0\n    y = x * 2\n    return y\n"
    assert _lines(source, 5) == [1, 2, 3, 4, 5]


def test_raise_guard_enters_slice_and_resolves_its_names():
    source = ("def pagar(conta, valor):\n    if valor <= 0:\n        raise ValueError(\"invalido\")\n"
              "    saldo = conta.saldo\n    return saldo - valor\n")
    assert _slice(source, 5) == ([1, 2, 3, 4, 5], ["ValueError"])


def test_consecutive_guards_all_enter_slice():
    source = ("def f(x, y):\n    if x is None:\n        return 0\n    if y is None:\n        raise Erro()\n"
              "    z = x + y\n    return z\n")
    assert _lines(source, 7) == [1, 2, 3, 4, 5, 6, 7]


def test_module_level_guard_enters_slice_of_later_statement():
    source = ("import sys\nif len(sys.argv) < 2:\n    raise SystemExit(\"uso\")\nnome = sys.argv[1]\n")
    assert _lines(source, 4) == [1, 2, 3, 4]


def test_continue_guard_enters_slice_of_later_statement_in_loop():
    source = ("def f(itens):\n    total = 0\n    for item in itens:\n        if item is None:\n"
              "            continue\n        total += item\n    return total\n")
    assert _lines(source, 7) == [1, 2, 3, 4, 5, 6, 7]


def test_break_guard_enters_slice_of_later_statement_in_loop():
    source = ("def f(itens):\n    total = 0\n    for item in itens:\n        if item is None:\n"
              "            break\n        total += item\n    return total\n")
    assert _lines(source, 7) == [1, 2, 3, 4, 5, 6, 7]


def test_guard_in_enclosing_suite_reaches_statement_in_nested_block():
    source = ("def f(itens, k):\n    for item in itens:\n        if item is None:\n            continue\n"
              "        if k:\n            y = item\n    return 0\n")
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_return_inside_nested_loop_of_earlier_sibling_guards():
    source = ("def f(grade):\n    for linha in grade:\n        for c in linha:\n            if c:\n"
              "                return c\n        y = 1\n    return y\n")
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_return_inside_with_try_and_if_of_earlier_sibling_guards():
    source = ("def f(a, b):\n    with abrir(a) as h:\n        try:\n            if b:\n"
              "                return 0\n        finally:\n            fechar(h)\n    y = a + 1\n    return y\n")
    assert _lines(source, 9) == [1, 2, 3, 4, 5, 8, 9]


def test_return_inside_try_body_guards_code_after_try():
    source = "def f(a):\n    try:\n        return a.v\n    except Erro:\n        pass\n    y = 1\n    return y\n"
    assert _lines(source, 7) == [1, 2, 3, 6, 7]


def test_return_inside_handler_guards_code_after_try():
    source = "def f(op):\n    try:\n        op()\n    except Erro:\n        return 0\n    y = 1\n    return y\n"
    assert _lines(source, 7) == [1, 2, 4, 5, 6, 7]


def test_loop_else_depends_on_break_of_that_loop():
    source = ("def f(itens):\n    for item in itens:\n        if item.ok:\n            break\n    else:\n"
              "        r = padrao()\n    return 0\n")
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_loop_else_depends_on_return_of_loop_body():
    source = ("def f(itens):\n    for item in itens:\n        if item:\n            return item\n    else:\n"
              "        r = 1\n    return r\n")
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_loop_else_depends_on_raise_of_loop_body():
    source = ("def f(itens):\n    for item in itens:\n        if item:\n            raise Erro()\n    else:\n"
              "        r = 1\n    return r\n")
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_while_else_depends_on_break_of_that_loop():
    source = ("def f(fila):\n    while fila:\n        if fila.pop():\n            break\n    else:\n"
              "        r = 1\n    return 0\n")
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_try_else_depends_on_jumps_of_try_body():
    source = ("def f(op, a):\n    try:\n        if a:\n            return 0\n        op()\n    except Erro:\n"
              "        pass\n    else:\n        r = 1\n    return r\n")
    assert _lines(source, 9) == [1, 2, 3, 4, 8, 9]


# Negative controls: jumps that cannot skip the criterion stay out.

def test_later_jump_stays_out_of_earlier_statement():
    source = "def f(x):\n    y = x * 2\n    if y > 10:\n        return 10\n    return y\n"
    assert _lines(source, 2) == [1, 2]


def test_break_of_loop_nested_in_earlier_sibling_does_not_guard():
    source = ("def f(grade, k):\n    for linha in grade:\n        for c in linha:\n            if c:\n"
              "                break\n        y = k\n    return y\n")
    assert _lines(source, 6) == [1, 2, 6]


def test_return_inside_nested_function_does_not_guard():
    source = "def f(x):\n    def g():\n        return 0\n    y = x * 2\n    return y\n"
    assert _lines(source, 5) == [1, 4, 5]


def test_raise_inside_nested_class_method_does_not_guard():
    source = "def f(x):\n    class C:\n        def m(self):\n            raise Erro()\n    y = x * 2\n    return y\n"
    assert _lines(source, 6) == [1, 5, 6]


def test_earlier_handler_return_does_not_guard_other_handler():
    source = ("def f(op):\n    try:\n        op()\n    except Erro:\n        return 0\n    except Outro:\n"
              "        y = 1\n    return 0\n")
    assert _lines(source, 7) == [1, 2, 6, 7]


def test_earlier_case_return_does_not_guard_other_case():
    source = "def f(cmd):\n    match cmd:\n        case 1:\n            return 0\n        case _:\n            y = 1\n    return 0\n"
    assert _lines(source, 6) == [1, 2, 3, 5, 6]


def test_continue_does_not_guard_loop_else():
    source = ("def f(itens):\n    for item in itens:\n        if item:\n            continue\n        pass\n"
              "    else:\n        r = 1\n    return r\n")
    assert _lines(source, 7) == [1, 2, 6, 7]


def test_guard_before_nested_function_stays_out_of_its_body_slice():
    source = ("def f(x):\n    if x is None:\n        return 0\n    def g(y):\n        z = y + 1\n"
              "        return z\n    return g\n")
    assert _lines(source, 6) == [1, 4, 5, 6]


def test_module_guard_stays_out_of_function_slice_through_parameter():
    source = "import sys\nif sys.version_info < (3,):\n    raise RuntimeError(\"velho\")\ndef f(x):\n    return x\n"
    assert _lines(source, 5) == [4, 5]


def test_code_without_jumps_is_unchanged():
    source = "def f(a, b):\n    x = a\n    for y in b:\n        x = x + y\n        if x:\n            x = 0\n    return x\n"
    assert _lines(source, 7) == [1, 2, 3, 4, 5, 6, 7]


def test_guard_return_state_does_not_reach_code_after_finally():
    source = ("def f(c):\n    x = 0\n    try:\n        if c:\n            x = 1\n            return 0\n"
              "        x = 2\n    finally:\n        pass\n    return x\n")
    assert _lines(source, 10) == [1, 3, 4, 6, 7, 10]


def test_many_guards_before_many_uses_stay_linear():
    width = 200
    rows = ["def f(a):"]
    for k in range(width):
        rows += [f"    if a == {k}:", f"        return {k}"]
    rows += [f"    v{k} = {k}" for k in range(width)]
    rows.append("    return " + " + ".join(f"v{k}" for k in range(width)))
    source = "\n".join(rows) + "\n"
    lines = physical_lines(source)
    numbers, graph = StatementGraph(parse_source(source), lines).slice(len(lines))
    assert len(numbers) == 1 + 2 * width + width + 1
    assert len(graph["edges"]) < 5 * len(graph["nodes"])
