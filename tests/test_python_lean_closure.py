"""Keep attribute writers and relevant class members in Python context."""

import pytest

from anaconda_harness.slicing import _target_closure, dependency_rows


def _rows(source, name):
    result = _target_closure(source, name)
    assert result is not None
    return result[0]


def _lines(source, *needles):
    rows = source.splitlines()
    return {rows.index(needle) + 1 for needle in needles}


def _text(rows):
    return "\n".join(rows.values())


CONSTRUCTOR = ("ESCALA = 10\n"
              "OUTRO = 'FORA_MODULO'\n"
              "class Conta:\n"
              "    '''Conta simples.'''\n"
              "    def __init__(self, saldo,\n"
              "                 dono):\n"
              "        self.dono = dono + OUTRO\n"
              "        self.saldo = (saldo\n"
              "                      * ESCALA)\n"
              "        self.extra = 'FORA_EXTRA'\n"
              "    def ver(self):\n"
              "        return self.saldo\n")


def test_constructor_keeps_only_signature_and_statements_writing_the_read_attribute():
    rows = _rows(CONSTRUCTOR, "Conta.ver")
    expected = _lines(CONSTRUCTOR, "ESCALA = 10", "class Conta:", "    def __init__(self, saldo,",
                      "                 dono):", "        self.saldo = (saldo", "                      * ESCALA)",
                      "    def ver(self):", "        return self.saldo")
    assert set(rows) == expected
    assert "FORA" not in _text(rows) and "Conta simples" not in _text(rows)


BLOCKS = ("import contextlib\n"
          "class Motor:\n"
          "    def __init__(self):\n"
          "        self.modo = None\n"
          "    @contextlib.contextmanager\n"
          "    def ajustar(self, flag, itens):\n"
          "        aviso = 'FORA_AVISO'\n"
          "        if flag:\n"
          "            print('FORA_IF')\n"
          "            self.modo = 'A'\n"
          "        else:\n"
          "            print('FORA_ELSE')\n"
          "            self.modo = 'B'\n"
          "        for item in itens:\n"
          "            print('FORA_FOR')\n"
          "            with open(item) as f:\n"
          "                try:\n"
          "                    print('FORA_TRY')\n"
          "                    self.modo = f.read()\n"
          "                except OSError:\n"
          "                    print('FORA_EXCEPT')\n"
          "        yield aviso\n"
          "    def ler(self):\n"
          "        return self.modo\n")


def test_writer_inside_blocks_keeps_only_enclosing_headers_and_the_writes():
    rows = _rows(BLOCKS, "Motor.ler")
    expected = _lines(BLOCKS, "import contextlib", "class Motor:", "    def __init__(self):",
                      "        self.modo = None", "    @contextlib.contextmanager",
                      "    def ajustar(self, flag, itens):", "        if flag:", "            self.modo = 'A'",
                      "        else:", "            self.modo = 'B'", "        for item in itens:",
                      "            with open(item) as f:", "                try:",
                      "                    self.modo = f.read()", "    def ler(self):", "        return self.modo")
    assert set(rows) == expected
    assert "FORA" not in _text(rows)


def test_names_used_only_by_dropped_writer_statements_are_not_dependencies():
    source = ("def montar():\n    return 'FORA_HELPER'\n"
              "PADRAO = 3\n"
              "class Caixa:\n"
              "    def __init__(self):\n"
              "        self.cache = montar()\n"
              "        self.total = PADRAO\n"
              "    def soma(self):\n"
              "        return self.total\n")
    rows = _rows(source, "Caixa.soma")
    assert "PADRAO = 3" in rows.values()
    assert "FORA_HELPER" not in _text(rows) and "def montar():" not in rows.values()


def test_class_header_is_alone_unless_the_target_reads_class_attributes():
    source = ("@staticmethod\n"
              "def decorar(c):\n    return c\n"
              "@decorar\n"
              "class Regra:\n"
              "    '''FORA_DOC'''\n"
              "    LIMITE = 5\n"
              "    OUTRO = 'FORA_ATRIBUTO'\n"
              "    def alheio(self):\n        return 'FORA_METODO'\n"
              "    def checar(self, v):\n"
              "        return v < self.LIMITE\n")
    rows = _rows(source, "Regra.checar")
    assert {"@decorar", "class Regra:", "    LIMITE = 5", "    def checar(self, v):"} <= set(rows.values())
    assert "FORA" not in _text(rows)


def test_called_methods_stay_whole_and_module_state_is_only_its_statement():
    source = ("TAXA = 2\n"
              "def alheia():\n    return 'FORA'\n"
              "class Conta:\n"
              "    def _taxa(self, v):\n"
              "        base = v * TAXA\n"
              "        return base + 1\n"
              "    def total(self, v):\n"
              "        return self._taxa(v)\n")
    rows = _rows(source, "Conta.total")
    assert {"TAXA = 2", "        base = v * TAXA", "        return base + 1"} <= set(rows.values())
    assert "FORA" not in _text(rows)


def test_constructor_without_writes_of_the_read_attribute_stays_whole():
    source = ("class Lazy:\n"
              "    def __init__(self, **campos):\n"
              "        self.__dict__.update(campos)\n"
              "    def valor(self):\n"
              "        return self.preco\n")
    rows = _rows(source, "Lazy.valor")
    assert "        self.__dict__.update(campos)" in rows.values()


CLASS = ("import math\n"
          "BASE = 4\n"
          "class Pai:\n    pass\n"
          "class Medidor(Pai):\n"
          "    UNIDADE = 'cm'\n"
          "    ALHEIO = 'FORA_ATRIBUTO'\n"
          "    def __init__(self, valor):\n"
          "        self.valor = valor * BASE\n"
          "        self.outro = 'FORA_OUTRO'\n"
          "    def medir(self):\n"
          "        return math.ceil(self.valor)\n"
          "    def alheio(self):\n"
          "        return 'FORA_METODO'\n")


def test_dependency_class_with_members_brings_header_and_only_those_members():
    rows = dependency_rows(CLASS, "Medidor", members=frozenset({"medir", "UNIDADE"}))
    expected = _lines(CLASS, "import math", "BASE = 4", "class Pai:", "class Medidor(Pai):", "    UNIDADE = 'cm'",
                      "    def __init__(self, valor):", "        self.valor = valor * BASE", "    def medir(self):",
                      "        return math.ceil(self.valor)")
    assert expected <= rows.keys()
    assert "FORA" not in _text(rows)


def test_dependency_class_member_attribute_brings_only_its_writers():
    rows = dependency_rows(CLASS, "Medidor", members=frozenset({"valor"}))
    assert set(rows) == _lines(CLASS, "BASE = 4", "class Pai:", "    pass", "class Medidor(Pai):", "    def __init__(self, valor):",
                               "        self.valor = valor * BASE")
    assert dependency_rows(CLASS, "Medidor.valor") == rows


def test_dependency_class_without_members_or_with_unknown_member_keeps_the_whole_class():
    whole = dependency_rows(CLASS, "Medidor")
    assert "        return 'FORA_METODO'" in whole.values()
    assert dependency_rows(CLASS, "Medidor", members=frozenset({"inexistente"})) == whole
    assert dependency_rows(CLASS, "Medidor", members=None) == whole
    assert dependency_rows(CLASS, "Medidor.inexistente") == {}


@pytest.mark.parametrize("rows, day, other, key, sibling", [
    ("[[[], []], [[], []]]", "0", "1", "1", "0"),
    ("[{'tax': [], 'fee': []}, {'tax': [], 'fee': []}]", "1", "0", "'tax'", "'fee'"),
    ("{'today': [[], []], 'past': [[], []]}", "'today'", "'past'", "0", "1"),
    ("{'a': {'x': [], 'y': []}, 'b': {'x': [], 'y': []}}", "'b'", "'a'", "'y'", "'x'"),
])
@pytest.mark.parametrize("write", [
    "{slot}.append(7)",
    "charges = {slot}\ncharges.append(7)",
    "part = invoices[{day}]\ncharges = part[{key}]\ncharges.append(7)",
    "charges = {slot}\nappend = charges.append\nappend(7)",
    "def post(current, n): current.append(n)\npost({slot}, 7)",
    "def post(current, n): current.append(n)\ncharges = {slot}\npost(charges, 7)",
    "part = invoices[{day}]\npart[{key}].extend([7])",
])
@pytest.mark.parametrize("capture", ["direct", "snapshot", "default"])
def test_nested_mutations_keep_only_the_requested_literal_path(rows, day, other, key, sibling, write, capture):
    slot = f"invoices[{day}][{key}]"
    source = (f"invoices = {rows}\n"
              f"invoices[{day}][{sibling}].append(800)\n"
              f"invoices[{other}][{key}].append(900)\n"
              + write.format(slot=slot, day=day, key=key) + "\n")
    if capture == "direct":
        source += f"def due(): return sum({slot})\n"
    elif capture == "snapshot":
        source += f"saved = sum({slot})\n{slot}.append(400)\ndef due(): return saved\n"
    else:
        source += f"def due(amount=sum({slot})): return amount\n{slot}.append(400)\n"
    expected = {i: text for i, text in enumerate(source.splitlines(), 1)
                if all(marker not in text for marker in ("800", "900", "400"))}
    assert _rows(source, "due") == expected


@pytest.mark.parametrize("initial, lookup, selected", [
    ("[[], []]", "groups[-1]", "groups[1]"),
    ("[[], [], []]", "groups[-2]", "groups[1]"),
    ("{'tax': [], 'tip': []}", "groups.get('tax')", "groups['tax']"),
    ("{'tax': [], 'tip': []}", "groups.get('tax', [])", "groups['tax']"),
    ("{'tax': [], 'tip': []}", "groups[key]", "groups['tax']"),
    ("[[[], []]]", "groups[0][1]", "groups[0][1]"),
])
@pytest.mark.parametrize("through_method", [False, True])
def test_saved_item_and_bound_method_keep_the_original_receiver(initial, lookup, selected, through_method):
    source = f"groups = {initial}\n"
    if "key" in lookup:
        source += "key = 'tax'\n"
    source += f"current = {lookup}\n"
    if through_method:
        source += "emit = current.append\ncurrent = []\nemit(11)\n"
    else:
        source += "current.append(11)\ncurrent = []\n"
    source += f"current.append(900)\ndef due(): return sum({selected})\n"
    expected = {i: text for i, text in enumerate(source.splitlines(), 1)
                if text not in {"current = []", "current.append(900)"}}
    assert _rows(source, "due") == expected


@pytest.mark.parametrize("lookup", [
    "groups[-2]", "groups[0]", "groups[False]", "groups.copy()[0]", "groups[1].copy()",
])
def test_fresh_or_different_items_do_not_contribute_to_a_read(lookup):
    source = ("groups = [[], []]\n"
              f"current = {lookup}\n"
              "current.append(900)\n"
              "def due(): return sum(groups[1])\n")
    assert set(_rows(source, "due")) == {1, 4}


@pytest.mark.parametrize("expression", [
    "sum(groups[0][0])", "sum(groups[0][-2])", "sum(groups[0][False])",
    "sum(sum(item) for item in groups[0])", "sum(sum(item) for day in groups for item in day)",
])
def test_inner_mutations_reach_a_selected_value_and_whole_reads(expression):
    source = ("groups = [[[], []]]\n"
              "current = groups[0][0]\n"
              "current.append(13)\n"
              f"def due(): return {expression}\n")
    assert set(_rows(source, "due")) == {1, 2, 3, 4}


@pytest.mark.parametrize("expression", [
    "sum(day[0])", "sum(day[-2])", "sum(day[False])",
])
@pytest.mark.parametrize("when", ["before", "after"])
def test_alias_of_a_branch_does_not_consume_the_other_child(expression, when):
    write = "fees[0][1].append(900)\n"
    source = ("fees = [[[], []]]\n" + (write if when == "before" else "")
              + "day = fees[0]\n" + (write if when == "after" else "")
              + "day[0].append(5)\n" + f"def due(): return {expression}\n")
    assert _rows(source, "due") == {n: line for n, line in enumerate(source.splitlines(), 1)
                                    if "900" not in line}


@pytest.mark.parametrize("setup", [
    "key = 0\nif True:\n    key = 1\n    fees[key].append(900)",
    "key = 0\nfor key in [1]:\n    fees[key].append(900)",
    "key = 0\nkey = 1\ncurrent = fees[key]\ncurrent.append(900)",
    "old = fees[0]\nfees[0] = []\nold.append(900)",
    "current = fees[-1]\ncurrent.append(900)",
    "current = fees[0].copy()\ncurrent.append(900)",
])
def test_replaced_or_unproven_key_does_not_create_an_alias(setup):
    source = f"fees = [[], []]\n{setup}\ndef due(): return sum(fees[0])\n"
    assert "900" not in _text(_rows(source, "due"))


@pytest.mark.parametrize("lookup", ["groups.get('fee')", "groups.get('fee', [])", "groups.get('fee', None)"])
def test_mapping_get_keeps_original_slot_before_later_reads(lookup):
    source = ("groups = {'fee': [], 'other': []}\n"
              f"items = {lookup}\n"
              "items.append(17)\n"
              "total = sum(groups['fee'])\n"
              "items.append(900)\n"
              "def due(): return total\n")
    assert set(_rows(source, "due")) == {1, 2, 3, 4, 6}


@pytest.mark.parametrize("key", ["-1", "'tax'"])
def test_negative_dictionary_key_is_distinct_from_a_sequence_index(key):
    source = ("groups = {-1: [], 'tax': [], 1: []}\n"
              f"items = groups[{key}]\n"
              "items.append(17)\n"
              "groups[1].append(900)\n"
              f"def due(): return sum(groups[{key}])\n")
    assert set(_rows(source, "due")) == {1, 2, 3, 5}


@pytest.mark.parametrize("target", ["fees['today'][0]", "current[0]"])
@pytest.mark.parametrize("mutation", [
    "fees['today'][0].append(17)",
    "view = fees['today'][0]\nview.append(17)",
    "emit = fees['today'][0].append\nemit(17)",
    "def put(items, n): items.append(n)\nput(fees['today'][0], 17)",
])
@pytest.mark.parametrize("saved", [False, True])
def test_named_nested_collection_keeps_its_own_write_history(target, mutation, saved):
    source = ("current = [[], []]\nfees = {'today': current}\n"
              "fees['today'][1].append(900)\n" + mutation + "\n")
    expression = f"sum({target})"
    if saved:
        source += f"recorded = {expression}\nfees['today'][0].append(900)\n"
        expression = "recorded"
    source += f"def due(): return {expression}\n"
    assert _rows(source, "due") == {i: s for i, s in enumerate(source.splitlines(), 1) if "900" not in s}


@pytest.mark.parametrize("setup,query", [
    ("branch = fees[0]\nitems = [branch]", "items[0][0]"),
    ("branch = fees[0]\nitems = {'now': branch}", "items['now'][0]"),
    ("def pick(rows): return rows[0]\nitems = pick(fees)", "items[0]"),
    ("def pick(rows): return rows[0]\nitems = pick(rows=fees)", "items[0]"),
    ("def pick(rows): return rows[-1]\nitems = pick(fees)", "items[0]"),
])
def test_rewrapping_a_reference_does_not_require_every_child(setup, query):
    source = ("fees = [[[], []]]\nfees[0][1].append(900)\nfees[0][0].append(37)\n"
              + setup + f"\ndef due(): return sum({query})\n")
    assert _rows(source, "due") == {i: s for i, s in enumerate(source.splitlines(), 1) if "900" not in s}


@pytest.mark.parametrize("setup", [
    "emit = fees[0][0].append\nfees[0] = [[], []]\nemit(900)",
    "emit = fees[0][1].append\nemit(900)",
    "emit = fees[0][0].copy().append\nemit(900)",
    "emit = fees[0][0].append\nemit = [].append\nemit(900)",
])
def test_saved_nested_method_does_not_follow_replaced_or_different_items(setup):
    source = "fees = [[[], []]]\n" + setup + "\ndef due(): return sum(fees[0][0])\n"
    assert "900" not in _text(_rows(source, "due"))


def test_alias_stored_in_a_literal_can_still_be_consumed_by_another_element():
    source = ("current = [[], []]\ncurrent[1].append(47)\n"
              "fees = [current, sum(current[1])]\ndef due(): return fees[1]\n")
    assert set(_rows(source, "due")) == {1, 2, 3, 4}


def test_repeated_snapshots_share_the_latest_visible_prefix(monkeypatch):
    from anaconda_harness.python_closure import _ModuleClosure

    visits = 0
    original = _ModuleClosure.shared_dependencies

    def count_visits(self, *args, **kwargs):
        nonlocal visits
        visits += 1
        yield from original(self, *args, **kwargs)

    monkeypatch.setattr(_ModuleClosure, "shared_dependencies", count_visits)
    count = 64
    source = ("days = [" + "[[], []]," * count + "]\n"
              "days[0][0].append(9)\n"
              + "quantity = sum(sum(sum(row) for row in day) for day in days)\n" * count
              + "days[0][0].append(99)\ndef due(): return quantity\n")
    rows = _rows(source, "due")
    assert visits <= 10 * count
    assert 2 in rows and "99" not in _text(rows)
    assert source.splitlines()[-2] not in rows.values()


@pytest.mark.parametrize("rows, selected, other, keep, query", [
    ("[[[], []]]", "fees[0][0]", "fees[0][1]", "fees[0].copy()", "table[0]"),
    ("[[[], []]]", "fees[0][0]", "fees[0][1]", "[fees[0]]", "table[0][0]"),
    ("[[[], []]]", "fees[0][0]", "fees[0][1]", "{'recent': fees[-1]}", "table['recent'][0]"),
    ("{'a': [[], []]}", "fees['a'][1]", "fees['a'][0]", "fees['a'].copy()", "table[-1]"),
    ("[{'p': [], 'q': []}]", "fees[0]['p']", "fees[0]['q']", "[fees[0]]", "table[0]['p']"),
    ("{'a': {'p': [], 'q': []}}", "fees['a']['p']", "fees['a']['q']", "fees['a'].copy()", "table['p']"),
    ("[[], []]", "fees[1]", "fees[0]", "fees.copy()", "table[1]"),
])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("read", ["direct", "snapshot", "default"])
def test_shared_items_survive_shallow_copies_and_literal_repacking(rows, selected, other, keep, query, when, read):
    setup = f"table = {keep}\n"
    writes = f"unrelated = {other}\nunrelated.append(900)\nvalues = {selected}\nvalues.append(31)\n"
    source = f"fees = {rows}\n" + (setup + writes if when == "before" else writes + setup)
    if read == "direct":
        source += f"def due(): return sum({query})\n"
    elif read == "snapshot":
        source += f"amount = sum({query})\nvalues.append(400)\ndef due(): return amount\n"
    else:
        source += f"def due(amount=sum({query})): return amount\nvalues.append(400)\n"
    expected = {i: line for i, line in enumerate(source.splitlines(), 1)
                if "unrelated" not in line and "400" not in line}
    assert _rows(source, "due") == expected


@pytest.mark.parametrize("store, target", [
    ("[row, fees[0]]", "store[1][0]"),
    ("{'due': fees[0], 'other': row}", "store['due'][0]"),
    ("[row, [[], []]]", "store[-1][0]"),
])
@pytest.mark.parametrize("write", [
    "items.append(33)", "if True: items.append(33)", "receipt = items.append(33)",
])
def test_storing_a_named_leaf_does_not_consume_its_contents(store, target, write):
    source = ("items = []\nrow = [items, []]\nfees = [[[], []]]\n"
              f"store = {store}\n{write}\ndef due(): return sum({target})\n")
    rows = _rows(source, "due")
    assert {1, 2, 4, 6} <= rows.keys()
    assert 5 not in rows


@pytest.mark.parametrize("write", [
    "items.append(33)", "if True: items.append(33)", "receipt = items.append(33)",
    "emit = items.append\nemit(33)", "view = items\nview.append(33)",
])
@pytest.mark.parametrize("use", [
    "sum(store[0][0])", "sum(row[0])", "sum(items)", "sum(sum(cell) for cell in store[0])",
])
def test_named_leaf_still_contributes_to_reads_of_its_value(write, use):
    source = ("items = []\nrow = [items, []]\nfees = [[[], []]]\n"
              f"store = [row, fees[0]]\n{write}\ndef due(): return {use}\n")
    rows = _rows(source, "due")
    assert 1 in rows and "33" in _text(rows)


@pytest.mark.parametrize("setup", [
    "copy = fees[0].copy()\ncopy.append([900])",
    "copy = fees[0].copy()\ncopy[0] = []\ncopy[0].append(900)",
    "copy = fees[0][0].copy()\ncopy.append(900)",
    "copy = fees[0].copy()\ncopy[1].append(900)",
    "copy = fees[0].copy()\ncopy.clear()\ncopy.append([900])",
])
def test_a_shallow_copy_has_an_independent_outer_container(setup):
    source = f"fees = [[[], []]]\n{setup}\ndef due(): return sum(fees[0][0])\n"
    assert "900" not in _text(_rows(source, "due"))


@pytest.mark.parametrize("setup", ["fees[0].copy()", "fees[0]"])
def test_earlier_shallow_copy_keeps_writes_to_shared_descendants(setup):
    source = (f"fees = [[[], []]]\ncurrent = {setup}\ncurrent[0].append(4)\n"
              "fees[0][1].append(900)\ndef due(): return sum(fees[0][0])\n")
    assert set(_rows(source, "due")) == {1, 2, 3, 5}


def test_mixed_reference_and_value_in_one_literal_keeps_the_value_read():
    source = ("items = []\nitems.append(4)\n"
              "row = [items, sum(items)]\nstore = [row, []]\ndef due(): return store[0][1]\n")
    assert set(_rows(source, "due")) == {1, 2, 3, 4, 5}


@pytest.mark.parametrize("row, selected, other", [
    ("[items, []]", "row[0]", "row[1]"),
    ("{'tax': items, 'tip': []}", "row['tax']", "row['tip']"),
])
@pytest.mark.parametrize("write", ["items.append(7)", "alias = items\nalias.append(7)"])
@pytest.mark.parametrize("read", ["selected", "other", "both", "snapshot", "default", "outside"])
def test_named_item_writes_follow_the_reader_not_the_holder(row, selected, other, write, read):
    source = f"items = []\n{write}\nrow = {row}\n"
    if read == "snapshot":
        source += f"saved = sum({selected})\nitems.append(900)\ndef due(): return saved\n"
    elif read == "default":
        source += f"def due(saved=sum({selected})): return saved\nitems.append(900)\n"
    else:
        value = {"selected": f"sum({selected})", "other": f"sum({other})",
                 "both": f"sum({other}) + sum({selected})", "outside": f"sum({other}) + sum(items)"}[read]
        source += f"def due(): return {value}\n"
    rows = _rows(source, "due")
    assert "items = []" in rows.values() and f"row = {row}" in rows.values()
    assert ("append(7)" in _text(rows)) == (read != "other")
    assert ("alias = items" in rows.values()) == ("alias =" in write and read != "other")
    assert "900" not in _text(rows)


@pytest.mark.parametrize("query", ["sum(row[0])", "sum(row[0].values())"])
def test_subscript_assignment_reaches_a_selected_named_item(query):
    initial = "{}" if "values" in query else "[0]"
    source = f"items = {initial}\nrow = [items, []]\nitems[0] = 18\ndef due(): return {query}\n"
    assert set(_rows(source, "due")) == {1, 2, 3, 4}


@pytest.mark.parametrize("writer", ["fees", "table"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("copy", ["fees.copy()", "fees[0].copy()"])
def test_both_sides_of_a_shallow_copy_share_inner_mutations(writer, when, copy):
    table = "table[0]" if copy == "fees.copy()" else "table"
    original = "fees[0]"
    target, read = (original, table) if writer == "fees" else (table, original)
    write = f"{target}[1].append(900)\n{target}[0].append(4)\n"
    setup = f"table = {copy}\n"
    if when == "before" and writer == "fees":
        setup = write + setup
    else:
        setup += write
        if when == "before":
            setup += "table = None\n"
    source = f"fees = [[[], []]]\n{setup}def due(): return sum({read}[0])\n"
    rows = _rows(source, "due")
    assert "(4)" in _text(rows) and "900" not in _text(rows)
    assert f"table = {copy}" in rows.values()


@pytest.mark.parametrize("initial, key", [("[items, []]", "0"), ("{'due': items, 'old': []}", "'due'")])
@pytest.mark.parametrize("setup, container", [
    ("saved = (row,)", "saved[0]"),
    ("def identity(arg): return arg\nsaved = identity(row)", "saved"),
    ("def identity(*, arg): return arg\nsaved = identity(arg=row)", "saved"),
    ("enabled = True\nsaved = row if enabled else None", "saved"),
    ("saved = [row, 2]\nsaved.pop()", "saved[0]"),
    ("copy = row.copy()\nsaved = copy if len(copy) else None", "saved"),
    ("def select(data): return data if data else None\nsaved = select(row)", "saved"),
    ("saved = [row]*2", "saved[1]"),
    ("saved = [row]\nselected = saved[0] if len(saved) else None", "selected"),
])
@pytest.mark.parametrize("read", ["direct", "saved"])
def test_saved_references_keep_subsequent_writes_to_named_items(initial, key, setup, container, read):
    source = f"items = []\nrow = {initial}\n{setup}\nitems.append(37)\n"
    expression = f"sum({container}[{key}])"
    if read == "saved":
        source += f"amount = {expression}\n"
        expression = "amount"
    source += f"def due(): return {expression}\n"
    assert _rows(source, "due") == dict(enumerate(source.splitlines(), 1))


@pytest.mark.parametrize("setup, container", [
    ("saved = (row,)", "saved[0]"),
    ("def identity(arg): return arg\nsaved = identity(row)", "saved"),
    ("def identity(*, arg): return arg\nsaved = identity(arg=row)", "saved"),
    ("def identity(arg, n): return arg\nsaved = identity(row, 7)", "saved"),
])
@pytest.mark.parametrize("direction", ["alias", "original"])
def test_known_references_read_only_one_named_item(setup, container, direction):
    writer, reader = ("row", container) if direction == "alias" else (container, "row")
    source = ("items = []\nitems.append(900)\nrow = [items, []]\n" + setup + "\n"
              + f"{writer}[1].append(37)\namount = sum({reader}[1])\n"
              + f"{writer}[1].append(800)\ndef due(): return amount\n")
    expected = {i: s for i, s in enumerate(source.splitlines(), 1) if "900" not in s and "800" not in s}
    assert _rows(source, "due") == expected


@pytest.mark.parametrize("setup, container", [
    ("def hold(value): return value", "hold(row)"),
    ("def hold(*, part): return part", "hold(part=row)"),
    ("def hold(): return row", "hold()"),
    ("index = -1\nsaved = [[], row]", "saved[index]"),
    ("index = 'new'\nsaved = {'new': row}", "saved[index]"),
    ("index = 1\nindex = 0\nsaved = [row, []]", "saved[index]"),
    ("active = True\nsaved = row if active else None", "saved"),
    ("active = False\nsaved = None if active else row", "saved"),
    ("saved = [row, 42]\nsaved.pop()", "saved[0]"),
    ("saved = [row, 42, 19]\nsaved.pop()\nsaved.pop()", "saved[-1]"),
])
@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("read", ["sum", "len"])
def test_indexed_snapshot_does_not_read_other_slots_or_later_writes(setup, container, slot, read):
    source = (f"items = []\nrow = [items, []]\n{setup}\nitems.append(19)\n"
              f"amount = {read}({container}[{slot}])\nitems.append(900)\ndef due(): return amount\n")
    rows = _rows(source, "due")
    assert "items = []" in rows.values() and "row = [items, []]" in rows.values()
    assert all(line in rows.values() for line in setup.splitlines())
    assert ("items.append(19)" in rows.values()) == (slot == 0)
    assert "900" not in _text(rows)


@pytest.mark.parametrize("setup, expression", [
    ("slot = 0\nvalues = [row, [[], []]]", "sum(values[slot][0])"),
    ("def hold(): return row", "sum(hold()[0]) + sum(hold()[1])"),
    ("def hold(arg): return arg", "sum(hold(row)[0]) + sum(hold(row)[1])"),
    ("def hold(): return row\nother = hold()", "sum(other[0])"),
    ("def hold(*, arg): return arg", "sum(hold(arg=row)[0])"),
    ("active = bool(1)\nsaved = row if active else None", "sum(saved[0])"),
    ("saved = [1, row, 3]\nsaved.pop(0)", "sum(saved[0][0])"),
    ("saved = [row, 1]\nsaved.pop()\nsaved.append([[], []])", "sum(saved[0][0])"),
])
def test_nested_snapshot_never_drops_a_relevant_write(setup, expression):
    source = (f"items = []\nrow = [items, []]\n{setup}\nitems.append(81)\n"
              f"amount = {expression}\ndef due(): return amount\n")
    assert _rows(source, "due") == dict(enumerate(source.splitlines(), 1))


def test_snapshot_and_a_later_global_call_see_different_values():
    source = ("items = []\nrow = [items, []]\ndef hold(): return row\n"
              "amount = sum(hold()[0])\nitems.append(2)\n"
              "def due(): return amount + sum(hold()[0])\n")
    assert _rows(source, "due") == dict(enumerate(source.splitlines(), 1))


@pytest.mark.parametrize("consumer", ["sum(ledger.values())", "sorted(ledger.keys())", "tuple(ledger.items())"])
@pytest.mark.parametrize("setup", [
    "alias = ledger\nfor n in (7,):\n    alias.update({2: n})",
    "put = ledger.update\nput({2: 7})",
    "def put(dst): dst.update({2: 7})\nput(ledger)",
])
@pytest.mark.parametrize("when", ["stored", "default"])
def test_consuming_a_mapping_view_preserves_setup_until_the_read(consumer, setup, when):
    later = "for n in (99,):\n    ledger.update({3: n})\n"
    target = (f"cost = {consumer}\n{later}def due(): return cost\n" if when == "stored"
              else f"def due(cost={consumer}): return cost\n{later}")
    source = f"ledger = {{1: 4}}\n{setup}\n" + target
    expected = {i: line for i, line in enumerate(source.splitlines(), 1)
                if line not in later.splitlines()}
    assert _rows(source, "due") == expected


@pytest.mark.parametrize("consumer", ["sum(ledger.values())", "list(ledger.keys())", "tuple(ledger.items())"])
def test_mapping_view_does_not_take_a_different_mappings_writes(consumer):
    source = ("ledger = {1: 4}\nother = ledger.copy()\nfor n in (7,):\n    other.update({2: n})\n"
              f"amount = {consumer}\ndef due(): return amount\n")
    assert set(_rows(source, "due")) == {1, 5, 6}


@pytest.mark.parametrize("definition", [
    "def due(values=ledger.values()): return sum(values)",
    "def due(cost=sum(ledger.values())): return cost + sum(ledger.values())",
    "def due(cost=sum(ledger.values()), items=ledger): return cost + len(items)",
    "def sum(view): return view\ndef due(values=sum(ledger.values())): return len(values)",
])
def test_a_live_mapping_view_still_observes_writes_after_a_default(definition):
    source = f"ledger = {{1: 4}}\n{definition}\nfor n in (7,):\n    ledger.update({{2: n}})\n"
    assert "    ledger.update({2: n})" in _rows(source, "due").values()
