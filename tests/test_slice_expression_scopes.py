from anaconda_harness.slicing import slice_text


def _slice(source, line):
    part = slice_text(source, line)
    graph = part["graph"]
    lines = {node["id"]: node["line"] for node in graph["nodes"]}
    data = {(lines[e["from"]], lines[e["to"]]) for e in graph["edges"] if e["kind"] == "data"}
    return [row["line"] for row in part["lines"]], graph["unresolved_names"], data


def test_comprehension_target_does_not_kill_local_definition_or_parameter():
    lines, unresolved, data = _slice("def total(precos):\n    y = carregar()\n"
                                     "    pares = [y * 2 for y in precos]\n    return y\n", 4)
    assert lines == [1, 2, 4] and unresolved == ["carregar"] and (2, 4) in data and (3, 4) not in data
    lines, unresolved, _ = _slice("def media(valor, dados):\n    copia = {valor for valor in dados}\n    return valor\n", 3)
    assert lines == [1, 3] and unresolved == []


def test_lambda_parameter_is_not_an_external_read():
    lines, unresolved, data = _slice("def ordenar(registros):\n    item = padrao()\n"
                                     "    chave = lambda item: item.peso\n    return chave(registros)\n", 4)
    assert lines == [1, 3, 4] and unresolved == [] and (2, 3) not in data


def test_dict_comprehension_key_and_value_do_not_shadow_outer_names():
    lines, unresolved, data = _slice("def indice(linhas):\n    k = origem()\n"
                                     "    mapa = {k: v for k, v in linhas}\n    return mapa, k\n", 4)
    assert lines == [1, 2, 3, 4] and unresolved == ["origem"]
    assert {(2, 4), (3, 4)} <= data and (2, 3) not in data


def test_generator_expression_in_call_keeps_target_local():
    lines, unresolved, _ = _slice("def soma(numeros):\n    n = 10\n"
                                  "    total = sum(n * 2 for n in numeros)\n    return total\n", 4)
    assert lines == [1, 3, 4] and unresolved == ["sum"]


def test_module_level_comprehension_target_is_not_a_module_binding():
    lines, unresolved, data = _slice('fonte = [3, 1, 2]\nx = "sobra"\ndobro = [x * 2 for x in fonte]\nprint(dobro)\n', 4)
    assert lines == [1, 3, 4] and unresolved == ["print"] and (1, 3) in data and (2, 3) not in data
    lines, unresolved, _ = _slice('x = "sobra"\ndobro = [x for x in range(3)]\nprint(x)\n', 3)
    assert lines == [1, 3] and unresolved == ["print"]


def test_outer_names_read_by_comprehension_element_condition_and_first_iterable_are_kept():
    lines, unresolved, data = _slice("def filtrar(valores):\n    limite = calcular()\n    escala = 3\n"
                                     "    grandes = [v * escala for v in valores if v > limite]\n    return grandes\n", 5)
    assert lines == [1, 2, 3, 4, 5] and unresolved == ["calcular"] and {(2, 4), (3, 4)} <= data
    lines, unresolved, data = _slice("def achatar(x):\n    x = normalizar(x)\n"
                                     "    planos = [x + 1 for x in x]\n    return planos\n", 4)
    assert lines == [1, 2, 3, 4] and unresolved == ["normalizar"] and (2, 3) in data


def test_lambda_default_and_free_body_names_are_reads_of_the_creating_statement():
    lines, unresolved, data = _slice("def preparar(dados):\n    peso = obter()\n"
                                     "    fn = lambda d, p=peso: d * p\n    return fn(dados)\n", 4)
    assert lines == [1, 2, 3, 4] and unresolved == ["obter"] and (2, 3) in data
    lines, unresolved, data = _slice("def montar(xs):\n    base = inicio()\n"
                                     "    soma = lambda y: y + base\n    return soma(xs)\n", 4)
    assert lines == [1, 2, 3, 4] and unresolved == ["inicio"] and (2, 3) in data


def test_lambda_parameter_in_function_default_is_not_a_function_parameter():
    lines, unresolved, _ = _slice("def f(a, *resto, b=lambda chave: 0, **extra):\n    return chave, a, resto, extra\n", 2)
    assert lines == [1, 2] and unresolved == ["chave"]


def test_walrus_inside_lambda_binds_only_in_the_lambda():
    lines, unresolved, data = _slice("def g():\n    y = 0\n    f = lambda: (y := 1)\n    return y\n", 4)
    assert lines == [1, 2, 4] and unresolved == [] and (2, 4) in data


def test_walrus_in_comprehension_and_plain_for_target_remain_statement_bindings():
    lines, unresolved, data = _slice("def primeiro(itens):\n    achado = None\n"
                                     "    marcas = [(achado := i) for i in itens]\n    return achado\n", 4)
    # The comprehension may run zero times, so achado = None also reaches the return.
    assert lines == [1, 2, 3, 4] and unresolved == [] and (3, 4) in data
    lines, unresolved, data = _slice("def ultimo(itens):\n    x = 0\n    for x in itens:\n        pass\n    return x\n", 5)
    assert lines == [1, 2, 3, 5] and unresolved == [] and {(2, 5), (3, 5)} <= data
