"""Fechamento Python enxuto: escritores de atributo e membros de classe recortados por statement."""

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


CONSTRUTOR = ("ESCALA = 10\n"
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
    rows = _rows(CONSTRUTOR, "Conta.ver")
    expected = _lines(CONSTRUTOR, "ESCALA = 10", "class Conta:", "    def __init__(self, saldo,",
                      "                 dono):", "        self.saldo = (saldo", "                      * ESCALA)",
                      "    def ver(self):", "        return self.saldo")
    assert set(rows) == expected
    assert "FORA" not in _text(rows) and "Conta simples" not in _text(rows)


BLOCOS = ("import contextlib\n"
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
    rows = _rows(BLOCOS, "Motor.ler")
    expected = _lines(BLOCOS, "import contextlib", "class Motor:", "    def __init__(self):",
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


CLASSE = ("import math\n"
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
    rows = dependency_rows(CLASSE, "Medidor", membros=frozenset({"medir", "UNIDADE"}))
    expected = _lines(CLASSE, "import math", "BASE = 4", "class Pai:", "class Medidor(Pai):", "    UNIDADE = 'cm'",
                      "    def __init__(self, valor):", "        self.valor = valor * BASE", "    def medir(self):",
                      "        return math.ceil(self.valor)")
    assert expected <= rows.keys()
    assert "FORA" not in _text(rows)


def test_dependency_class_member_attribute_brings_only_its_writers():
    rows = dependency_rows(CLASSE, "Medidor", membros=frozenset({"valor"}))
    assert set(rows) == _lines(CLASSE, "BASE = 4", "class Pai:", "    pass", "class Medidor(Pai):", "    def __init__(self, valor):",
                               "        self.valor = valor * BASE")
    assert dependency_rows(CLASSE, "Medidor.valor") == rows


def test_dependency_class_without_members_or_with_unknown_member_keeps_the_whole_class():
    whole = dependency_rows(CLASSE, "Medidor")
    assert "        return 'FORA_METODO'" in whole.values()
    assert dependency_rows(CLASSE, "Medidor", membros=frozenset({"inexistente"})) == whole
    assert dependency_rows(CLASSE, "Medidor", membros=None) == whole
    assert dependency_rows(CLASSE, "Medidor.inexistente") == {}
