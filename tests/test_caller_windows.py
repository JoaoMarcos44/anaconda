"""Caller windows, neighboring statements and evidence under a byte budget."""
import pytest

from tests.session_support import _session


@pytest.mark.parametrize("target, statement, start, end", [
    ("total()", "from .a import total", "total(", ")"),
    ("método `Conta.total`", "from .a import Conta as Caixa", "Caixa(", ").total()"),
    ("método `Conta.total`", "from .a import Conta as Caixa", "Caixa(", ").total(\n"
     "        taxa=1,\n        dia=2,\n        mes=3,\n        ano=2026,\n        ajuste=4,\n    )"),
])
def test_long_python_call_keeps_the_callee_and_tail_within_six_rows(
    tmp_path, monkeypatch, target, statement, start, end
):
    options = "".join(f"        opcao_{i}={i},\n" for i in range(1, 8))
    files = {
        "src/a.py": ("def total(**options): return options['valor']\n"
                     "class Conta:\n    def __init__(self, **options): self.options = options\n"
                     "    def total(self, **kwargs): return self.options['valor']\n" + "# filler\n" * 100),
        "src/b.py": (f"{statement}\n\ndef emitir_nota():\n    return {start}\n"
                     f"{options}        valor=42,\n    {end}\n"),
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Confira {target} em src/a.py"
    ask(question, budget=2400)
    ask(f"{question} para emitir_nota", budget=2400)
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert len([n for n in rows if n >= 4]) <= 6
    assert f"return {start}" in sent[-1] and "opcao_5" not in sent[-1]
    assert ("ajuste=4" if "ajuste" in end else "valor=42") in sent[-1]
    if start == "Caixa(":
        assert ").total(" in sent[-1] and statement in sent[-1]
    assert confirm.call_count == 2 and len(chat.history) == 1


@pytest.mark.parametrize("last", ["2", "'á'", "'\u200b'"])
def test_long_call_fits_the_original_numbered_window(tmp_path, monkeypatch, last):
    question = "Confira total() em src/a.py para emitir_nota"
    prefix = "from .a import total\n\ndef emitir_nota():\n    return total(\n" + "        1,\n" * 4
    # The closing ')' costs the same as the comma on line 9 of the longer call.
    files = {"src/a.py": "def total(*items): return len(items)\n", "src/b.py": prefix + "        1)\n"}
    short = tmp_path / "short"
    short.mkdir()
    _, ask, _, _ = _session(short, monkeypatch, files)
    baseline = ask(question)
    assert baseline["selected"] == ["src/a.py", "src/b.py"]

    files["src/b.py"] = prefix + "        1,\n" * 3 + f"        {last},\n    )\n"
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask(question, budget=baseline["prompt_bytes"])
    assert result["selected"] == baseline["selected"]
    assert result["prompt_bytes"] <= baseline["prompt_bytes"]
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert {4, 12, 13} <= set(rows)
    assert "return total(" in sent[-1] and "13|    )" in sent[-1]


def test_long_last_argument_does_not_displace_the_caller(tmp_path, monkeypatch):
    literal = "á" * 400
    files = {
        "src/a.py": "def total(*args): return len(args)\n",
        "src/b.py": ("from .a import total\ndef emitir_nota():\n    return total(\n"
                     + "        1,\n" * 7 + f"        '{literal}',\n    )\n"),
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask("Confira total() em src/a.py para emitir_nota", budget=2400)
    assert result["selected"] == ["src/a.py", "src/b.py"]
    assert "return total(" in sent[-1] and literal not in sent[-1]
    assert 12 in dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]


@pytest.mark.parametrize("budget", [2400, 16000])
def test_caller_import_keeps_only_the_used_alias_across_turns(tmp_path, monkeypatch, budget):
    names = [f"codigo_auxiliar_{i:03}" for i in range(100)]
    files = {
        "src/a.py": "def total(): return 17\n" + "".join(f"{name} = 0\n" for name in names),
        "src/b.py": ("from .a import (\n" + "".join(f"    {name},\n" for name in names)
                     + "    total as somar,\n    total as calcular,\n)\n\n"
                       "def emitir_nota():\n    return somar() + 2\n\n"
                       "def fechar_caixa():\n    return calcular() + 9\n"),
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask("Confira total() em src/a.py", budget=budget)
    for caller, alias, rows in [
        ("emitir_nota", "somar", (1, 102, 104, 106, 107)),
        ("fechar_caixa", "calcular", (1, 103, 104, 109, 110)),
    ]:
        result = ask(f"E total() para {caller}?", budget=budget)
        assert result["selected"] == ["src/a.py", "src/b.py"]
        assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == rows
        assert f"total as {alias}" in sent[-1] and f"return {alias}()" in sent[-1]
        assert "codigo_auxiliar" not in sent[-1] and len(chat.history) == 1
    assert confirm.call_count == 3


@pytest.mark.parametrize("budget", [2400, 32000])
@pytest.mark.parametrize("position", ["import", "signature", "after"])
def test_caller_comments_do_not_displace_code(tmp_path, monkeypatch, position, budget):
    comments = "    # anotação sobre outro cálculo\n" * 100
    source = ("from .a import (\n" + (comments if position == "import" else "")
              + "    total as somar,\n)\n\nasync def emitir_nota(\n    itens,\n):\n"
              + (comments if position == "signature" else "") + "    valor = somar(itens)\n"
              + ("    # " + "anotação " * 300 + "\n" if position == "after" else "") + "    return valor\n")
    files = {"src/a.py": "def total(itens): return sum(itens)\n", "src/b.py": source}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask("Confira total() em src/a.py para emitir_nota", budget=budget)
    assert result["selected"] == ["src/a.py", "src/b.py"]
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert rows == tuple(n for n, text in enumerate(source.splitlines(), 1) if text and "#" not in text)
    assert "anotação" not in sent[-1]
    assert "total as somar" in sent[-1] and "valor = somar(itens)" in sent[-1] and "return valor" in sent[-1]


def test_python_caller_keeps_literal_hashes_and_inline_comments(tmp_path, monkeypatch):
    source = ('\ufefffrom .a import total as calcular\r\n'
              'def emitir_nota():\r\n    # fora\r\n    return calcular("""loja\r\n'
              '# conteúdo do texto\r\nfim""")  # unidade\r\n')
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, {
        "src/a.py": "def total(itens): return len(itens)\n", "src/b.py": source,
    })
    ask("Confira total() em src/a.py para emitir_nota")
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 4, 5, 6)
    assert "# conteúdo do texto" in sent[-1] and "# unidade" in sent[-1] and "# fora" not in sent[-1]


def test_trace_caller_comments_do_not_displace_frame(tmp_path, monkeypatch):
    source = "def emitir_nota():\n" + "    # fora\n" * 180 + "    return total()\n"
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, {
        "src/a.py": "def total():\n    return 17\n", "src/b.py": source,
    })
    ask('File "src/b.py", line 182, in emitir_nota\nFile "src/a.py", line 2, in total', budget=2400)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 182)
    assert "182|    return total()" in sent[-1] and "# fora" not in sent[-1]


@pytest.mark.parametrize("large_first", [True, False])
def test_oversized_caller_does_not_displace_another_caller(tmp_path, monkeypatch, large_first):
    files = {
        "src/a.py": "def total(itens): return len(itens)\n",
        "src/b.py": "from .a import total\ndef emitir_nota(): return total('" + "x" * 900 + "')\n",
        "src/c.py": "from .a import total\ndef fechar_caixa(): return total('dia')\n",
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    names = "emitir_nota e fechar_caixa" if large_first else "fechar_caixa e emitir_nota"
    result = ask(f"Confira total() em src/a.py para {names}", budget=2400)
    assert result["selected"] == ["src/a.py", "src/c.py"]
    assert dict(confirm.call_args.args[0].lines_by_path)["src/c.py"] == (2,)
    assert "total('dia')" in sent[-1] and "xxx" not in sent[-1]


def test_growing_question_drops_only_the_last_caller(tmp_path, monkeypatch):
    files = {
        "src/a.py": "def total(): return 17\n",
        "src/b.py": "from .a import total\ndef emitir_nota(): return total() + 2\n",
        "src/c.py": "from .a import total\ndef fechar_caixa(): return total() + 9\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    first = "Confira total() em src/a.py para emitir_nota e fechar_caixa"
    full = ask(first, budget=2700)
    assert full["selected"] == list(files)
    approved = chat.context
    # The full set is one byte too large. The first caller alone still fits.
    padding = 2700 - full["prompt_bytes"] + len(first.encode()) + 1
    result = ask("x" * padding, budget=2700)
    assert result["selected"] == ["src/a.py", "src/b.py"]
    assert "total() + 2" in sent[-1] and "total() + 9" not in sent[-1]
    assert chat.context is approved and confirm.call_count == 1
    assert ask("E agora?", budget=2700)["selected"] == list(files)


@pytest.mark.parametrize("target, expression", [
    ("total()", "loja.preco.total()"),
    ("método `Conta.total`", "loja.preco.Conta.total()"),
    ("método `Conta.total`", "loja.preco.Conta().total()"),
])
@pytest.mark.parametrize("local", [False, True])
def test_dotted_import_keeps_the_right_origin_with_the_call(tmp_path, monkeypatch, target, expression, local):
    imports = "import loja.preco\nimport loja.outro\n"
    source = ("def emitir_nota():\n    " + imports.replace("\n", "\n    ") if local
              else imports + "def emitir_nota():\n    ")
    definitions = ("def total(): return 17\nclass Conta:\n    @staticmethod\n    def total(): return 23\n"
                   + "# fora\n" * 60)
    files = {
        "src/loja/preco.py": definitions,
        "src/loja/outro.py": definitions.replace("17", "98").replace("23", "99"),
        "src/venda.py": source + f"return {expression}\n",
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask(f"Confira {target} em src/loja/preco.py para emitir_nota", budget=2400)
    assert result["selected"] == ["src/loja/preco.py", "src/venda.py"]
    assert "import loja.preco" in sent[-1] and "import loja.outro" not in sent[-1]
    assert f"return {expression}" in sent[-1]
    assert len(dict(confirm.call_args.args[0].lines_by_path)["src/venda.py"]) == 3


@pytest.mark.parametrize("code", [
    "def emitir_nota(loja): return loja.preco.total()\n",
    "def emitir_nota(): return loja.total()\n",
    "def emitir_nota(): return loja.outro.total()\n",
    "def emitir_nota(): return [loja.preco.total() for loja in itens]\n",
    "def emitir_nota():\n    import loja.outro\n    return loja.preco.total()\n",
    "def emitir_nota():\n    return loja.preco.total()\n    import loja.preco\n",
    "def emitir_nota():\n    loja.preco = outra\n    return loja.preco.total()\n",
    "loja.preco = outra\ndef emitir_nota(): return loja.preco.total()\n",
    "loja.preco.total = outra\ndef emitir_nota(): return loja.preco.total()\n",
    "def emitir_nota():\n    loja.preco.total = outra\n    return loja.preco.total()\n",
])
def test_unproven_dotted_import_never_adds_a_caller(tmp_path, monkeypatch, code):
    files = {
        "src/loja/preco.py": "def total(): return 17\n",
        "src/loja/outro.py": "def total(): return 99\n",
        "src/venda.py": "import loja.preco\n" + code,
    }
    _, ask, _, _ = _session(tmp_path, monkeypatch, files)
    result = ask("Confira total() em src/loja/preco.py para emitir_nota")
    assert result["selected"] == ["src/loja/preco.py"]


@pytest.mark.parametrize("statement", ["loja.preco.Conta.total = outra", "loja.preco.Conta = Outra"])
def test_dotted_class_caller_rejects_replaced_members(tmp_path, monkeypatch, statement):
    files = {
        "src/loja/preco.py": "class Conta:\n    def total(self): return 17\n",
        "src/venda.py": f"import loja.preco\n{statement}\ndef emitir_nota(): return loja.preco.Conta().total()\n",
    }
    _, ask, _, _ = _session(tmp_path, monkeypatch, files)
    result = ask("Confira método `Conta.total` em src/loja/preco.py para emitir_nota")
    assert result["selected"] == ["src/loja/preco.py"]


@pytest.mark.parametrize("literal", ["x" * 2300, "字" * 900, "🍏" * 650], ids=["ascii", "cjk", "emoji"])
@pytest.mark.parametrize("used", [False, True], ids=["unrelated", "referenced"])
def test_oversized_neighbor_cannot_displace_the_call_or_its_result(tmp_path, monkeypatch, literal, used):
    suffix = " + len(message)" if used else ""
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    message = '{literal}'\n    return amount{suffix}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 5)
    assert "amount = fee()" in sent[-1] and "…\n5|    return amount" in sent[-1]
    assert literal not in sent[-1]
    assert ask(question, budget=16000)["selected"] == list(files)
    assert (literal in sent[-1]) is used


def test_caller_literal_reduction_preserves_the_call_and_other_statements_on_the_line(tmp_path, monkeypatch):
    literal = "字" * 900
    caller = ("from .a import total\ndef checkout():\n"
              f"    message = '{literal}'; amount = total()\n    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == ["src/a.py"]
    assert "def checkout" not in sent[-1]
    assert ask(question, budget=16000)["selected"] == list(files)
    assert literal in sent[-1] and "amount = total()" in sent[-1]


def test_compact_caller_is_used_before_dropping_the_approved_import_or_call(tmp_path, monkeypatch):
    literal = "🍏" * 650
    caller = ("from src import price\ndef checkout():\n    amount = price()\n"
              f"    unit = '{literal}'\n    return amount, unit\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller,
             "src/__init__.py": "from .a import total as price\n"}
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    first = ask(question, budget=6000)
    assert set(first["selected"]) == set(files) and literal in sent[-1]
    approved = chat.context
    padding = 6000 - first["prompt_bytes"] + len(question.encode()) + 1
    assert set(ask("x" * padding, budget=6000)["selected"]) == set(files)
    assert "amount = price()" in sent[-1] and "import total as price" in sent[-1]
    assert literal not in sent[-1] and "return amount, unit" in sent[-1]
    assert set(ask("Why?", budget=6000)["selected"]) == set(files)
    assert literal in sent[-1] and chat.context is approved and confirm.call_count == 1


def test_compact_caller_respects_the_actual_size_of_the_surrounding_code(tmp_path, monkeypatch):
    literal = "Δ" * 320
    caller = ("from .a import total\ndef checkout():\n    amount = total()\n"
              f"    label = '{literal}'\n    return amount, label\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=2300)["selected"] == list(files)
    assert "amount = total()" in sent[-1] and "return amount, label" in sent[-1]
    assert literal not in sent[-1]


@pytest.mark.parametrize("header, assignment, result", [
    ("global label", "label = '{value}'", "return amount"),
    ("", "label = '{value}'", "return amount, locals()"),
    ("", "label = '''{value}\nsecond line'''", "return amount"),
    ("", "label = '{value}'  # price units", "return amount"),
    ("", "label = '{value}'; report(amount)", "return amount"),
])
def test_compact_caller_does_not_hide_shared_state_or_partial_statements(tmp_path, monkeypatch,
                                                                         header, assignment, result):
    value = "🍏" * 220
    caller = ("from .a import total\ndef checkout():\n    " + header + "\n    amount = total()\n    "
              + assignment.format(value=value) + "\n    " + result + "\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=4500)["selected"] == list(files)
    assert value in sent[-1]


@pytest.mark.parametrize("order", ["`checkout` and `invoice`", "`invoice` and `checkout`"])
def test_budget_growth_never_trades_a_named_caller_for_an_optional_literal(tmp_path, monkeypatch, order):
    label = "行" * 300
    files = {
        "src/a.py": "def total(): return 17\n",
        "src/b.py": ("from .a import total as fee\ndef checkout():\n    value = fee()\n"
                     f"    label = '{label}'\n    return value, label\n"),
        "src/c.py": "from src import price\ndef invoice(): return price() * 2\n",
        "src/__init__.py": "from .a import total as price\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Explain total() in src/a.py for {order}"
    assert set(ask(question, budget=2500)["selected"]) == set(files)
    assert label not in sent[-1]
    full = ask(question, budget=4400)
    assert set(full["selected"]) == set(files) and label in sent[-1]
    approved = chat.context
    padding = 4400 - full["prompt_bytes"] + len(question.encode()) + 1
    assert set(ask("x" * padding, budget=4400)["selected"]) == set(files)
    assert label not in sent[-1] and "price() * 2" in sent[-1] and "total as price" in sent[-1]
    assert "value = fee()" in sent[-1] and "return value, label" in sent[-1]
    assert set(ask("Why?", budget=4400)["selected"]) == set(files)
    assert label in sent[-1] and chat.context is approved
    assert set(ask(question, budget=full["prompt_bytes"] - 1)["selected"]) == set(files)
    assert label not in sent[-1]
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 5)


@pytest.mark.parametrize("statement, used, restore", [
    ("label: bytes = b'{text}'", False, False),
    ("label: str = '{text}'", True, True),
    ("label = '''start\n{text}\nend'''", False, True),
    ("label = (\n        '{text}'\n        'end'\n    )", True, True),
])
def test_complete_literal_fallback_retains_the_call_and_returns_only_whole_statements(
        tmp_path, monkeypatch, statement, used, restore):
    text = "k7q" * 420 if "bytes" in statement else "京都" * 225
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n    "
              + statement.format(text=text) + "\n    return amount" + (", label" if used else "") + "\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": "\ufeff" + caller.replace("\n", "\r\n")}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == list(files)
    last = len(caller.splitlines())
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, last)
    assert text not in sent[-1] and "amount = fee()" in sent[-1] and "return amount" in sent[-1]
    assert ask(question, budget=5400)["selected"] == list(files)
    assert (text in sent[-1]) is restore
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert rows == (tuple(range(1, last + 1)) if restore else (1, 2, 3, last))


@pytest.mark.parametrize("statement", [
    "label = '''start\n{text}'''; report(amount)",
    "label = (\n        '{text}'  # currency\n    )",
    "record.label: str = '{text}'",
    "label: str = f'{text}{{amount}}'",
])
def test_caller_never_compacts_side_effects_or_inline_notes(tmp_path, monkeypatch, statement):
    text = "京都" * 225
    caller = ("from .a import total\ndef checkout(record):\n    amount = total()\n    "
              + statement.format(text=text) + "\n    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == ["src/a.py"]
    assert ask(question, budget=5400)["selected"] == list(files)
    assert text in sent[-1]


@pytest.mark.parametrize("literal", [
    "'''## Invoice\n{text}\nEnd'''",
    "'''Invoice\n\n{text}\nEnd'''",
    "(\n        'shop#invoice'\n        '{text}'\n    )",
])
def test_multiline_content_does_not_hide_a_real_call(tmp_path, monkeypatch, literal):
    content = "京都" * 225
    label = literal.format(text=content)
    source = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title: str = {label}\n    return amount, title\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": "\ufeff" + source.replace("\n", "\r\n")}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    last = len(source.splitlines())
    assert ask(question, budget=2400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, last)
    assert "amount = fee()" in sent[-1] and "return amount, title" in sent[-1] and content not in sent[-1]
    assert ask(question, budget=5400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == tuple(range(1, last + 1))
    assert content in sent[-1]


@pytest.mark.parametrize("height", [5, 6, 18])
def test_caller_window_keeps_the_return_instead_of_an_oversized_literal(tmp_path, monkeypatch, height):
    literal = "'''heading\n" + "語" * 460 + "\n" + "another line\n" * (height - 3) + "end'''"
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title = {literal}\n    return amount, title\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    for budget in (2400, 5400):
        reply = ask(question, budget=budget)
        assert reply["selected"] == list(files)
        assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, height + 4)
        assert "return amount, title" in sent[-1] and "heading" not in sent[-1]
    assert ask(question, budget=reply["prompt_bytes"] - 1)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3)


@pytest.mark.parametrize("result", [
    "return amount, '" + "x" * 1000 + "'",
    "return amount; unrelated()",
    "return 90",
    "return [amount for amount in title]",
], ids=["large-return", "shared-line", "unrelated", "shadowed"])
def test_caller_window_does_not_pull_in_unrelated_or_oversized_returns(tmp_path, monkeypatch, result):
    literal = "'''heading\n" + "語" * 460 + "\nsecond\nthird\nend'''"
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title = {literal}\n    {result}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=2400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3)
    assert "amount = fee()" in sent[-1] and result not in sent[-1]


@pytest.mark.parametrize("used", [True, False])
def test_multiple_labels_cannot_displace_call_import_and_return(tmp_path, monkeypatch, used):
    title = "カレンダー" * 5
    unit = "🍐🌱" * 9
    result = "return amount, title, unit" if used else "return amount"
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title = '{title}'\n    unit: str = '{unit}'\n    {result}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert set(ask(question, budget=2200)["selected"]) == set(files)
    assert "amount = fee()" in sent[-1] and result in sent[-1]
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 6)
    assert set(ask(question, budget=4800)["selected"]) == set(files)
    assert (title in sent[-1]) is used and (unit in sent[-1]) is used
    assert "amount = fee()" in sent[-1] and result in sent[-1]


@pytest.mark.parametrize("statement, result", [
    ("unit = '{first}'", "return amount, locals()"),
    ("unit = '{first}'  # unit of account", "return amount"),
    ("item.unit = '{first}'", "return amount"),
    ("unit = '{first}'", "return amount, unit"),
])
def test_combined_label_cost_preserves_referenced_values_and_notes(tmp_path, monkeypatch, statement, result):
    first, second = "京都" * 12, "冬至" * 12
    caller = ("from .a import total as fee\ndef checkout(item):\n    amount = fee()\n"
              f"    {statement.format(first=first)}\n    title = '{second}'\n    {result}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert set(ask("Explain total() in src/a.py for `checkout`", budget=4800)["selected"]) == set(files)
    assert first in sent[-1] and result in sent[-1]
    if "locals" in result:
        assert second in sent[-1]


@pytest.mark.parametrize("target", ["total() in src/a.py", "`total`"])
def test_named_local_literal_can_be_inspected_when_it_fits(tmp_path, monkeypatch, target):
    value = "紙の領収書" * 60
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    receipt_title = '{value}'\n    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Explain {target} for `checkout`"
    assert set(ask(question, budget=4800)["selected"]) == set(files)
    assert value not in sent[-1]
    assert set(ask(question + " and its `receipt_title`", budget=4800)["selected"]) == set(files)
    assert value in sent[-1] and "return amount" in sent[-1]
    assert confirm.call_count == 2


@pytest.mark.parametrize("gap", ["\n" * 10, "    # currency conversion\n" * 8], ids=["blank", "comment"])
def test_spacing_keeps_the_call_when_its_direct_result_no_longer_fits(tmp_path, monkeypatch, gap):
    source = ("from .a import total as fee\ndef checkout(day):\n    amount: int = fee()\n"
              + gap + "    return day, amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": source}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    reply = ask(question, budget=2400)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, len(source.splitlines()))
    assert "return day, amount" in sent[-1] and "currency conversion" not in sent[-1]
    assert ask(question, budget=reply["prompt_bytes"] - 1)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3)


@pytest.mark.parametrize("tail", [
    "amount = 0\n    return amount",
    "send(amount)\n    return amount",
    "amount = 'new'\n    return amount",
    "return other",
    "return amount; send()",
    "return amount, '" + "語" * 500 + "'",
], ids=["reassign", "invoke", "literal-reassign", "other", "shared", "oversized"])
def test_spacing_does_not_expand_unrelated_statements_or_unbounded_returns(tmp_path, monkeypatch, tail):
    source = ("from .a import total as fee\ndef checkout(other):\n    amount = fee()\n"
              + "    # discount\n" * 9 + f"    {tail}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": source}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=5400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3)
    assert "amount = fee()" in sent[-1] and tail not in sent[-1]


@pytest.mark.parametrize("via_package", [False, True])
def test_call_boundary_preserves_the_alias_chain_before_dropping_the_caller(tmp_path, monkeypatch, via_package):
    origin = "from src import price as fee" if via_package else "from .a import total as fee"
    source = (f"{origin}\ndef checkout(day):\n    charge = fee\n"
              "    amount: int = charge()\n    return day, amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": source}
    if via_package:
        files["src/__init__.py"] = "from .a import total as price\n"
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    full = ask(question, budget=2700)
    assert set(full["selected"]) == set(files) and "return day, amount" in sent[-1]
    approved = chat.context
    # A longer follow-up has exactly one byte too little room for the approved result.
    padding = 2700 - full["prompt_bytes"] + len(question.encode()) + 1
    assert set(ask("x" * padding, budget=2700)["selected"]) == set(files)
    assert "return day, amount" not in sent[-1] and "amount: int = charge()" in sent[-1]
    assert "charge = fee" in sent[-1] and origin in sent[-1]
    assert set(ask("Why?", budget=2700)["selected"]) == set(files)
    assert "return day, amount" in sent[-1] and chat.context is approved and confirm.call_count == 1

    compact = ask(question, budget=full["prompt_bytes"] - 1)
    assert set(compact["selected"]) == set(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 4)
    assert set(ask(question, budget=compact["prompt_bytes"])["selected"]) == set(files)
    assert ask(question, budget=compact["prompt_bytes"] - 1)["selected"] == ["src/a.py"]


@pytest.mark.parametrize("tail", [
    "return amount, fee()",
    "return amount  # preserve the note",
    "amount = 0\n    return amount",
    "return amount; log()",
])
def test_call_boundary_never_splits_a_second_call_note_or_reassignment(tmp_path, monkeypatch, tail):
    source = "from .a import total as fee\ndef checkout():\n    amount = fee()\n    " + tail + "\n"
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": source}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    full = ask(question, budget=2800)
    assert set(full["selected"]) == set(files) and tail.splitlines()[-1].strip() in sent[-1]
    assert ask(question, budget=full["prompt_bytes"] - 1)["selected"] == ["src/a.py"]


@pytest.mark.parametrize("count", [2, 4])
@pytest.mark.parametrize("gap", ["", "    # receipt\n" * 9], ids=["adjacent", "spaced"])
def test_label_run_preserves_the_call_when_only_the_result_stops_fitting(tmp_path, monkeypatch, count, gap):
    labels = "".join(f"    unit{i}: str = '{'果物' * 24}'\n" for i in range(count))
    code = ("from .a import total as fee\ndef checkout():\n    charge = fee\n    amount = charge()\n"
            + labels + gap + "    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": code}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    full = ask(question, budget=5400)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 4, len(code.splitlines()))
    assert "return amount" in sent[-1] and "果物" not in sent[-1]
    assert ask(question, budget=full["prompt_bytes"] - 1)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 4)
    assert "amount = charge()" in sent[-1] and "return amount" not in sent[-1]


@pytest.mark.parametrize("middle", [
    "amount = 'changed'\n    title = 'receipt'",
    "title = 'receipt'\n    amount = b'changed'\n    city = 'here'",
    "title = 'receipt'\n    send(amount)\n    city = 'here'",
    "title = 'receipt'\n    amount = unit()",
    "one = '1'\n    two = '2'\n    three = '3'\n    four = '4'\n    five = '5'",
], ids=["overwrite-first", "overwrite-middle", "other-call", "calculation", "outside-window"])
def test_label_run_stops_at_an_overwrite_computation_or_statement_limit(tmp_path, monkeypatch, middle):
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n    "
              + middle + "\n" + "    # gap\n" * 8 + "    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=5400)["selected"] == list(files)
    assert "amount = fee()" in sent[-1] and "return amount" not in sent[-1]
