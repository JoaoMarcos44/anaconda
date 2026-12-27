"""`total()` in a question: every language and every size of project sends the function, its overloads and its helpers."""
import pytest

from anaconda_harness import java_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

CLASS = "class C{n} {{\n  int total{n}(int a) {{\n    return dobro{n}(a);\n  }}\n  int dobro{n}(int a) {{\n    return a * 2;\n  }}\n}}\n"
SOURCES = {
    ".py": "class C{n}:\n    def total{n}(self, a):\n        return self.dobro{n}(a)\n\n    def dobro{n}(self, a):\n        return a * 2\n",
    ".go": "package a\n\nfunc total{n}(a int) int {{\n\treturn dobro{n}(a)\n}}\n\nfunc dobro{n}(a int) int {{\n\treturn a * 2\n}}\n",
    ".ts": "export function total{n}(a: number) {{\n  return dobro{n}(a)\n}}\n\nfunction dobro{n}(a: number) {{\n  return a * 2\n}}\n",
    ".rs": "pub fn total{n}(a: i32) -> i32 {{\n    dobro{n}(a)\n}}\n\nfn dobro{n}(a: i32) -> i32 {{\n    a * 2\n}}\n",
    ".java": CLASS, ".cs": CLASS, ".cc": CLASS,
    ".rb": "class C{n}\n  def total{n}(a)\n    dobro{n} a\n  end\n\n  def dobro{n}(a)\n    a * 2\n  end\nend\n",
    ".c": "static int dobro{n}(int a) {{\n    return a * 2;\n}}\n\nint total{n}(int a) {{\n    return dobro{n}(a);\n}}\n",
    ".php": "<?php\nclass C{n} {{\n  function total{n}($a) {{\n    return $this->dobro{n}($a);\n  }}\n  function dobro{n}($a) {{\n    return $a * 2;\n  }}\n}}\n",
    ".kt": "class C{n} {{\n  fun total{n}(a: Int) = dobro{n}(a)\n\n  fun dobro{n}(a: Int): Int {{\n    return a * 2\n  }}\n}}\n",
    ".swift": "class C{n} {{\n  func total{n}(_ a: Int) -> Int {{\n    self.dobro{n}(a)\n  }}\n\n  func dobro{n}(_ a: Int) -> Int {{\n    a * 2\n  }}\n}}\n",
}
OTHERS = {"x/Outro.java": "class Outro {\n  int x() {\n    return 1;\n  }\n}\n", "x/o.py": "def o():\n    return 1\n"}


def filler(suffix, lines=150):
    return ("# filler\n" if suffix in {".py", ".rb"} else "// filler\n") * lines


def asked(tmp_path, files, question, budget=32_000):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files, "Chamadas")
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(budget=budget), GitScope(tmp_path / "repo", ".", tmp_path / "p"))
    return prompt.sources


@pytest.mark.parametrize("suffix", SOURCES)
@pytest.mark.parametrize("others", [{}, OTHERS], ids=["alone", "mixed"])
def test_a_small_project_sends_the_function_and_its_helper(tmp_path, suffix, others):
    """It used to send every file, or to refuse the question when the project also had a Java file."""
    files = {f"src/m{n}{suffix}": SOURCES[suffix].format(n=n) + filler(suffix) for n in range(5)}
    for question in ("o que faz total3()?", "explique `total3`"):
        found = asked(tmp_path, {**files, **others}, question)
        assert found.paths == (f"src/m3{suffix}",)
        assert "total3" in found.text and "* 2" in found.text and "filler" not in found.text and found.size_bytes < 500


def test_a_tiny_project_still_sends_its_files(tmp_path):
    files = {f"m{n}.go": SOURCES[".go"].format(n=n) for n in range(3)}
    assert len(asked(tmp_path, files, "o que faz total1()?").paths) == 3


def test_every_function_of_the_question_goes(tmp_path):
    files = {f"m{n}.cs": SOURCES[".cs"].format(n=n) + filler(".cs") for n in range(5)}
    found = asked(tmp_path, files, "por que `C1.total1` difere de total3()?")
    assert set(found.paths) == {"m1.cs", "m3.cs"} and "filler" not in found.text


def test_a_name_that_is_not_a_function_keeps_the_whole_files(tmp_path):
    files = {f"m{n}.cs": SOURCES[".cs"].format(n=n) + filler(".cs") for n in range(3)}
    found = asked(tmp_path, files, "`TaxaPadrao` muda o que total1() devolve?")
    assert len(found.paths) == 3


def test_an_ambiguous_java_method_still_asks_for_the_file(tmp_path):
    files = {f"p{n}/Loja.java": CLASS.format(n="") for n in range(2)}
    with pytest.raises(ValueError, match="ambíguo"):
        asked(tmp_path, {**files, "x/o.go": SOURCES[".go"].format(n=9)}, "confira total()")


@pytest.mark.parametrize("suffix", [".go", ".py", ".ts", ".java"])
def test_mixed_project_needs_no_java_launcher_for_a_simple_name(tmp_path, monkeypatch, suffix):
    monkeypatch.setattr(java_context, "select", lambda *args, **kwargs: None)
    target = "src/m3" + suffix
    files = {target: SOURCES[suffix].format(n=3) + filler(suffix), **OTHERS}
    for question in ("o que faz total3()?", "explique `total3`"):
        found = asked(tmp_path, files, question)
        assert found.paths == (target,)
        assert "total3" in found.text and "* 2" in found.text and "filler" not in found.text


def test_java_without_launcher_still_checks_every_possible_declaration(tmp_path, monkeypatch):
    monkeypatch.setattr(java_context, "select", lambda *args, **kwargs: None)
    files = {"src/First.java": CLASS.format(n=3), "other/Second.java": CLASS.format(n=3)}
    with pytest.raises(ValueError, match="ambíguo"):
        asked(tmp_path, files, "confira total3()")


def test_java_syntax_fallback_is_not_a_verified_bundle_or_a_dependency_proof(tmp_path, monkeypatch):
    monkeypatch.setattr(java_context, "select", lambda *args, **kwargs: None)
    src = CLASS.format(n=3)
    files = {"src/C3.java": src}
    assert java_context.find_methods(files, ["total3"], tmp_path) == {"src/C3.java": {"total3": [(2, 4)]}}
    assert java_context.find_methods(files, ["total3"], tmp_path, require_bundle=True) is None
    assert java_context.find_methods(files, ["C3.total3"], tmp_path) == {"src/C3.java": {"C3.total3": [(2, 4)]}}
    assert java_context.find_methods(files, [], tmp_path, all_methods=True) is None
    assert not java_context.find_closures([(src, "total3")], tmp_path)[0].rows


def test_java_syntax_fallback_never_guesses_a_nested_or_repeated_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(java_context, "select", lambda *args, **kwargs: None)
    src = CLASS.format(n=3)
    assert java_context.find_methods({"M.java": src * 2}, ["C3.total3"], tmp_path) == {"M.java": {"C3.total3": [(0, 0)]}}
    nested = {"M.java": "class Outer {\n" + src + "}\n"}
    assert java_context.find_methods(nested, ["C3.total3"], tmp_path) is None
    assert java_context.find_methods(nested, ["Outer.C3.total3"], tmp_path) is None


@pytest.mark.parametrize("spelling", [r"to\u0074al3", "tot\u200bal3"])
def test_java_syntax_fallback_does_not_guess_an_escaped_name(tmp_path, monkeypatch, spelling):
    monkeypatch.setattr(java_context, "select", lambda *args, **kwargs: None)
    files = {"src/C3.java": CLASS.format(n=3).replace("total3", spelling), "other/C3.java": CLASS.format(n=3)}
    with pytest.raises(ValueError, match="JDK"):
        asked(tmp_path, files, "confira total3()")


def overloaded(count):
    body = "".join(f"  int total({', '.join(f'int p{i}' for i in range(n))}) {{\n    return base({n});\n  }}\n" for n in range(count))
    return "class Loja {\n" + body + "  int base(int n) {\n    return n * 7;\n  }\n" + filler(".java", 5_000) + "}\n"


@pytest.mark.parametrize("question", ["o que faz total()?", "o que faz Loja.total()?", "o que faz total() em src/Loja.java?"])
def test_the_overloads_of_a_method_are_one_answer(tmp_path, question):
    """`Gson.toJson` has eight. More than six homonyms used to refuse the question."""
    found = asked(tmp_path, {"src/Loja.java": overloaded(9)}, question)
    assert all(f"return base({n});" in found.text for n in range(9)) and "n * 7" in found.text
    assert "filler" not in found.text and not found.notes  # one file: there is no other to cite


def test_overloads_respect_the_budget(tmp_path):
    found = asked(tmp_path, {"src/Loja.java": overloaded(20)}, "o que faz total()?", budget=2_500)
    assert found.size_bytes <= 2_500 and "return base(0);" in found.text


def test_a_method_of_another_object_is_not_a_helper(tmp_path):
    source = ("class A {\n  int total(B b) {\n    return b.dobro(1) + Taxa.ler();\n  }\n  int dobro(int a) {\n    return a * 2;\n  }\n}\n"
              "class Taxa {\n  static int ler() {\n    return 3;\n  }\n}\n")
    found = asked(tmp_path, {"a.cs": source + filler(".cs", 600)}, "o que faz total() em a.cs?")
    assert "return 3;" in found.text and "a * 2" not in found.text


def test_a_long_helper_sends_its_signature(tmp_path):
    source = "int longo(int a) {\n" + "    a++;\n" * 200 + "    return a;\n}\n\nint total(int a) {\n    return longo(a);\n}\n"
    found = asked(tmp_path, {"a.c": source}, "o que faz total() em a.c?")
    assert "int longo(int a) {" in found.text and "a++;" not in found.text


@pytest.mark.parametrize("count", [9, 45])
@pytest.mark.parametrize("scope", ["small", "large"])
def test_a_common_name_sends_the_first_definitions_and_signatures(tmp_path, count, scope):
    """It used to send whole files, chosen among the ones that write the name."""
    files = {f"p{n:02}/a.go": f"package a\n\nfunc (t T{n:02}) Render(w int) int {{\n\treturn w + {n}00\n}}\n" + filler(".go", 60) for n in range(count)}
    files["a_test.go"] = "package a\n\nfunc (f Falso) Render(w int) int {\n\treturn 7\n}\n"
    if scope == "large":
        files |= {f"z/f{n:02}.py": f"def outra{n}():\n    return {n}\n" + filler(".py", 60) for n in range(60)}
    found = asked(tmp_path, files, "o que faz Render()?")
    assert found.notes == (f"nome com {count + 1} definições, aqui só as primeiras e a assinatura de outras (cite o arquivo): Render",)
    assert [f"return w + {n}00" in found.text for n in range(count)] == [n < 6 for n in range(count)]  # the test file comes last
    assert "func (t T08) Render(w int) int {" in found.text and "filler" not in found.text and found.size_bytes < 5_000
    assert ("T44" in found.text) is False


def test_a_secret_stays_out_of_a_common_name(tmp_path):
    files = {f"p{n}/a.go": f"package a\n\nfunc (t T{n}) Render() int {{\n\treturn {n}00\n}}\n" + filler(".go", 60) for n in range(9)}
    files["p0/a.go"] += "// ghp_" + "a1B2" * 9 + "\n"
    found = asked(tmp_path, files, "o que faz Render()?")
    assert "p0/a.go" not in found.paths and "ghp_" not in found.text and "return 100" in found.text


def test_a_name_declared_in_very_many_files_is_partial_and_says_so(tmp_path):
    """More files declare it than one lookup may read, and that used to send whole files."""
    files = {f"p{n:03}/a.go": f"package a\n\nfunc (t T{n:03}) Render() int {{\n\treturn {n}00\n}}\n" + filler(".go", 60) for n in range(200)}
    found = asked(tmp_path, files, "o que faz Render()?")
    assert found.notes == ("nome com pelo menos 64 definições, aqui só as primeiras e a assinatura de outras (cite o arquivo): Render",)
    assert "return 500" in found.text and "return 600" not in found.text and "filler" not in found.text and found.size_bytes < 5_000


def test_a_name_written_in_very_many_files_with_one_definition(tmp_path):
    files = {f"p{n:03}/a.go": f"package a\n\nfunc F{n:03}() int {{\n\tvar Render = {n}\n\treturn Render\n}}\n" + filler(".go", 60) for n in range(200)}
    files["a.go"] = "package a\n\nfunc Render() int {\n\treturn 7\n}\n"
    found = asked(tmp_path, files, "o que faz Render()?")
    assert found.paths == ("a.go",) and "return 7" in found.text


@pytest.mark.parametrize("question", ["o que faz vazia?()?", "explique `vazia?`", "explique Lista.vazia?()", "explique `Lista#vazia?`", "por que `vazia?` falha?"])
def test_a_ruby_predicate_keeps_its_mark(tmp_path, question):
    source = "class Lista\n  def vazia\n    :outra\n  end\n\n  def vazia?\n    tamanho.zero?\n  end\n\n  def tamanho\n    @itens.size\n  end\nend\n"
    found = asked(tmp_path, {"lista.rb": source + filler(".rb"), "b.rb": "x = 1\n" + filler(".rb")}, question)
    assert "def vazia?" in found.text and "@itens.size" in found.text and ":outra" not in found.text and "filler" not in found.text


def test_a_question_mark_is_not_part_of_other_names():
    from anaconda_harness.question_mentions import named_words
    assert named_words("por que total() falha?") == ("total",)
    assert named_words("isso funciona? o `total` some!") == ("total",)
    assert named_words("needs_work?() e outra_coisa()") == ("needs_work?", "outra_coisa")
