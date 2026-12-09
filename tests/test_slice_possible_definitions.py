from anaconda_harness.slicing import slice_text


def _source(*lines):
    return "\n".join(lines) + "\n"


def _slice(source, line):
    part = slice_text(source, line)
    return [row["line"] for row in part["lines"]], part["graph"]["unresolved_names"]


# --- Alvo de for/async for: definição certa no corpo, ausente na saída do laço ---------------------


def test_for_target_in_body_kills_earlier_dead_definition():
    source = _source("def f(itens):", "    item = None", "    for item in itens:", "        usar(item)", "    return 0")
    assert _slice(source, 4) == ([1, 3, 4], ["usar"])


def test_for_target_alone_is_not_unresolved_in_body():
    source = _source("def f(itens):", "    for item in itens:", "        usar(item)")
    assert _slice(source, 3) == ([1, 2, 3], ["usar"])


def test_read_after_for_sees_earlier_definition_and_target():
    source = _source("def f(itens):", "    item = None", "    for item in itens:", "        pass", "    return item")
    assert _slice(source, 5) == ([1, 2, 3, 5], [])


def test_read_after_for_without_earlier_definition_is_unresolved():
    source = _source("def f(itens):", "    for item in itens:", "        pass", "    return item")
    assert _slice(source, 4) == ([1, 2, 4], ["item"])


def test_async_for_target_kills_earlier_dead_definition_in_body():
    source = _source("async def f(itens):", "    item = None", "    async for item in itens:", "        usar(item)",
                     "    return 0")
    assert _slice(source, 4) == ([1, 3, 4], ["usar"])


def test_read_after_async_for_sees_earlier_definition_and_target():
    source = _source("async def f(itens):", "    item = None", "    async for item in itens:", "        pass",
                     "    return item")
    assert _slice(source, 5) == ([1, 2, 3, 5], [])


def test_tuple_target_kills_earlier_dead_definitions_in_body():
    source = _source("def f(pares):", "    a = 0", "    b = 1", "    for a, b in pares:", "        usar(a, b)",
                     "    return 0")
    assert _slice(source, 5) == ([1, 4, 5], ["usar"])


def test_read_after_tuple_target_loop_sees_earlier_definitions_and_target():
    source = _source("def f(pares):", "    a = 0", "    b = 1", "    for a, b in pares:", "        pass",
                     "    return a")
    assert _slice(source, 6) == ([1, 2, 4, 6], [])


def test_nested_loop_reads_outer_target_without_earlier_dead_definition():
    source = _source("def f(grade):", "    linha = None", "    for linha in grade:", "        for celula in linha:",
                     "            usar(celula)", "    return 0")
    assert _slice(source, 5) == ([1, 3, 4, 5], ["usar"])


def test_for_else_reads_target_and_earlier_definition():
    source = _source("def f(itens):", "    item = None", "    for item in itens:", "        pass", "    else:",
                     "        usar(item)")
    assert _slice(source, 6) == ([1, 2, 3, 5, 6], ["usar"])


def test_break_path_and_exit_path_after_for_both_reach_the_target():
    source = _source("def f(itens, c):", "    item = None", "    for item in itens:", "        if c:",
                     "            break", "    return item")
    assert _slice(source, 6) == ([1, 2, 3, 6], [])


def test_for_iterable_walrus_is_certain_after_loop():
    source = _source("def f(g):", "    y = 0", "    for t in (y := g()):", "        pass", "    return y")
    assert _slice(source, 5) == ([1, 3, 5], [])


# --- Controles: laços e leituras que não dependem do alvo ---------------------------------------------


def test_for_whose_target_is_not_read_keeps_earlier_definition():
    source = _source("def f(itens):", "    total = 0", "    for item in itens:", "        total += 1", "    return total")
    assert _slice(source, 5) == ([1, 2, 3, 4, 5], [])


def test_while_keeps_earlier_definition_without_loop_target():
    source = _source("def f(c):", "    x = 0", "    while c:", "        x = 1", "    return x")
    assert _slice(source, 5) == ([1, 2, 3, 4, 5], [])


def test_straight_line_code_without_for_or_walrus_is_unchanged():
    source = _source("def f(a):", "    x = a", "    x = x + 1", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


# --- Walrus condicional: só talvez-define o nome ---------------------------------------------------


def test_walrus_in_conditional_expression_body_keeps_earlier_definition():
    source = _source("def f(c, g):", "    x = 0", "    v = (x := g()) if c else 1", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_conditional_expression_else_keeps_earlier_definition():
    source = _source("def f(c, g):", "    x = 0", "    v = 1 if c else (x := g())", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_right_operand_of_and_keeps_earlier_definition():
    source = _source("def f(c, g):", "    x = 0", "    ok = c and (x := g())", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_right_operand_of_or_keeps_earlier_definition():
    source = _source("def f(c, g):", "    x = 0", "    ok = c or (x := g())", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_third_operand_of_boolean_chain_keeps_earlier_definition():
    source = _source("def f(a, b, g):", "    x = 0", "    ok = a and b and (x := g())", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_comparison_chain_after_first_comparator_keeps_earlier_definition():
    source = _source("def f(a, b, g):", "    x = 0", "    ok = a < b < (x := g())", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_comprehension_element_keeps_earlier_definition():
    source = _source("def f(itens):", "    x = 0", "    v = [(x := i) for i in itens]", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_comprehension_condition_keeps_earlier_definition():
    source = _source("def f(itens):", "    x = 0", "    v = [i for i in itens if (x := i)]", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_walrus_in_generator_keeps_earlier_definition():
    source = _source("def f(itens):", "    x = 0", "    ok = any((x := i) for i in itens)", "    return x")
    assert _slice(source, 4) == ([1, 2, 3, 4], ["any"])


def test_walrus_read_by_a_later_statement_keeps_earlier_definition_through_the_if():
    source = _source("def f(c, g):", "    x = 0", "    v = (x := g()) if c else 1", "    w = 2", "    return x")
    assert _slice(source, 5) == ([1, 2, 3, 5], [])


def test_conditional_walrus_may_leave_name_unbound():
    source = _source("def f(c, g):", "    v = (x := g()) if c else 1", "    return x")
    assert _slice(source, 3) == ([1, 2, 3], ["x"])


def test_conditional_walrus_over_parameter_reaches_the_parameter():
    source = _source("def f(x, c, g):", "    v = (x := g()) if c else 1", "    return x")
    assert _slice(source, 3) == ([1, 2, 3], [])


# --- Controles: walrus que executa sempre ------------------------------------------------------------


def test_walrus_in_if_condition_is_certain():
    source = _source("def f(g):", "    x = 0", "    if (x := g()) > 1:", "        pass", "    return x")
    assert _slice(source, 5) == ([1, 3, 5], [])


def test_walrus_in_while_condition_is_certain():
    source = _source("def f(g):", "    x = 0", "    while (x := g()) > 1:", "        pass", "    return x")
    assert _slice(source, 5) == ([1, 3, 5], [])


def test_walrus_in_first_operand_of_and_is_certain():
    source = _source("def f(c, g):", "    x = 0", "    ok = (x := g()) and c", "    return x")
    assert _slice(source, 4) == ([1, 3, 4], [])


def test_walrus_in_condition_of_conditional_expression_is_certain():
    source = _source("def f(g):", "    x = 0", "    v = 1 if (x := g()) else 2", "    return x")
    assert _slice(source, 4) == ([1, 3, 4], [])


def test_walrus_in_first_comparator_of_chain_is_certain():
    source = _source("def f(a, g):", "    x = 0", "    ok = a < (x := g()) < 3", "    return x")
    assert _slice(source, 4) == ([1, 3, 4], [])


def test_walrus_in_call_argument_is_certain():
    source = _source("def f(g):", "    x = 0", "    usar(1, (x := g()))", "    return x")
    assert _slice(source, 4) == ([1, 3, 4], ["usar"])


def test_assignment_target_is_certain_even_with_a_conditional_walrus_of_the_same_name():
    source = _source("def f(c, g):", "    x = 0", "    x = (x := g()) if c else 1", "    return x")
    assert _slice(source, 4) == ([1, 3, 4], [])
