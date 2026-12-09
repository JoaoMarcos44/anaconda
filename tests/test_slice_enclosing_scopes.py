from anaconda_harness.slicing import slice_text


def _slice(source, line):
    part = slice_text(source, line)
    return [row["line"] for row in part["lines"]], part["graph"]["unresolved_names"]


def _graph(source, line):
    return slice_text(source, line)["graph"]


def test_free_name_resolves_to_enclosing_function_definition():
    source = ("def externo():\n    taxa = 2\n    ruido = 9\n    def interno(v):\n"
              "        return v * taxa\n    return interno\n")
    assert _slice(source, 5) == ([1, 2, 4, 5], [])


def test_free_name_resolves_to_enclosing_function_parameter():
    source = "def externo(taxa, ruido):\n    def interno(v):\n        return v * taxa\n    return interno\n"
    assert _slice(source, 3) == ([1, 2, 3], [])


def test_enclosing_definition_after_inner_function_is_found():
    source = "def externo():\n    def interno(v):\n        return v * taxa\n    taxa = 2\n    return interno\n"
    assert _slice(source, 3) == ([1, 2, 3, 4], [])


def test_enclosing_function_shadows_module_definition():
    source = ("taxa = 7\n\ndef externo():\n    taxa = 2\n    def interno(v):\n"
              "        return v * taxa\n    return interno\n")
    assert _slice(source, 6) == ([3, 4, 5, 6], [])


def test_all_definitions_in_enclosing_function_are_origins():
    source = ("def f(c):\n    taxa = 1\n    if c:\n        taxa = 2\n    def g():\n"
              "        return taxa\n    taxa = 3\n    return g\n")
    assert _slice(source, 6) == ([1, 2, 3, 4, 5, 6, 7], [])


def test_two_levels_of_nesting():
    source = ("def f():\n    taxa = 2\n    def g():\n        def h():\n"
              "            return taxa\n        return h\n    return g\n")
    assert _slice(source, 5) == ([1, 2, 3, 4, 5], [])


def test_middle_function_shadows_outer_function():
    source = ("def f():\n    taxa = 2\n    def g():\n        taxa = 5\n        def h():\n"
              "            return taxa\n        return h\n    return g\n")
    assert _slice(source, 6) == ([1, 3, 4, 5, 6], [])


def test_sibling_function_local_does_not_leak():
    source = ("def externo():\n    def a():\n        taxa = 1\n    def b():\n"
              "        return taxa\n    return b\n")
    assert _slice(source, 5) == ([1, 4, 5], ["taxa"])


def test_local_shadows_enclosing_definition():
    source = ("def externo():\n    taxa = 2\n    def interno(v):\n        taxa = 10\n"
              "        return v * taxa\n    return interno\n")
    assert _slice(source, 5) == ([1, 3, 4, 5], [])


def test_local_read_before_assignment_does_not_look_outward():
    # Python raises UnboundLocalError here: the enclosing taxa is not visible.
    source = ("def externo():\n    taxa = 2\n    def interno():\n        y = taxa * 2\n"
              "        taxa = 3\n        return y\n    return interno\n")
    assert _slice(source, 4) == ([1, 3, 4], ["taxa"])


def test_function_local_on_one_branch_does_not_fall_back_to_module():
    source = "taxa = 7\n\ndef f(c):\n    if c:\n        taxa = 1\n    return taxa\n"
    assert _slice(source, 6) == ([3, 4, 5, 6], ["taxa"])


def test_augmented_assignment_without_declaration_is_local():
    source = "total = 0\n\ndef somar(v):\n    total += v\n    return total\n"
    assert _slice(source, 5) == ([3, 4, 5], ["total"])


def test_global_declaration_skips_enclosing_function_and_is_selected():
    source = ("taxa = 7\n\ndef externo():\n    taxa = 2\n    def interno(v):\n        global taxa\n"
              "        return v * taxa\n    return interno\n")
    assert _slice(source, 7) == ([1, 3, 5, 6, 7], [])
    graph = _graph(source, 7)
    declaration = next(n for n in graph["nodes"] if n["line"] == 6)
    assert declaration["type"] == "Global"
    assert {e["kind"] for e in graph["edges"] if declaration["id"] in (e["from"], e["to"])} <= {
        "contains", "controls", "data", "flow"}
    assert any(e["from"] == declaration["id"] and e["kind"] == "data" for e in graph["edges"])


def test_global_declaration_without_module_definition_is_unresolved():
    source = "def f():\n    global taxa\n    return taxa\n"
    assert _slice(source, 3) == ([1, 2, 3], ["taxa"])


def test_nonlocal_declaration_resolves_in_enclosing_function_and_is_selected():
    source = ("def externo():\n    total = 0\n    def somar(v):\n        nonlocal total\n"
              "        total += v\n        return total\n    return somar\n")
    assert _slice(source, 6) == ([1, 2, 3, 4, 5, 6], [])
    graph = _graph(source, 6)
    declaration = next(n for n in graph["nodes"] if n["line"] == 4)
    assert declaration["type"] == "Nonlocal"
    assert any(e["from"] == declaration["id"] and e["kind"] == "data" for e in graph["edges"])


def test_nonlocal_declaration_not_selected_when_not_used_for_resolution():
    source = ("def externo():\n    total = 0\n    def somar(v):\n        nonlocal total\n"
              "        total = v\n        return total\n    return somar\n")
    assert _slice(source, 6) == ([1, 3, 5, 6], [])


def test_global_in_enclosing_function_resolves_to_module():
    source = ("taxa = 7\ndef f():\n    global taxa\n    taxa = 2\n    def g():\n"
              "        return taxa\n    return g\n")
    assert _slice(source, 6) == ([1, 2, 5, 6], [])


def test_nonlocal_in_middle_function_continues_outward():
    source = ("def f():\n    taxa = 1\n    def g():\n        nonlocal taxa\n        def h():\n"
              "            return taxa\n        return h\n    return g\n")
    assert _slice(source, 6) == ([1, 2, 3, 5, 6], [])


def test_free_name_without_any_binding_falls_back_to_module_or_unresolved():
    source = "taxa = 7\n\ndef f():\n    def g():\n        return taxa + outro\n    return g\n"
    assert _slice(source, 5) == ([1, 3, 4, 5], ["outro"])


def test_method_does_not_see_class_attribute():
    source = "taxa = 7\n\nclass Livro:\n    taxa = 2\n    def aplicar(self, v):\n        return v * taxa\n"
    assert _slice(source, 6) == ([1, 3, 5, 6], [])


def test_method_skips_class_and_finds_enclosing_function():
    source = ("def fabrica():\n    taxa = 3\n    class Livro:\n        taxa = 5\n        def aplicar(self, v):\n"
              "            return v * taxa\n    return Livro\n")
    assert _slice(source, 6) == ([1, 2, 3, 5, 6], [])


def test_class_body_reads_enclosing_function_variable():
    source = "def fabrica():\n    taxa = 3\n    class Livro:\n        valor = taxa * 2\n    return Livro\n"
    assert _slice(source, 4) == ([1, 2, 3, 4], [])


def test_class_bound_name_goes_to_module_skipping_enclosing_function():
    source = ("taxa = 7\ndef fabrica():\n    taxa = 3\n    class Livro:\n        taxa = taxa + 1\n"
              "    return Livro\n")
    assert _slice(source, 5) == ([1, 2, 4, 5], [])


def test_class_body_global_declaration():
    source = ("taxa = 7\ndef f():\n    taxa = 2\n    class C:\n        global taxa\n        valor = taxa\n"
              "    return C\n")
    assert _slice(source, 6) == ([1, 2, 4, 5, 6], [])


def test_class_body_nonlocal_declaration():
    source = ("def f():\n    taxa = 2\n    class C:\n        nonlocal taxa\n        valor = taxa\n"
              "    return C\n")
    assert _slice(source, 5) == ([1, 2, 3, 4, 5], [])


def test_module_level_read_is_unchanged():
    assert _slice("def g():\n    taxa = 1\n\nvalor = taxa\n", 4) == ([4], ["taxa"])
