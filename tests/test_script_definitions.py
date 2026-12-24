"""The function forms of JavaScript and TypeScript, and the import that proves a call."""
import time

import pytest

from anaconda_harness import cross_file, question_focus, usage_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


def names(source, path="a.js"):
    return [(d.name, d.first, d.last) for d in question_focus.definitions(path, source)]


@pytest.mark.parametrize("source, expected", [
    ("const f = (a) => a + 1\n", [("f", 1, 1)]),
    ("const f = a => a, g = 3\nlet x = 3\n", [("f", 1, 1)]),
    ("export const f = async (\n  a,\n  b = {},\n) => {\n  return a\n}\n", [("f", 1, 6)]),
    ("const f = (a, b) =>\n  a.x\n    + b\n\nconst g = () => 1\n", [("f", 1, 3), ("g", 5, 5)]),
    ("const f = (a) => ({\n  a,\n})\n", [("f", 1, 3)]),
    ("const Tela = ({ itens }) => (\n  <ul>\n    {itens.map((i) => <li>{i}</li>)}\n  </ul>\n)\n", [("Tela", 1, 5)]),
    ("const Botao = React.memo(function Botao({ texto }) {\n  return texto\n})\n", [("Botao", 1, 3)]),
    ("const f = useCallback((a) => {\n  return a\n}, [])\n", [("f", 1, 3)]),
    ("const nomes = lista.map((x) => x.nome)\n", []),
    ("const api = {\n  buscar(id) {\n    return id\n  },\n  listar: async () => {\n    return []\n  },\n  apagar: function (id) {\n"
     "    return id\n  },\n  limite: 3,\n}\n", [("api.buscar", 2, 4), ("api.listar", 5, 7), ("api.apagar", 8, 10)]),
    ("export default {\n  methods: {\n    salvar() {\n      return 1\n    },\n    limpar: () => 2,\n  },\n}\n",
     [("salvar", 3, 5), ("limpar", 6, 6)]),
    ("module.exports = {\n  total(x) {\n    return x\n  },\n}\n", [("total", 2, 4)]),
    ("module.exports.f = function (x) {\n  return x\n}\nexports.g = (x) => x\n", [("f", 1, 3), ("g", 4, 4)]),
    ("Loja.prototype.fechar = function () {\n  return 1\n}\nLoja.criar = () => new Loja()\n", [("Loja.fechar", 1, 3), ("Loja.criar", 4, 4)]),
    ("class Conta {\n  depositar = (v) => {\n    this.x += v\n  }\n  #zerar = () => 0\n  static criar() {\n    return 1\n  }\n}\n",
     [("Conta.depositar", 2, 4), ("Conta.zerar", 5, 5), ("Conta.criar", 6, 8)]),
    ("const f = (a) => a + 1\n\nclass Conta {\n  sacar() {\n    return 1\n  }\n}\n", [("f", 1, 1), ("Conta.sacar", 4, 6)]),
    ("const f = (a) => `x ${a}`\n\nconst g = 1\n", [("f", 1, 1)]),
    ("const f = (a) => (\n", []), ("const f = (a) => {\n", []), ("const f = (", []), ("const f = async", []), ("const f = (a) =>", []),
])
def test_function_forms(source, expected):
    assert names(source) == names(source, "a.tsx") == expected


def test_a_typed_generic_arrow_is_a_definition():
    source = "export const f = async <T,>(a: T, b: { c: number }): Promise<T> => {\n  return a\n}\n"
    assert names(source, "a.tsx") == [("f", 1, 3)]


@pytest.mark.parametrize("piece", ["const f = (", "const f = (a) => (\n", "const f = (a) =>\n", "const a = {\n", "x: (", "const f = memo(memo(",
                                   "const f = (a) => a +\n", "exports = { a, ", "const f = a =>\n\n", "a.b = (\n", "{([", "export { a,\n"])
def test_hostile_sources_stay_fast(piece):
    source = piece * (250_000 // len(piece))
    started = time.monotonic()
    found = question_focus.definitions("a.js", source)
    usage_context._uses("a.js", source, {"total"}, found, "total")
    assert time.monotonic() - started < 6


@pytest.mark.parametrize("source, linked", [
    ("import { total } from './loja'\n", True), ("import { total as soma } from './loja.js'\n", True),
    ("import * as loja from './loja'\n", True), ("const { total } = require('./loja')\n", True),
    ("const { total: soma } = require('./loja');\n", True), ("const loja = require('./loja')\n", True),
    ("import {\n  fechar,\n  total,\n} from './loja'\n", True), ("import type { total } from './loja'\n", True),
    ("import { fechar } from './loja'\n", False), ("import { total } from './outra'\n", False), ("import { total } from 'loja'\n", False),
    ("import loja from './loja'\n", False), ("const total = 1\n", False), ("", False),
])
def test_only_the_import_of_its_file_proves_a_call(source, linked):
    entries = {"src/loja.js", "src/outra.js", "src/tela.js"}
    assert cross_file.script_links("src/tela.js", source, "total", "src/loja.js", entries) is linked


def test_uses_say_which_ones_are_only_a_name(tmp_path):
    files = {"src/loja.js": "export function total(x) {\n  return x\n}\n\nmodule.exports = { total }\n",
             "src/tela.js": "import { total } from './loja'\n\nexport const tela = () => total(1)\n",
             "src/outra.js": "export const outra = (total) => {\n  return total(2)\n}\n",
             "src/preco.py": "def preco(x):\n    return total(x)\n",
             "src/teste.test.js": "const { total } = require('./loja')\n\ntest('x', () => {\n  total(3)\n})\n"}
    fixture_repository(tmp_path / "repo", files, "Usos")
    _, _, prompt, _ = Conversation()._prepare("quem chama total()?", ChatSettings(), GitScope(tmp_path / "repo", ".", tmp_path / "p"))
    assert prompt.sources.notes == ("usos achados só pelo nome, sem prova do destino: src/outra.js:1, src/preco.py:2",)
    assert "module.exports = { total }" not in prompt.sources.text and "=> total(1)" in prompt.sources.text


@pytest.mark.parametrize("source, expected", [
    ("function f(a: number): { ok: boolean } | { ok: false } {\n  return { ok: true }\n}\n", [("f", 1, 3)]),
    ("export function f<T extends { a?: {} }, K = {}>(\n  a: T,\n): Record<string, { b: K }> {\n  return a\n}\n", [("f", 1, 5)]),
    ("function f(a: string): 'x' | 'y' {\n  return 'x'\n}\n", [("f", 1, 3)]),
    ("export function f(a: string): string\nexport function f(a: number): number\nexport function f(a: any) {\n  return a\n}\n", [("f", 3, 5)]),
    ("const f: () => Erro = () => {\n  return erro\n}\n", [("f", 1, 3)]),
    ("export const f =\n  (a) =>\n  (b) => {\n    return a + b\n  }\n", [("f", 1, 5)]),
    ("class A {\n  pegar<M extends Exato<{ [k in keyof T]?: true }, M>>(a: M): { b: T } {\n    return a\n  }\n  async *ler() {\n    yield 1\n  }\n}\n",
     [("A.pegar", 2, 4), ("A.ler", 5, 7)]),
    ("nucleo.config.aplicar = (x) => {\n  return x\n}\n", [("config.aplicar", 1, 3)]),
])
def test_typed_signatures_do_not_end_at_the_first_brace(source, expected):
    assert names(source, "a.ts") == expected


@pytest.mark.parametrize("line", ["const limpo = nome.replace(/['\"`]/g, '')", "const ok = (s) => /^[-_a-z^`|~!#$%&'*+.]+$/.test(s)",
                                  "if (/\"/.test(s)) x()", "return /[/'\"]/.exec(s)", "const m = a / b / 'c'.length", "const m = (a) / b",
                                  "const t = <p>a / b</p>", "const r = [/'/, /`/]", "x = y ? /`/ : /'/"])
def test_a_quote_in_a_regular_expression_opens_no_string(line):
    source = f"function antes() {{\n  {line}\n}}\n\nfunction depois(a) {{\n  return a\n}}\n"
    assert names(source) == [("antes", 1, 3), ("depois", 5, 7)]
