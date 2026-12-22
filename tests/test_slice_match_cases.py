from anaconda_harness.slicing import slice_text


def _slice(source, line):
    part = slice_text(source, line)
    return [row["line"] for row in part["lines"]], part["graph"]["unresolved_names"]


def _graph(source, line):
    return slice_text(source, line)["graph"]


GUARD = ("def f(cmd, limite):\n    valor = 0\n    match cmd:\n        case [valor] if valor > limite:\n"
          "            return valor\n        case _:\n            return 0\n")


def test_bare_capture_is_the_definition_used_by_the_case_body():
    assert _slice(GUARD, 5) == ([1, 3, 4, 5], [])


def test_last_case_is_controlled_by_earlier_case_and_its_guard_reads():
    assert _slice(GUARD, 7) == ([1, 3, 4, 6, 7], [])


def test_star_and_as_captures_are_definitions():
    source = ("def f(pedido):\n    match pedido:\n        case [primeiro, *resto] as todos:\n"
              "            return primeiro, resto, todos\n    return None\n")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_as_capture_inside_sub_pattern_is_a_definition():
    source = ("def f(itens):\n    d = 0\n    match itens:\n        case [(1 | 2) as d, *_]:\n"
              "            return d\n")
    assert _slice(source, 5) == ([1, 3, 4, 5], [])


def test_or_pattern_captures_are_definitions():
    source = ("def f(cmd):\n    x = 0\n    match cmd:\n        case [x] | {\"k\": x}:\n"
              "            return x\n")
    assert _slice(source, 5) == ([1, 3, 4, 5], [])


def test_mapping_rest_is_a_definition():
    source = ("def f(cfg):\n    resto = {}\n    match cfg:\n        case {\"a\": 1, **resto}:\n"
              "            return resto\n")
    assert _slice(source, 5) == ([1, 3, 4, 5], [])


def test_wildcard_is_not_a_capture():
    source = "def f(cmd):\n    _ = 5\n    match cmd:\n        case _:\n            return _\n"
    assert _slice(source, 5) == ([1, 2, 3, 4, 5], [])


def test_value_pattern_reads_module_name():
    source = ("import cores\nOUTRO = 1\n\ndef f(c):\n    match c:\n        case cores.AZUL:\n"
              "            return 1\n")
    assert _slice(source, 7) == ([1, 4, 5, 6, 7], [])


def test_mapping_key_value_pattern_reads_parameter():
    source = ("def f(c, cfg):\n    match c:\n        case {cfg.CHAVE: v}:\n            return v\n")
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_class_and_value_patterns_with_guard_on_module_names():
    source = ("from modelos import Ponto\nLIMITE = 10\n\ndef f(p, cfg):\n    match p:\n"
              "        case Ponto(x=cfg.zero):\n            return 0\n        case Ponto(x=x) if x > LIMITE:\n"
              "            return x\n    return None\n")
    assert _slice(source, 9) == ([1, 2, 4, 5, 6, 8, 9], [])


def test_guard_reads_local_definition():
    source = ("def f(cmd):\n    limite = 3\n    ruido = 0\n    match cmd:\n        case [v] if v > limite:\n"
              "            return v\n")
    assert _slice(source, 6) == ([1, 2, 4, 5, 6], [])


def test_guard_read_of_own_capture_does_not_reach_earlier_definition():
    source = "def f(cmd):\n    v = 9\n    match cmd:\n        case [v] if v > 0:\n            return 1\n"
    assert _slice(source, 5) == ([1, 3, 4, 5], [])


MULTILINE = ("def f(p, limite):\n    match p:\n        case [a,\n              b] if (a >\n"
              "                     limite):\n            return b\n")


def test_multi_line_header_is_one_range():
    assert _slice(MULTILINE, 6) == ([1, 2, 3, 4, 5, 6], [])


def test_criterion_inside_multi_line_header_selects_case():
    assert _slice(MULTILINE, 4) == ([1, 2, 3, 4, 5], [])


THREE_CASES = ("def f(cmd):\n    match cmd:\n        case 1:\n            r = 1\n        case 2:\n            r = 2\n"
        "        case 3:\n            r = 3\n    return 0\n")


def test_second_case_is_controlled_by_first():
    assert _slice(THREE_CASES, 6) == ([1, 2, 3, 5, 6], [])


def test_third_case_is_controlled_by_both_earlier_cases():
    assert _slice(THREE_CASES, 8) == ([1, 2, 3, 5, 7, 8], [])


def test_criterion_on_case_line_selects_case_and_earlier_cases():
    assert _slice(THREE_CASES, 5) == ([1, 2, 3, 5], [])


def test_capture_used_after_match_with_irrefutable_wildcard():
    source = ("def f(cmd):\n    nome = \"anon\"\n    match cmd:\n        case {\"nome\": nome}:\n"
              "            pass\n        case _:\n            pass\n    return nome\n")
    assert _slice(source, 8) == ([1, 2, 3, 4, 8], [])


def test_capture_used_after_match_without_other_cases():
    source = ("def f(cmd):\n    nome = \"anon\"\n    match cmd:\n        case {\"nome\": nome}:\n"
              "            pass\n    return nome\n")
    assert _slice(source, 6) == ([1, 2, 3, 4, 6], [])


def test_irrefutable_capture_as_last_case_has_no_failure_path():
    source = ("def f(cmd):\n    nome = \"anon\"\n    match cmd:\n        case {\"nome\": nome}:\n"
              "            pass\n        case nome:\n            pass\n    return nome\n")
    assert _slice(source, 8) == ([1, 3, 4, 6, 8], [])


def test_refutable_last_case_lets_earlier_definition_reach_after_match():
    source = ("def f(cmd):\n    nome = \"anon\"\n    match cmd:\n        case {\"nome\": nome}:\n"
              "            pass\n        case [nome]:\n            pass\n    return nome\n")
    assert _slice(source, 8) == ([1, 2, 3, 4, 6, 8], [])


def test_capture_from_failed_guard_reaches_later_case():
    source = ("def f(cmd):\n    x = 0\n    match cmd:\n        case [x] if x > 0:\n            pass\n"
              "        case _:\n            return x\n")
    assert _slice(source, 7) == ([1, 2, 3, 4, 6, 7], [])


def test_case_is_a_graph_node():
    graph = _graph(MULTILINE, 6)
    cases = [node for node in graph["nodes"] if node["type"] == "match_case"]
    assert [(node["line"], node["end_line"]) for node in cases] == [(3, 5)]
    assert "match_guards" in graph["approximations"]
    case_id = cases[0]["id"]
    kinds = {edge["kind"] for edge in graph["edges"] if edge["to"] == case_id}
    assert {"controls", "data"} <= kinds


def test_each_case_is_controlled_by_the_immediately_preceding_case():
    graph = _graph(THREE_CASES, 8)
    cases = sorted(node["id"] for node in graph["nodes"] if node["type"] == "match_case")
    assert len(cases) == 3
    between = {(edge["from"], edge["to"]) for edge in graph["edges"]
               if edge["kind"] == "controls" and edge["from"] in cases and edge["to"] in cases}
    assert between == {(cases[0], cases[1]), (cases[1], cases[2])}


def test_unrelated_match_is_not_selected():
    source = ("def f(cmd, y):\n    match cmd:\n        case 1:\n            z = 2\n    r = y + 1\n"
              "    return r\n")
    assert _slice(source, 6) == ([1, 5, 6], [])


def test_match_in_loop_keeps_break_and_continue_flow():
    source = ("def f(itens):\n    total = 0\n    while itens:\n        match itens.pop():\n"
              "            case \"fim\":\n                break\n            case \"pula\":\n"
              "                continue\n            case _:\n                total = total + 1\n"
              "    return total\n")
    assert _slice(source, 11) == ([1, 2, 3, 4, 5, 7, 9, 10, 11], [])


def test_code_without_match_is_unchanged():
    source = ("def f(a, b):\n    x = a\n    if b:\n        x = b\n    while a:\n        x = x + a.pop()\n"
              "    return x\n")
    assert _slice(source, 7) == ([1, 2, 3, 4, 5, 6, 7], [])
