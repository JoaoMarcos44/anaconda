from anaconda_harness.slicing import StatementGraph, parse_source, physical_lines, slice_text


def _slice(source, line):
    part = slice_text(source, line)
    return [row["line"] for row in part["lines"]], part["graph"]["unresolved_names"]


def _lines(source, line):
    return _slice(source, line)[0]


# Positive cases: definitions that exception flow makes reachable.

def test_body_definition_reaches_handler():
    source = ("def f():\n    x = 0\n    try:\n        x = carregar()\n        validar(x)\n"
              "    except Erro:\n        registrar(x)\n")
    assert _lines(source, 7) == [1, 2, 3, 4, 6, 7]


def test_nested_body_statements_reach_handler():
    source = ("def f(itens, cmd):\n    total = 0\n    try:\n        for item in itens:\n            if item:\n"
              "                with abrir() as total:\n                    pass\n        match cmd:\n"
              "            case [total]:\n                pass\n    except Erro:\n        return total\n")
    assert _lines(source, 12) == [1, 2, 3, 4, 5, 6, 8, 9, 11, 12]


def test_partial_body_definition_reaches_code_after_handled_try():
    source = ("def f(op):\n    x = 0\n    try:\n        x = 1\n        op()\n        x = 2\n"
              "    except Erro:\n        pass\n    return x\n")
    assert _lines(source, 9) == [1, 2, 3, 4, 6, 9]


def test_state_before_exception_reaches_finally():
    source = ("def f(op):\n    estado = 0\n    try:\n        op()\n        estado = 1\n    finally:\n"
              "        print(estado)\n")
    assert _lines(source, 7) == [1, 2, 3, 5, 6, 7]


def test_partial_body_definitions_reach_finally():
    source = ("def f(op):\n    a = 0\n    try:\n        a = 1\n        op()\n        a = 2\n    finally:\n"
              "        print(a)\n")
    assert _lines(source, 8) == [1, 2, 3, 4, 6, 7, 8]


def test_last_body_definition_is_both_normal_and_exceptional_source_of_finally():
    source = "def f():\n    x = 0\n    try:\n        x = 1\n    finally:\n        print(x)\n"
    assert _lines(source, 6) == [1, 2, 3, 4, 5, 6]


def test_return_value_definition_reaches_finally():
    source = "def f():\n    try:\n        x = 1\n        return x\n    finally:\n        registrar(x)\n"
    assert _lines(source, 6) == [1, 2, 3, 5, 6]


def test_handler_definition_ending_in_raise_reaches_finally():
    source = ("def f(op):\n    estado = \"inicio\"\n    try:\n        op()\n        estado = \"ok\"\n"
              "    except Exception:\n        estado = \"falha\"\n        raise\n    finally:\n"
              "        registrar(estado)\n")
    assert _lines(source, 10) == [1, 2, 3, 5, 6, 7, 9, 10]


def test_handler_definition_ending_in_return_reaches_finally():
    source = ("def f(op):\n    estado = \"inicio\"\n    try:\n        op()\n        estado = \"ok\"\n"
              "    except Exception:\n        estado = \"falha\"\n        return None\n    finally:\n"
              "        registrar(estado)\n")
    assert _lines(source, 10) == [1, 2, 3, 5, 6, 7, 9, 10]


def test_inner_body_definition_reaches_outer_handler():
    source = ("def f(op):\n    x = 0\n    try:\n        try:\n            x = op()\n            op()\n"
              "        finally:\n            pass\n    except Erro:\n        return x\n")
    assert _lines(source, 10) == [1, 2, 3, 4, 5, 9, 10]


def test_inner_handler_and_finally_definitions_reach_outer_handler():
    source = ("def f(op):\n    x = 0\n    try:\n        try:\n            op()\n        except Erro:\n"
              "            x = 1\n            raise\n        finally:\n            x = 2\n"
              "    except Exception:\n        return x\n")
    assert _lines(source, 12) == [1, 2, 3, 4, 6, 7, 9, 10, 11, 12]


def test_break_through_finally_lets_finally_definition_reach_after_loop():
    source = ("def f(itens):\n    estado = 0\n    for item in itens:\n        try:\n            if item:\n"
              "                break\n        finally:\n            estado = 1\n        estado = 2\n"
              "    return estado\n")
    # The break skips the line after the try, so its if and break join the slice.
    assert _lines(source, 10) == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]


def test_continue_through_finally_lets_finally_definition_reach_loop_header():
    source = ("def f(itens):\n    for item in itens:\n        estado = 0\n        try:\n            if item:\n"
              "                continue\n        finally:\n            estado = 1\n        estado = 2\n"
              "    return estado\n")
    # The continue skips the line after the try, so its if and continue join the slice.
    assert _lines(source, 10) == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]


def test_finally_with_break_swallows_exception_state():
    source = ("def f(ops):\n    x = 0\n    for op in ops:\n        try:\n            x = 1\n            op()\n"
              "            x = 2\n        finally:\n            break\n    return x\n")
    assert _lines(source, 10) == [1, 2, 3, 4, 5, 7, 10]


def test_try_star_handler_sees_body_definition():
    source = ("def f(op):\n    x = 0\n    try:\n        x = 1\n        op()\n    except* Erro:\n"
              "        return x\n")
    assert _lines(source, 7) == [1, 2, 3, 4, 6, 7]


# Negative controls: exception flow must not leak into the normal continuation.

def test_try_finally_without_handler_hides_redefined_earlier_state_after_try():
    source = "def f(op):\n    x = 0\n    try:\n        x = 1\n    finally:\n        op()\n    return x\n"
    assert _lines(source, 7) == [1, 3, 4, 7]


def test_try_finally_without_handler_hides_state_before_failure_after_try():
    source = ("def f(op):\n    x = 0\n    try:\n        op()\n        x = 1\n    finally:\n        op()\n"
              "    return x\n")
    assert _lines(source, 8) == [1, 3, 5, 8]


def test_finally_without_jump_does_not_leak_exception_state_after_loop():
    source = ("def f(ops):\n    x = 0\n    for op in ops:\n        try:\n            x = 1\n            op()\n"
              "            x = 2\n        finally:\n            pass\n    return x\n")
    assert _lines(source, 10) == [1, 2, 3, 4, 7, 10]


def test_passing_handler_lets_earlier_and_body_definitions_reach_after_try():
    source = ("def f(op):\n    x = 0\n    try:\n        op()\n        x = 1\n    except Erro:\n        pass\n"
              "    return x\n")
    assert _lines(source, 8) == [1, 2, 3, 5, 8]


def test_passing_handler_with_finally_lets_earlier_and_body_definitions_reach_after_try():
    source = ("def f(op):\n    x = 0\n    try:\n        op()\n        x = 1\n    except Erro:\n        pass\n"
              "    finally:\n        op()\n    return x\n")
    assert _lines(source, 10) == [1, 2, 3, 5, 10]


def test_else_statements_are_not_sources_for_handlers():
    source = ("def f(op):\n    y = 0\n    try:\n        op()\n    except Erro:\n        return y\n    else:\n"
              "        y = 1\n    return y\n")
    assert _lines(source, 6) == [1, 2, 3, 5, 6]


def test_nested_function_and_class_bodies_are_not_sources():
    source = ("def f(op):\n    x = 0\n    try:\n        def g():\n            x = 1\n            return x\n"
              "        class C:\n            x = 2\n        op(g, C)\n    except Erro:\n        return x\n")
    assert _lines(source, 11) == [1, 2, 3, 10, 11]


def test_return_state_inside_try_does_not_reach_after_finally():
    source = ("def f(c):\n    x = 0\n    try:\n        if c:\n            x = 1\n            return x\n"
              "        x = 2\n    finally:\n        pass\n    return x\n")
    # The return skips x = 2, so it joins the slice with its if and the x = 1 it reads; x = 1 never reaches line 10.
    assert _lines(source, 10) == [1, 3, 4, 5, 6, 7, 10]


def test_raising_statement_and_jump_are_not_selected():
    source = ("def f(op):\n    x = 0\n    try:\n        x = 1\n        raise Erro()\n    except Erro:\n"
              "        return x\n")
    assert _slice(source, 7) == ([1, 2, 3, 4, 6, 7], ["Erro"])


def test_code_without_try_or_match_is_unchanged():
    source = ("def f(a, b):\n    x = a\n    for y in b:\n        if y:\n            break\n        x = x + y\n"
              "        if x:\n            continue\n        x = 0\n    return x\n")
    # The break and the continue skip the statements after them in the loop body, so they join the slice.
    # The for target y is always bound in the loop body, so it is not unresolved.
    assert _slice(source, 10) == ([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], [])


def test_deeply_nested_try_statements_stay_within_flow_limit():
    width, rows = 10, ["def f(op, " + ", ".join(f"p{k}" for k in range(10)) + "):"]
    rows += [f"    v{k} = p{k}" for k in range(width)]
    arguments = ", ".join(f"v{k}" for k in range(width))
    for depth in range(18):
        pad = "    " * (depth + 1)
        rows.append(f"{pad}try:")
        rows += [f"{pad}    v{k} = op(v{(k + 1) % width})" for k in range(width)]
    for depth in reversed(range(18)):
        pad = "    " * (depth + 1)
        rows += [f"{pad}except E{h}:\n{pad}    v{h} = op({arguments})" for h in range(4)]
        rows.append(f"{pad}finally:\n{pad}    op({arguments})")
    rows.append("    return " + " + ".join(f"v{k}" for k in range(width)))
    source = "\n".join(rows) + "\n"
    lines = physical_lines(source)
    graph = StatementGraph(parse_source(source), lines)
    for line, text in enumerate(lines, 1):
        if text.strip() != "finally:":
            assert graph.slice(line)[0]


def test_exception_flow_stays_an_approximation():
    source = "def f(op):\n    try:\n        x = op()\n    except Erro:\n        x = 0\n    return x\n"
    assert "exception_flow" in slice_text(source, 6)["graph"]["approximations"]
