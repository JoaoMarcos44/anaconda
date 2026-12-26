"""A question about a method of a cited file that is larger than the budget, in each language."""
import pytest

from anaconda_harness import conversation, partial_sources
from anaconda_harness.chat_context import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


def fill(text, count=420):
    return "".join(text.replace("#", str(number)) for number in range(count))


# name: (functions that fill the file, the class that the questions are about)
SOURCES = {
    "loja.ts":(fill("export function outra#(valor: number): number {\n  // texto comum do arquivo\n  return valor + #;\n}\n\n"),"export class Loja {\n  private itens: number[] = [];\n\n  vender(item: number): number {\n    this.itens.push(item);\n    return this.total();\n  }\n\n  total(): number {\n    return this.itens.length * 3;\n  }\n}\n"),
    "loja.js":(fill("function outra#(valor) {\n  // texto comum do arquivo aqui\n  return valor + #;\n}\n\n"),"class Loja {\n  constructor() { this.itens = []; }\n\n  vender(item) {\n    this.itens.push(item);\n    return this.total();\n  }\n\n  total() {\n    return this.itens.length * 3;\n  }\n}\n"),
    "loja.tsx":(fill("export function Outra#(props: any) {\n  // texto comum do arquivo\n  return <b>{props.x}</b>;\n}\n\n"),"export class Loja extends React.Component {\n  vender(item: number): number {\n    return this.total();\n  }\n\n  total(): number {\n    return 3;\n  }\n}\n"),
    "Loja.cs":("namespace App {\npublic class Util {\n"+fill("    public int Outra#(int valor)\n    {\n        // texto comum do arquivo\n        return valor + #;\n    }\n\n",300)+"}\n","public class Loja {\n    public int Vender(int item)\n    {\n        itens.Add(item);\n        return Total();\n    }\n\n    public int Total()\n    {\n        return itens.Count * 3;\n    }\n}\n}\n"),
    "loja.go":("package loja\n\n"+fill("func outra#(valor int) int {\n\t// texto comum do arquivo com palavras\n\treturn valor + #\n}\n\n"),"type Loja struct{ itens []int }\n\nfunc (l *Loja) vender(item int) int {\n\tl.itens = append(l.itens, item)\n\treturn l.total()\n}\n\nfunc (l *Loja) total() int {\n\treturn len(l.itens) * 3\n}\n"),
    "Loja.kt":(fill("fun outra#(valor: Int): Int {\n    // texto comum do arquivo\n    return valor + #\n}\n\n"),"class Loja {\n    val itens = mutableListOf<Int>()\n\n    fun vender(item: Int): Int {\n        itens.add(item)\n        return total()\n    }\n\n    fun total(): Int = itens.size * 3\n}\n"),
    "loja.php":("<?php\n"+fill("function outra#($valor) {\n    // texto comum do arquivo\n    return $valor + #;\n}\n\n"),"class Loja {\n    private $itens = [];\n\n    public function vender($item) {\n        $this->itens[] = $item;\n        return $this->total();\n    }\n\n    public function total() {\n        return count($this->itens) * 3;\n    }\n}\n"),
    "loja.rs":(fill("fn outra#(valor: i32) -> i32 {\n    // texto comum do arquivo\n    valor + #\n}\n\n"),"struct Loja { itens: Vec<i32> }\n\nimpl Loja {\n    fn vender(&mut self, item: i32) -> i32 {\n        self.itens.push(item);\n        self.total()\n    }\n\n    fn total(&self) -> i32 {\n        self.itens.len() as i32 * 3\n    }\n}\n"),
    "Loja.java":("package app;\n\nclass Util {\n"+fill("    int outra#(int valor) {\n        // texto comum do arquivo\n        return valor + #;\n    }\n\n",330)+"}\n\n","class Loja {\n    java.util.List<Integer> itens = new java.util.ArrayList<>();\n\n    int vender(int item) {\n        itens.add(item);\n        return total();\n    }\n\n    int total() {\n        return itens.size() * 3;\n    }\n}\n"),
    "loja.rb":(fill("def outra#(valor)\n  # texto comum do arquivo com palavras\n  valor + #\nend\n\n",480),"class Loja\n  def vender(item)\n    @itens << item\n    total\n  end\n\n  def total\n    @itens.size * 3\n  end\nend\n"),
    "loja.cpp":("#include <vector>\n"+fill("int outra#(int valor) {\n    // texto comum do arquivo\n    return valor + #;\n}\n\n",460),"class Loja {\npublic:\n    int vender(int item);\n    int total() { return itens.size() * 3; }\n    std::vector<int> itens;\n};\n\nint Loja::vender(int item) {\n    itens.push_back(item);\n    return total();\n}\n"),
    "loja.dart":(fill("int outra#(int valor) {\n  // texto comum do arquivo\n  return valor + #;\n}\n\n"),"class Loja {\n  final itens = <int>[];\n\n  int vender(int item) {\n    itens.add(item);\n    return total();\n  }\n\n  int total() {\n    return itens.length * 3;\n  }\n}\n"),
    "loja.swift":(fill("func outra#(valor: Int) -> Int {\n    // texto comum do arquivo\n    return valor + #\n}\n\n"),"class Loja {\n    var itens: [Int] = []\n\n    func vender(item: Int) -> Int {\n        itens.append(item)\n        return total()\n    }\n\n    func total() -> Int {\n        return itens.count * 3\n    }\n}\n"),
}


@pytest.fixture(scope="module")
def revisions(tmp_path_factory):
    folder, made = tmp_path_factory.mktemp("linguagens"), {}

    def revision(name):
        if name not in made:
            repo = folder / name.replace(".", "_")
            commit = fixture_repository(repo, {f"src/{name}": "".join(SOURCES[name])}, "base")
            made[name] = Revision(repo, repo, commit, ".", folder / "perfil", ScopePolicy())
        return made[name]
    return revision


def ask(revision, question, budget=32_000):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


@pytest.mark.parametrize("name", SOURCES)
def test_the_method_answers_without_the_rest_of_the_file(revisions, name):
    if name.endswith(".java"):
        pytest.importorskip("shutil").which("java") or pytest.skip("needs Java")
    method, other = ("Vender", "Total") if name.endswith(".cs") else ("vender", "total")
    revision = revisions(name)
    assert len("".join(SOURCES[name])) > 32_000
    for question in (f"o que faz {method}() em {name}?", f"o que faz {method} em {name}?", f"corrija o método {method} do arquivo src/{name}", f"what does the {method} method in {name} do?",
                     f"compare {method}() e {other}() em {name}"):
        context = ask(revision, question)
        assert context.paths == (f"src/{name}",) and f"{method}(" in context.text and "outra7" not in context.text.casefold() and context.size_bytes < 600, question
    with pytest.raises(ValueError, match="ausente nos arquivos citados"):
        ask(revision, f"o que faz ausente() em {name}?")


@pytest.mark.parametrize("question", ["o que faz loja.go?", "como funciona o laço principal em loja.go?", "resuma o arquivo loja.go", "o que faz a função ausente em loja.go?"])
def test_a_question_about_the_file_keeps_its_outline(revisions, question):
    assert ask(revisions("loja.go"), question).size_bytes > 20_000


@pytest.mark.parametrize("text", ["função " * 9000, "a " * 40_000, "x em " * 12_000, "vender" * 9000, "método" + " " * 60_000 + "x", " em \0" * 9000])
def test_the_search_for_a_plain_word_is_linear(text):
    import time
    start = time.perf_counter()
    partial_sources._plain_name(text, "loja.go", {})
    assert time.perf_counter() - start < 1
