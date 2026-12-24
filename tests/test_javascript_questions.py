"""JavaScript answers with the same context as TypeScript, and require() counts as an import."""
import pytest

from anaconda_harness import cross_file, question_focus, typescript_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

FILLER = "".join(f"export function extra{n}(valor) {{\n  return valor + {n}\n}}\n\n" for n in range(900))
SHOP = {
    "src/imposto.js": "export const ALIQUOTA = 0.1\n\nexport function taxa(itens) {\n  return itens.length * ALIQUOTA\n}\n",
    "src/loja.js": "import { taxa } from './imposto'\n\nexport function total(itens) {\n"
                   "  return itens.reduce((soma, item) => soma + item.valor, 0) + taxa(itens)\n}\n\n"
                   "export const fechar = (itens) => {\n  return total(itens)\n}\n\n"
                   "export class Caixa {\n  constructor() {\n    this.saldo = 0\n  }\n\n"
                   "  vender(itens) {\n    this.saldo += fechar(itens)\n    return this.saldo\n  }\n}\n",
    "test/loja.test.js": "import { total } from '../src/loja'\n\ntest('total', () => {\n  expect(total([])).toBe(0)\n})\n",
}
COMMON = {path: source for path, source in {
    "src/imposto.js": "const ALIQUOTA = 0.1\n\nfunction taxa(itens) {\n  return itens.length * ALIQUOTA\n}\n\nmodule.exports = { taxa }\n",
    "src/loja.js": "const { taxa: imposto } = require('./imposto')\nconst fs = require('fs')\n\nfunction total(itens) {\n"
                   "  return itens.length + imposto(itens)\n}\n\nexports.fechar = (itens) => {\n  return total(itens)\n}\n\n"
                   "module.exports.total = total\n",
    "test/loja.test.js": "const { total } = require('../src/loja')\n\ntest('total', () => {\n  expect(total([])).toBe(0)\n})\n",
}.items()}
QUESTIONS = ["explique total()", "o que faz total() em src/loja.js?", "explique Caixa.vender()", "quem chama total()?",
             "quais testes cobrem taxa()?", "compare total() com `fechar`", "explique src/loja.js", "revise o projeto",
             "o que faz `fechar`?", "se eu mudar taxa() o que quebra?", "por que vender() falha?", "explique ALIQUOTA"]


def sources(tmp_path, files, question, name="repo"):
    fixture_repository(tmp_path / name, files, "Loja")
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(), GitScope(tmp_path / name, ".", tmp_path / f"p{name}"))
    return prompt.sources


def renamed(files, suffix):
    return {path.replace(".js", suffix): source for path, source in files.items()}


@pytest.mark.parametrize("large", [False, True], ids=["small", "large"])
@pytest.mark.parametrize("question", QUESTIONS)
def test_javascript_gives_the_same_context_as_typescript(tmp_path, question, large):
    files = {**SHOP, **({f"src/extra{n}.js": FILLER for n in range(3)} if large else {})}
    plain = sources(tmp_path, files, question, "js")
    typed = sources(tmp_path, renamed(files, ".ts"), question.replace(".js", ".ts"), "ts")
    assert plain.text == typed.text.replace(".ts", ".js") and plain.notes == tuple(n.replace(".ts", ".js") for n in typed.notes)


@pytest.mark.parametrize("suffix", [".jsx", ".mjs", ".cjs", ".mts", ".cts", ".tsx"])
def test_every_suffix_finds_its_definitions(suffix):
    found = question_focus.definitions("a" + suffix, SHOP["src/loja.js"])
    assert [d.name for d in found] == ["total", "fechar", "Caixa.constructor", "Caixa.vender"]


def test_a_function_of_a_module_that_uses_require_brings_its_dependency(tmp_path):
    found = sources(tmp_path, COMMON, "o que faz total() em src/loja.js?")
    assert found.paths == ("src/loja.js", "src/imposto.js")
    assert "const { taxa: imposto } = require('./imposto')" in found.text and "require('fs')" not in found.text
    assert "function taxa(itens)" in found.text and "ALIQUOTA = 0.1" in found.text


def test_an_exported_function_expression_is_a_definition(tmp_path):
    found = question_focus.definitions("a.js", COMMON["src/loja.js"])
    assert [d.name for d in found] == ["total", "fechar"]
    assert "exports.fechar = (itens) =>" in sources(tmp_path, COMMON, "o que faz fechar() em src/loja.js?").text


def test_the_line_with_require_is_not_a_call(tmp_path):
    found = sources(tmp_path, COMMON, "quais testes cobrem total()?")
    assert "expect(total([]))" in found.text and "const { total } = require('../src/loja')" in found.text
    indirect = sources(tmp_path, COMMON, "quais testes cobrem imposto()?", "outro")
    assert "test/loja.test.js:1" not in "".join(indirect.notes)


@pytest.mark.parametrize("source, name, origin", [
    ("const { a } = require('./m')\nfunction f() {\n  return a()\n}\n", "a", "./m"),
    ("const { a: b } = require('./m')\nfunction f() {\n  return b()\n}\n", "a", "./m"),
    ("const { a = 1 } = require('./m')\nfunction f() {\n  return a\n}\n", "a", "./m"),
    ("var m = require('./m')\nfunction f() {\n  return m.a()\n}\n", "a", "./m"),
    ("const b = require('./m').a\nfunction f() {\n  return b()\n}\n", "a", "./m"),
    ("import { a } from './m.js'\nexport default function f() {\n  return a()\n}\n", "a", "./m.js"),
])
def test_the_origin_of_a_name_comes_from_require(source, name, origin, tmp_path):
    rows, unresolved = typescript_context.target_with_unresolved("src/x.js", source, "f", repo=tmp_path)
    assert (name, origin) in {(item[0], item[2]) for item in unresolved} and source.split("\n")[0] in rows.values()


@pytest.mark.parametrize("source", ["const a = require(nome)\n", "const a = require('./m', 1)\n", "const a = outra('./m')\n",
                                    "const a = require(`./${x}`)\n"])
def test_a_computed_module_is_not_an_import(source, tmp_path):
    source += "function f() {\n  return a()\n}\n"
    _, unresolved = typescript_context.target_with_unresolved("src/x.js", source, "f", repo=tmp_path)
    assert not unresolved


@pytest.mark.parametrize("importer, origin, entries, expected", [
    ("src/a.ts", "./m", {"src/m.ts", "src/m.js"}, "src/m.ts"),
    ("src/a.js", "./m", {"src/m.ts", "src/m.js"}, "src/m.js"),
    ("src/a.ts", "./m.js", {"src/m.ts"}, "src/m.ts"),
    ("src/a.ts", "./m.js", {"src/m.ts", "src/m.js"}, "src/m.ts"),
    ("src/a.js", "./m.js", {"src/m.js", "src/m.ts"}, "src/m.js"),
    ("src/a.js", "./m", {"src/m/index.js"}, "src/m/index.js"),
    ("src/a.mjs", "./m.mjs", {"src/m.mjs", "src/m.js"}, "src/m.mjs"),
    ("src/a.ts", "./m.service", {"src/m.service.ts"}, "src/m.service.ts"),
    ("src/a.js", "./m", {"src/m.js", "src/m.jsx"}, cross_file.AMBIGUOUS),
    ("src/a.js", "./m", {"src/n.js"}, cross_file.OUTSIDE),
])
def test_an_import_finds_the_module_of_its_own_language_first(importer, origin, entries, expected):
    cited = cross_file._Cited(importer, frozenset(entries | {importer}), ".")
    found = cross_file._typescript(cited, cross_file.Unresolved("x", "chamada", origin))
    assert (found if isinstance(found, str) else found[0][0]) == expected
