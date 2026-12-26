"""Functions of Go, Rust, Java, C#, PHP, Kotlin, Swift, C, C++ and Ruby: what a question about one of them sends."""
import time

import pytest

from anaconda_harness import question_focus, usage_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.source_layout import _masked

GO = [
    ("func nomes() map[string]struct{} {\n\treturn nil\n}\n", [("nomes", 1, 3)]),
    ("func (c *Caixa) Fim() <-chan struct{} {\n\treturn nil\n}\n", [("Caixa.Fim", 1, 3)]),
    ("func (e Item) Mapa() map[string]interface{} {\n\treturn nil\n}\n", [("Item.Mapa", 1, 3)]),
    ("func Sem[T comparable, Fatia ~[]T](itens Fatia, fora ...T) Fatia {\n\treturn itens\n}\n", [("Sem", 1, 3)]),
    ("func Todos[T any](\n\titens []T,\n) []T {\n\treturn itens\n}\n", [("Todos", 1, 5)]),
]
RUST = [
    ("impl<T, B: RangeBounds<i64>> From<B>\n    for Faixa<T>\nwhere\n    T: Copy,\n{\n    fn from(x: B) -> Self {\n        x\n    }\n}\n",
     [("Faixa.from", 6, 8)]),
    ("impl<'a, A: Automato + ?Sized> Automato for &'a A {\n    fn id(&self) -> u8 {\n        1\n    }\n}\n", [("A.id", 2, 4)]),
    ("impl<F> Guarda<F> where F: Fn(u8) -> u8 {\n    fn usar(&self) {\n    }\n}\n", [("Guarda.usar", 2, 3)]),
    ("async fn tratar(\n" + "    _: u8,\n" * 18 + ") -> u8 {\n    1\n}\n", [("tratar", 1, 22)]),
    ("fn r#async(x: u8) -> u8 {\n    x\n}\n", [("async", 1, 3)]),
    ("impl fmt::Display for erros::Erro {\n    fn fmt(&self) -> R {\n        R\n    }\n}\n", [("Erro.fmt", 2, 4)]),
]
JAVA = [
    ("class A {\n  public @Nullable Object achar(int i) {\n    return null;\n  }\n}\n", [("A.achar", 2, 4)]),
    ("class A {\n  private static <M extends B & C> void ver(@Size(max = 3) M m) {\n  }\n}\n", [("A.ver", 2, 3)]),
    ("class A {\n  static final T x = null;\n  T y =\n    new T() {\n      int z;\n    };\n  void depois() {\n  }\n}\n", [("A.depois", 7, 8)]),
    ("enum E {\n  UM() {\n    int f() {\n      return 1;\n    }\n  };\n  E() {\n  }\n}\n", [("E.f", 3, 5), ("E.E", 7, 8)]),
    ("record Ponto(int x) {\n  Ponto {\n    check(x);\n  }\n}\n", [("Ponto.Ponto", 2, 4)]),
    ("class A {\n  void await(int n) {\n  }\n  A b(int c) { x.b(c);\n    return this; }\n}\n", [("A.await", 2, 3), ("A.b", 4, 5)]),
    ("@interface A {\n  String[] nomes() default {};\n}\n", []),
    ("class A {\n  public void\n      longo_nome() {\n  }\n}\n", [("A.longo_nome", 3, 4)]),
]
CS = [
    ("public class Loja : ILoja\n{\n    public int Total(int[] itens) => itens.Length;\n    public Loja(int a) : base(a)\n    {\n    }\n}\n",
     [("Loja.Total", 3, 3), ("Loja.Loja", 4, 6)]),
    ("static class X {\n  public static Func<Leitor, T> Ler<T>(this Leitor r) where T : new()\n  {\n    return null;\n  }\n}\n", [("X.Ler", 2, 5)]),
    ("class X {\n  static string Nome(int n) => n switch\n  {\n    1 => \"um\",\n    _ => \"x;\"\n  };\n  void B() { }\n}\n", [("X.Nome", 2, 6), ("X.B", 7, 7)]),
    ("class X {\n  void ILoja.Fechar() {\n  }\n  protected override (bool, int) Par(int a) {\n    return (true, a);\n  }\n}\n", [("X.Fechar", 2, 3), ("X.Par", 4, 6)]),
    ("class X {\n  string p = @\"c:\\\";\n  string q = @\"a \"\" {\n\";\n  void Depois() {\n  }\n}\n", [("X.Depois", 5, 6)]),
    ("class X {\n#if A\n  void F() {\n#else\n  void F(int x) {\n#endif\n  }\n  void G() {\n  }\n}\n", [("X.F", 3, 7), ("X.G", 8, 9)]),
    ("class X {\n  [Aviso(\n    \"x\", typeof(X))]\n  public void F() {\n  }\n  Action a = () =>\n  {\n    if (x.Espera(1)) {\n    }\n  };\n}\n", [("X.F", 4, 5)]),
    ("interface I {\n  int Ler(int a);\n  int Tamanho { get; }\n}\n", []),
    ("record Ponto(int X);\nstruct S {\n  int F() {\n    return 1;\n  }\n}\n", [("S.F", 3, 5)]),
]
PHP = [
    ("<h1>it's {</h1>\n<?php\nclass Loja extends Base {\n    public static function &abrir(?int $a = null): ?self {\n        return null;\n    }\n"
     "    abstract function so();\n}\nfunction solta() {\n}\n?>\n<p>it's</p>\n", [("Loja.abrir", 4, 6), ("solta", 9, 10)]),
    ("<?php\n# it's a comment {\n#[Attr]\nfunction f() {\n    $x = <<<TXT\n  it's } a \" text\n  TXT;\n    return '\n}';\n}\n", [("f", 4, 10)]),
    ("<?php\ntrait T {\n    final protected function g(array $x = ['a' => 1]) {\n    }\n}\nenum E: string {\n    public function h() {\n    }\n}\n",
     [("T.g", 3, 4), ("E.h", 7, 8)]),
]
KT = [
    ("class A(val x: Int)\n\nfun f() {\n}\n", [("f", 3, 4)]),
    ("class A\n  @Inject\n  constructor(val x: Int) : B() {\n  fun g(): Int = x\n  companion object {\n    fun criar() = A(1)\n  }\n}\n", [("A.g", 4, 4), ("A.criar", 6, 6)]),
    ("fun <T : Any> List<T>.primeiro(): T? =\n  // why\n  this\n    .filter { it != null }\n    ?.first()\n\nfun g() = 1\n", [("primeiro", 1, 5), ("g", 7, 7)]),
    ("fun texto(): String =\n  \"a {\" +\n    x +\n    \"b\"\n\nfun g() = \"\"\"\n  {\n\"\"\".trim()\n", [("texto", 1, 4), ("g", 6, 8)]),
    ("fun f(a: Int) {\n  println(\"${if (a > 1) \"}\" else \"{\"} ${\n    a\n  }\")\n}\n\nfun g() = 1\n", [("f", 1, 5), ("g", 7, 7)]),
    ("interface I {\n  fun ler(a: Int): Int\n  fun padrao() = 2\n}\n", [("I.padrao", 3, 3)]),
    ("class T {\n  @Test\n  fun `a {name} it's`() {\n  }\n}\n", [("T.a {name} it's", 3, 4)]),
    ("fun f(x: Int) = when (x) {\n  1 -> 2\n  else -> 3\n}\nfun g(x: Int) =\n  if (x > 1) 1\n  else 2\n", [("f", 1, 4), ("g", 5, 7)]),
]
C = [
    ("static int\nsoma(int a, int b)\n{\n    return a + b;\n}\n\nint depois(void) { return 1; }\n", [("soma", 1, 5), ("depois", 7, 7)]),
    ("int declarada(int a);\n#define MACRO(x) do { \\\n    f(x); \\\n} while (0)\nstruct ponto { int x; };\nint *lista(void) {\n    return 0;\n}\n", [("lista", 6, 8)]),
    ("#ifdef A\nint f(int a) {\n#else\nint f(void) {\n#endif\n    return 1;\n}\nint g(void) {\n    return 2;\n}\n", [("f", 2, 7), ("g", 8, 10)]),
    ("static const struct ops ops = {\n    .abrir = abrir,\n};\nint tabela[] = { 1, 2 };\nvoid f(void) {\n    if (x) {\n    }\n}\n", [("f", 5, 8)]),
    ("char *s = \"{ \\\" (\";\nint f(int (*g)(int), char c) {\n    return c == '{';\n}\n", [("f", 2, 4)]),
]
CPP = [
    ("namespace loja {\nclass Caixa : public Base {\n public:\n  explicit Caixa(int a) : a_(a), b_{1} {}\n  ~Caixa() override = default;\n  int total() const noexcept { return a_; }\n  int fora(int x) const;\n};\n"
     "int Caixa::fora(int x) const {\n  return x;\n}\n}  // namespace loja\n", [("Caixa.Caixa", 4, 4), ("Caixa.total", 6, 6), ("Caixa.fora", 9, 11)]),
    ("template <typename T, typename = std::enable_if_t<(sizeof(T) > 1)>>\nauto maior(T a, T b) -> decltype(a > b ? a : b) {\n  return a;\n}\n", [("maior", 2, 4)]),
    ("struct P {\n  bool operator==(const P& o) const { return true; }\n  int operator()(int a) {\n    return a;\n  }\n};\n", [("P.operator==", 2, 2), ("P.operator()", 3, 5)]),
    ("const char* s = R\"x({ \" )x\";\nauto g = [](int a) { return a; };\nint f() try {\n  return 1;\n} catch (...) {\n  return 2;\n}\n", [("f", 3, 7)]),
]
RUBY = [
    ("module Loja\n  class Caixa\n    def total(itens)\n      itens.sum\n    end\n\n    def self.nova = new\n\n    private def limpa!; end\n  end\nend\n",
     [("Caixa.total", 3, 5), ("Caixa.nova", 7, 7), ("Caixa.limpa!", 9, 9)]),
    ("def texto\n  <<~TXT\n    end\n  def falso\n  TXT\nend\n=begin\ndef outro\nend\n=end\ndef [](chave)\n  1\nend\n__END__\ndef nada\nend\n", [("texto", 1, 6), ("[]", 11, 13)]),
    ("class A\n  def b=(v)\n    @b = v\n  end\n  def c?(x) = x == 1\n  def d(\n    a:,\n    b: 2\n  )\n    a\n  end\nend\n", [("A.b=", 2, 4), ("A.c?", 5, 5), ("A.d", 6, 11)]),
]
SWIFT = [
    ("extension Loja.Caixa: Igual where Item == Int {\n    public static func == (a: Self, b: Self) -> Bool {\n        true\n    }\n    init?(texto: String) async throws {\n    }\n}\n",
     [("Caixa.==", 2, 4), ("Caixa.init", 5, 6)]),
    ("@discardableResult\nfunc soma<C>(_ x: C) -> Int\n    where C: Collection, C.Element == Int\n{\n    let a = \"\\(nomes[\"}\"] ?? \"{\")\"\n    return 1\n}\nfunc b() {}\n", [("soma", 2, 7), ("b", 8, 8)]),
    ("protocol P {\n    func ler(a: Int) -> Int\n    var x: Int { get }\n}\nstruct S {\n    let r = #\"a \"{ \"#\n    let t = \"\"\"\n      {\n      \"\"\"\n    func f() {\n    }\n}\n", [("S.f", 10, 11)]),
]
DART = [
    ("void main() {\n  runApp(const App());\n}\nint soma(int a, int b) => a +\n    b;\nvar x = soma(1, 2);\nexternal int nativa(int x);\nFuture<Map<String, List<int>>> ler(String url, {int vezes = 3}) async {\n  return {};\n}\nStream<int> contar() async* {\n  yield 1;\n}\n",
     [("main", 1, 3), ("soma", 4, 5), ("ler", 8, 10), ("contar", 11, 13)]),
    ("class Loja<T extends Object> extends Base<T> with Avisos {\n  Loja(this.nome) : itens = {}, super(id: {1}) {\n    abrir();\n  }\n  const Loja.vazia({super.key});\n  factory Loja.nova(String nome) {\n    return Loja(nome);\n  }\n"
     "  final f = (int x) {\n    return x;\n  };\n  int get total => itens.length;\n  set total(int v) {\n    x = v;\n  }\n  @override\n  bool operator ==(Object o) => o is Loja;\n  int operator [](int i) {\n    return i;\n  }\n"
     "  void Function(int) criador(int x) {\n    return (y) => x;\n  }\n  (int, String) par() => (1, nome);\n  T converter(String bruto);\n  Future<void> salvar(\n    String destino, {\n    required int vezes,\n  }) async {\n    await grava(destino);\n  }\n}\n",
     [("Loja.Loja", 2, 4), ("Loja.nova", 6, 8), ("Loja.total", 12, 12), ("Loja.total", 13, 15), ("Loja.==", 17, 17), ("Loja.[]", 18, 20), ("Loja.criador", 21, 23), ("Loja.par", 24, 24), ("Loja.salvar", 26, 31)]),
    ("f() {\n  var a = 'item ${lista.map((i) => '${i.nome} { ').join(\"}\")} }';\n  var b = r'cru \\';\n  var c = \"\"\"\n  } ${\n    {1: '}'}\n  } '\n\"\"\";\n  var d = r\"\"\"\n } $\"\"\";\n}\nextension Texto on String {\n  String limpo() => trim();\n}\nextension type Id(int v) {\n  bool valido() => v > 0;\n}\n"
     "enum Cor {\n  azul(1);\n  const Cor(this.v);\n  final int v;\n  bool forte() => v > 1;\n}\n", [("f", 1, 11), ("Texto.limpo", 13, 13), ("Id.valido", 16, 16), ("Cor.forte", 22, 22)]),
    ("f(String t) => \"'${t.replaceAll(r'\\', r'\\\\').replaceAll(\"'\", r\"\\'\")}'\";\nclass P extends N<({int a, String b})> {\n  P.de(this.x) : a = switch (x) {\n         A() => 1,\n       }, b = <int>{} {\n    x.y();\n  }\n"
     "  ({int a, String b}) build() => (a: 1, b: 'x');\n  (String,) get arg => _$args;\n  List<({int a})> on() {\n    return [];\n  }\n  int _$c() => 1;\n}\n", [("f", 1, 1), ("P.de", 3, 7), ("P.build", 8, 8), ("P.arg", 9, 9), ("P.on", 10, 12), ("P._$c", 13, 13)]),
    ("final rotas = {\n  '/': (BuildContext c) => const Home(),\n  '/x': (c) {\n    return Loja('a');\n  },\n};\nfinal app = App(\n  onPressed: () {\n    sair();\n  },\n);\nmain() {\n}\n", [("main", 12, 13)]),
]
CASES = [(suffix, *case) for suffix, cases in ((".go", GO), (".rs", RUST), (".java", JAVA), (".cs", CS), (".php", PHP), (".kt", KT), (".swift", SWIFT), (".dart", DART),
                                                   (".c", C), (".cc", C + CPP), (".rb", RUBY)) for case in cases]


@pytest.mark.parametrize("suffix, source, expected", CASES)
def test_definitions(suffix, source, expected):
    found = question_focus.definitions("a" + suffix, source)
    assert [(d.name, d.first, d.last) for d in found] == expected
    assert all(len(line) <= len(text) for line, text in zip(_masked(suffix, source), source.split("\n")))


@pytest.mark.parametrize("suffix", [".go", ".rs", ".java", ".cs", ".php", ".kt", ".swift", ".dart", ".cc", ".rb"])
@pytest.mark.parametrize("piece", ["{", "(", "class A {\n", "void f(\n", "fun f() =\n", "fun f(a) =\n\n\n", "impl<", "impl A for\n", "func f[", "int f(a) =>\n",
                                   "function f(\n", "\"", "@\"", "<<<A\n", "#if\n", "a.b(c) {\n", "<", "List<A> f(int a)\n", "[A(", "`", "R\"(", "a::b(", "template<", "#else\n", "#if 1\n",
                                   "a(b) {} ", "def f\n", "def f(", "end\n", "<<~A\n", "<<A, ", "#{", "\"\\(", "#\"", "func a() -> ", "extension A ", "'${", "'''${'", "r'", "f() : a = ", "int get x", "operator ", "operator ==(", "f() async "])
def test_hostile_sources_stay_fast(suffix, piece):
    source = ("<?php\n" if suffix == ".php" else "") + "class X {\n" + piece * (200_000 // len(piece))
    started = time.monotonic()
    usage_context._uses("a" + suffix, source, {"total"}, question_focus.definitions("a" + suffix, source), "total")
    assert time.monotonic() - started < 6


PROJECTS = {
    ".cs": ("public class Loja\n{\n    public int Total(int[] x)\n    {\n        return x.Length;\n    }\n\n    public int Fechar(int[] x) => Total(x);\n}\n",
            "public class LojaTests\n{\n    public void Soma()\n    {\n        new Loja().Fechar(null);\n    }\n}\n", "Total", "Fechar", "tests/LojaTests.cs"),
    ".php": ("<?php\nclass Loja\n{\n    public function total($x)\n    {\n        return count($x);\n    }\n\n    public function fechar($x)\n    {\n"
             "        return $this->total($x);\n    }\n}\n",
             "<?php\nclass LojaTest\n{\n    public function testSoma()\n    {\n        (new Loja())->fechar([]);\n    }\n}\n", "total", "fechar", "tests/LojaTest.php"),
    ".kt": ("class Loja {\n    fun total(x: List<Int>): Int {\n        return x.size\n    }\n\n    fun fechar(x: List<Int>) = total(x)\n}\n",
            "class LojaTest {\n    fun soma() {\n        Loja().fechar(listOf())\n    }\n}\n", "total", "fechar", "tests/LojaTest.kt"),
    ".swift": ("class Loja {\n    func total(_ x: [Int]) -> Int {\n        return x.count\n    }\n\n    func fechar(_ x: [Int]) -> Int { total(x) }\n}\n",
               "class LojaTests: XCTestCase {\n    func testSoma() {\n        _ = Loja().fechar([])\n    }\n}\n", "total", "fechar", "tests/LojaTests.swift"),
    ".dart": ("class Loja {\n  int total(List<int> x) {\n    return x.length;\n  }\n\n  int fechar(List<int> x) => total(x);\n}\n",
              "void main() {\n  test('soma', () {\n    Loja().fechar([]);\n  });\n}\n", "total", "fechar", "test/loja_test.dart"),
    ".c": ("static int total(int *x)\n{\n    return x[0];\n}\n\nint fechar(int *x)\n{\n    return total(x);\n}\n",
           "#include \"Loja.h\"\nint main(void)\n{\n    return fechar(0);\n}\n", "total", "fechar", "tests/test_loja.c"),
    ".cc": ("int Loja::total(int* x) {\n  return x[0];\n}\n\nint Loja::fechar(int* x) {\n  return total(x);\n}\n",
            "TEST(Loja, Soma) {\n  EXPECT_EQ(1, Loja().fechar(nullptr));\n}\n", "total", "fechar", "src/loja_unittest.cc"),
    ".rb": ("class Loja\n  def total(x)\n    x.size\n  end\n\n  def fechar(x)\n    total(x)\n  end\nend\n",
            "class LojaTest < Minitest::Test\n  def test_soma\n    Loja.new.fechar([])\n  end\nend\n", "total", "fechar", "test/loja_test.rb"),
}


def ask(tmp_path, files, question, budget=32_000):
    fixture_repository(tmp_path / "repo", files, "Linguagens")
    return asked(tmp_path, question, budget)


def asked(tmp_path, question, budget=32_000):
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(budget=budget), GitScope(tmp_path / "repo", ".", tmp_path / "p"))
    return prompt.sources


@pytest.mark.parametrize("suffix", PROJECTS)
def test_a_question_sends_the_function_and_not_the_file(tmp_path, suffix):
    source, test, name, caller, test_path = PROJECTS[suffix]
    big = source + "".join(f"\n{'#' if suffix == '.rb' else '//'} filler {n}" for n in range(400))
    files = {f"src/Loja{suffix}": big, test_path: test, f"src/Outra{suffix}": source.replace("Loja", "Outra").replace(name, "x").replace(caller, "y")}
    found = ask(tmp_path, files, f"o que faz {name}() em src/Loja{suffix}?")
    assert found.paths == (f"src/Loja{suffix}",) and found.size_bytes < 600 and "filler" not in found.text and name in found.text


@pytest.mark.parametrize("suffix", PROJECTS)
def test_the_uses_and_the_tests_are_found(tmp_path, suffix):
    source, test, name, caller, test_path = PROJECTS[suffix]
    files = {f"src/Loja{suffix}": source, test_path: test}
    found = ask(tmp_path, files, f"quem chama {name}()?")
    assert found.paths == (f"src/Loja{suffix}",) and caller in found.text
    assert asked(tmp_path, f"quais testes cobrem {name}()?").notes[-1].startswith(f"testes que chegam a {name} por quem a chama: {test_path}:")


def test_overloads_of_the_cited_file_go_together(tmp_path):
    source = "class A\n{\n    int F(int a)\n    {\n        return 1;\n    }\n\n    int F(string b)\n    {\n        return 2;\n    }\n" + "    // x\n" * 300 + "}\n"
    found = ask(tmp_path, {"a.cs": source}, "o que faz F() em a.cs?")
    assert "return 1;" in found.text and "return 2;" in found.text and "// x" not in found.text


def test_a_function_that_the_cited_file_lacks_keeps_the_whole_file(tmp_path):
    found = ask(tmp_path, {"a.cs": "class A\n{\n    int F()\n    {\n        return 1;\n    }\n}\n"}, "o que faz Falta() em a.cs?")
    assert found.paths == ("a.cs",) and "return 1;" in found.text


def test_a_secret_blocks_the_file_of_the_function(tmp_path):
    source = "class A\n{\n    string k = \"ghp_" + "a1B2" * 9 + "\";\n    int F()\n    {\n        return 1;\n    }\n}\n"
    with pytest.raises(ValueError, match="segredo"):
        ask(tmp_path, {"a.cs": source}, "o que faz F() em a.cs?")


def test_a_class_before_the_name_chooses_the_method_of_a_large_scope(tmp_path):
    """`Get` alone has too many homonyms. The class, or the namespace and the class, tells which one is asked."""
    body = "{\n  return 1;\n}\n"
    files = {f"db/c{n}.cc": f"int C{n}::Get(int a) {body}" + f"// filler {n}\n" * 300 for n in range(40)}
    fixture_repository(tmp_path / "repo", files, "Linguagens")
    for question in ("o que faz C7::Get()?", "explique loja::C7::Get", "o que faz C7.Get()?"):
        found = asked(tmp_path, question)
        assert found.paths == ("db/c7.cc",) and "int C7::Get(int a)" in found.text and found.size_bytes < 400


def test_the_header_of_a_nested_type_is_not_the_class_of_the_method(tmp_path):
    source = "struct Banco::Estado {\n  int a;\n};\nint Banco::Ler(int a) {\n  return a;\n}\n" + "// x\n" * 300
    found = ask(tmp_path, {"b.cc": source}, "o que faz Ler() em b.cc?")
    assert "Banco::Ler" in found.text and "Estado" not in found.text


def test_a_c_header_and_its_sources_are_the_same_language(tmp_path):
    files = {"loja.h": "static inline int total(int a) {\n    return a;\n}\n", "a.c": "int f(void) {\n    return total(1);\n}\n",
             "b.cpp": "int g() {\n    return total(2);\n}\n", "c.py": "def total(a):\n    return a\n"}
    found = ask(tmp_path, files, "quem chama total() em loja.h?")
    assert set(found.paths) >= {"loja.h", "a.c", "b.cpp"}
