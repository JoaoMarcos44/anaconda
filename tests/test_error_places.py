"""A pasted error sends the code where it happened, in the way each tool writes it on Windows and elsewhere."""
import time

import pytest

from anaconda_harness import error_places, error_text
from anaconda_harness.cited_files import NotCommitted
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.source_offer import about_the_code

PY = "import os\n\nTAXA = 3\n\n\ndef abrir(x):\n    y = x + 11\n    return y\n\n\ndef fechar(x):\n    z = x + 77\n    return z\n"
JS = "export function soma(a, b) {\n  const total = a + b;\n  return total;\n}\n\nexport function resto(a, b) {\n  const sobra = a % b;\n  return sobra;\n}\n"
JAVA = "package com.loja;\n\npublic class Caixa {\n    public int soma(int a, int b) {\n        return a + b;\n    }\n\n    public int resto(int a, int b) {\n        return a % b;\n    }\n}\n"
CS = "namespace Loja {\n    public class Venda {\n        public int Soma(int a, int b) {\n            return a + b;\n        }\n\n        public int Resto(int a, int b) {\n            return a % b;\n        }\n    }\n}\n"
LARGE = "def antes():\n    return 1\n\n\n" + "# texto\n" * 9_000 + "def longe(x):\n    return x + 5\n"
FILES = {
    "src/loja/caixa.py": PY, "web/total.js": JS, "app/src/main/java/com/loja/Caixa.java": JAVA, "Loja/Venda.cs": CS, "src/loja/grande.py": LARGE, "a/util.py": "def u():\n    return 1\n",
    "b/util.py": "def u():\n    return 2\n", "README.md": "# Loja\n\n## Como instalar\n\n    pip install -r requirements.txt\n", "main.py": "from src.loja.caixa import abrir\n\nif __name__ == '__main__':\n    abrir(1)\n",
} | {f"m{n}.py": f"def f{n}():\n    return {n}\n" + "# filler\n" * 900 for n in range(20)}
ROOT = "C:\\Users\\Ana Maria\\loja\\"
NOISE = "+ python app.py 2>&1\n+ ~~~~~~~~~~~~~~~~~~\n    + CategoryInfo          : NotSpecified: (Traceback (most recent call last)::String) [], RemoteException\n    + FullyQualifiedErrorId : NativeCommandError\n \n"
CAIXA, JS_PATH, JAVA_PATH, CS_PATH = "src/loja/caixa.py", "web/total.js", "app/src/main/java/com/loja/Caixa.java", "Loja/Venda.cs"
ERRORS = [
    (f'Traceback (most recent call last):\n  File "C:\\Python313\\Lib\\runpy.py", line 9, in x\n  File "{ROOT}src\\loja\\caixa.py", line 12, in fechar\n    z = x + 77\nTypeError: x', CAIXA, 12),
    (f'python : Traceback (most recent call last):\nAt line:1 char:1\n{NOISE}  File "{ROOT}src\\loja\\caixa.py", line 12, in fechar\nTypeError: x', CAIXA, 12),
    (f'python : Traceback (most recent call last):\nNo linha:1 caractere:1\n{NOISE}  File "{ROOT}src\\loja\\caixa.py", line 12, in fechar\nTypeError: x', CAIXA, 12),
    ("src\\loja\\caixa.py:12: AssertionError\n=== short test summary info ===\nFAILED tests/test_x.py::test_a - assert 1 == 2", CAIXA, 12),
    ("src\\loja\\caixa.py:12: error: Incompatible types in assignment  [assignment]\nFound 1 error in 1 file", CAIXA, 12),
    ("src\\loja\\caixa.py:12:5: F841 Local variable `z` is assigned to but never used\nFound 1 error.", CAIXA, 12),
    (f"TypeError: x is not a function\n    at resto ({ROOT}web\\total.js:7:15)\n    at Module._compile (node:internal/modules/cjs/loader:1554:14)", JS_PATH, 7),
    (f"TypeError: x\n    at resto (file:///{ROOT.replace(chr(92), '/')}web/total.js:7:15)\n    at C:\\loja\\node_modules\\x\\index.js:3:1", JS_PATH, 7),
    (f"{ROOT}web\\total.js\n  7:5  error  'x' is not defined  no-undef\n\n✖ 1 problem (1 error, 0 warnings)", JS_PATH, 7),
    ("web\\total.js(7,5): error TS2322: Type 'string' is not assignable to type 'number'.\n\nFound 1 error.", JS_PATH, 7),
    ("web/total.js:7:5 - error TS2322: Type 'string' is not assignable to type 'number'.\n\n7   x\n    ~", JS_PATH, 7),
    (f"{ROOT}app\\src\\main\\java\\com\\loja\\Caixa.java:9: error: cannot find symbol\n    a.x();\n     ^", JAVA_PATH, 9),
    (f"[ERROR] /{ROOT.replace(chr(92), '/')}app/src/main/java/com/loja/Caixa.java:[9,10] cannot find symbol", JAVA_PATH, 9),
    ('Exception in thread "main" java.lang.ArithmeticException: / by zero\n\tat com.loja.Caixa.resto(Caixa.java:9)\n\tat java.base/java.lang.Thread.run(Thread.java:840)', JAVA_PATH, 9),
    (f"Unhandled exception. System.DivideByZeroException: x\n   at Loja.Venda.Resto(Int32 a, Int32 b) in {ROOT}Loja\\Venda.cs:line 8\n   at Program.Main()", CS_PATH, 8),
    (f"Exceção sem tratamento. System.DivideByZeroException: x\n   em Loja.Venda.Resto(Int32 a, Int32 b) na {ROOT}Loja\\Venda.cs:linha 8", CS_PATH, 8),
    (f"Loja\\Venda.cs(8,13): error CS0103: The name 'x' does not exist in the current context [{ROOT}Loja\\Loja.csproj]", CS_PATH, 8),
    (f"Loja\\Venda.cs(8,13): error CS0103: x [{ROOT}Loja\\Loja.csproj]".replace("\n", "\r\n") + "\r\n\r\nBuild FAILED.\r\n", CS_PATH, 8),
]


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("erros")
    fixture_repository(root / "repo", FILES, "Erros")
    (root / "repo" / "src" / "novo.py").write_text("def g():\n    return h()\n", encoding="utf-8")
    return GitScope(root / "repo", ".", root / "p")


def prepared(project, question, chat=None):
    return (chat or Conversation())._prepare(question, ChatSettings(), project)


@pytest.mark.parametrize("before", ["", "por que dá esse erro?\n\n"])
@pytest.mark.parametrize("text, path, line", ERRORS)
def test_the_function_of_the_error_goes(project, text, path, line, before):
    question = before + text
    prompt = prepared(project, question)[2]
    found = prompt.sources
    assert found.paths == (path,) and line in found.lines_by_path[0][1] and found.size_bytes < 1_200
    assert prompt.messages[-1]["content"] == question  # the model reads the error as it was pasted
    assert about_the_code(project, question)


def test_each_place_of_the_error_goes_and_the_note_says_which(project):
    text = f"TypeError: x\n    at resto ({ROOT}web\\total.js:7:15)\n    at abrir ({ROOT}src\\loja\\caixa.py:7:1)\n    at longe ({ROOT}src\\loja\\grande.py:9006:1)"
    found = prepared(project, text)[2].sources
    assert found.paths == (JS_PATH, CAIXA, "src/loja/grande.py") and found.notes == ("linhas do erro colado: web/total.js:7, src/loja/caixa.py:7, src/loja/grande.py:9006",)
    assert "a % b" in found.text and "x + 11" in found.text and "x + 5" in found.text and "x + 77" not in found.text and found.size_bytes < 2_000


def test_python_starts_with_the_call_that_failed(project):
    text = f'Traceback (most recent call last):\n  File "{ROOT}main.py", line 4, in <module>\n  File "{ROOT}src\\loja\\caixa.py", line 7, in abrir\nTypeError: x'
    assert prepared(project, text)[2].sources.paths == (CAIXA, "main.py")


def test_another_error_brings_other_sources_and_a_question_about_it_keeps_them(project):
    chat = Conversation()
    first = f"x\n    at resto ({ROOT}web\\total.js:7:15)\n    at abrir ({ROOT}src\\loja\\caixa.py:7:1)"
    assert prepared(project, first, chat)[2].sources.paths == (JS_PATH, CAIXA)
    assert prepared(project, "e como eu evito isso?", chat)[2].sources.paths == (JS_PATH, CAIXA)
    other = prepared(project, first.replace("resto (", "soma (").replace("total.js:7", "total.js:2").replace("abrir (", "fechar (").replace("caixa.py:7", "caixa.py:12"), chat)[2].sources
    assert "a + b" in other.text and "x + 77" in other.text and "a % b" not in other.text


@pytest.mark.parametrize("text", [
    "npm error code ENOENT\nnpm error path C:\\loja\\package.json\nnpm error A complete log of this run can be found in: C:\\Users\\ana\\npm-cache\\_logs\\2026-debug-0.log",
    f"pytest : The term 'pytest' is not recognized as the name of a cmdlet, function, script file, or operable program.\nAt line:1 char:1\n{NOISE}",
    f"npm : O arquivo C:\\Program Files\\nodejs\\npm.ps1 não pode ser carregado porque a execução de scripts foi desabilitada neste sistema.\nNo linha:1 caractere:1\n{NOISE}",
    'Traceback (most recent call last):\n  File "C:\\outro\\app.py", line 1, in <module>\n    import flask\nModuleNotFoundError: No module named \'flask\'',
    "Error: Cannot find module 'express'\nRequire stack:\n- C:\\outro\\server.js\n    at Module._resolveFilename (node:internal/modules/cjs/loader:1140:15)",
])
def test_a_missing_program_or_package_sends_how_to_install(project, text):
    found = prepared(project, "como resolvo?\n" + text)[2].sources
    assert "README.md" in found.paths and "pip install" in found.text
    assert not about_the_code(project, text)


@pytest.mark.parametrize("text", [
    "C:\\Python313\\python.exe: can't open file 'C:\\\\outro\\\\app.py': [Errno 2] No such file or directory",
    'Traceback (most recent call last):\n  File "C:\\outro\\coisa.py", line 9, in rodar\n    x()\nTypeError: x',
    "\\\\servidor\\outro\\coisa.py:12: SyntaxError: invalid syntax",
    "PermissionError: [WinError 32] O arquivo já está sendo usado por outro processo: 'C:\\\\Users\\\\ana\\\\db.sqlite'",
])
def test_a_file_of_the_computer_in_an_error_is_not_a_wrong_citation(project, text):
    assert prepared(project, text)[2].sources is not None


def test_a_file_of_the_project_without_a_line_goes(project):
    assert prepared(project, "warning: in the working copy of 'src/loja/caixa.py', LF will be replaced by CRLF the next time Git touches it")[2].sources.paths[0] == CAIXA


@pytest.mark.parametrize("question", ["o que faz src/novo.py?", "src\\novo.py:2: NameError: name 'h' is not defined"])
def test_a_file_without_a_commit_is_named(project, question):
    for ask in (lambda: prepared(project, question), lambda: about_the_code(project, question)):
        with pytest.raises(NotCommitted, match="src/novo.py está na pasta, mas não no último commit"):
            ask()


@pytest.mark.parametrize("question, message", [
    ("o que faz util.py?", "Mais de um arquivo tem o nome util.py: a/util.py, b/util.py"), ("o que faz caixas.py?", "Você quis dizer src/loja/caixa.py"),
    ("o que faz src/xyzzy.py?", "Arquivo citado ausente ou ambíguo"),
])
def test_a_wrong_citation_says_what_to_do(project, question, message):
    with pytest.raises(ValueError, match=message):
        prepared(project, question)


def test_a_file_outside_the_scope_says_so(project):
    with pytest.raises(ValueError, match="main.py fica fora do escopo atual, src"):
        prepared(GitScope(project.location, "src", project.profile), "o que faz main.py?")


def test_the_places_need_the_same_folders(project):
    known = error_places._by_name(FILES)
    assert error_places._committed("C:\\loja\\web\\total.js", known) == JS_PATH and error_places._committed("/mnt/c/x/a/util.py", known) == "a/util.py"
    assert error_places._committed("util.py", known) is None and error_places._committed("C:\\loja\\caixa.py", known) == CAIXA and error_places._committed("C:\\outro\\main.py", known) == "main.py"
    assert error_places._committed("C:\\outro\\util.py", known) is None and error_places._committed("", known) is None


@pytest.mark.parametrize("question", ["compare a/util.py e b/util.py", "corrija o erro da função abrir", "", "x" * 5_000, "a: b: c(1,2)"])
def test_a_question_stays_as_it_is(project, question):
    assert error_places.marked(question, lambda: pytest.fail("no need to read the commit") if "util" not in question else None) == question


def test_a_long_text_is_quick():
    for text in ("a/" * 30_000, "C:\\" * 20_000, "a.b" * 20_000, "\n".join(["x" * 999 + ".py"] * 60), "at " * 20_000, " " * 60_000, "File \"" * 10_000, ("a.py:1:" * 140 + "\n") * 60, ("w." * 499 + "\n") * 60):
        start = time.perf_counter()
        list(error_text.written(error_text.without_shell(text)))
        error_text.MESSAGE.search(text), error_text.SETUP.search(text), error_text.ANY_FILE.sub("", text)
        assert time.perf_counter() - start < 2.0, text[:20]


MOVED = [
    ('Traceback (most recent call last):\n  File "{path}", line 19, in fechar\n    z = x + 77\nTypeError: x', CAIXA, 12, 19),
    ('Traceback (most recent call last):\n  File "{path}", line 19, in fechar\nTypeError: x', CAIXA, 11, 19),
    ("    def test_a():\n>       z = x + 77\nE       TypeError: x\n\n{path}:19: TypeError\n", CAIXA, 12, 19),
    ("{path}:17\n  const sobra = a % b;\n        ^\n\nTypeError: x\n    at resto ({path}:17:15)", JS_PATH, 7, 17),
    ("TypeError: x\n    at Object.resto ({path}:17:15)", JS_PATH, 6, 17),
    ("{path}:17:5 - error TS2322: x\n\n17   const sobra = a % b;\n     ~~~~~", JS_PATH, 7, 17),
    ("      16 |\n    > 17 |   const sobra = a % b;\n         |   ^\n\n      at resto ({path}:17:21)", JS_PATH, 7, 17),
    ("{path}:19: error: cannot find symbol\n        return a % b;\n               ^", JAVA_PATH, 9, 19),
    ("x\n\tat com.loja.Caixa.resto(Caixa.java:19)", JAVA_PATH, 8, 19),
    ("Unhandled exception. x\n   at Loja.Venda.Resto(Int32 a, Int32 b) in {path}:line 88", CS_PATH, 7, 88),
]


@pytest.mark.parametrize("folder", ["", ROOT])
@pytest.mark.parametrize("text, path, line, typed", MOVED)
def test_the_code_of_the_error_finds_its_line_in_the_commit(project, text, path, line, typed, folder):
    found = prepared(project, text.replace("{path}", folder + path.replace("/", "\\")))[2].sources
    assert found.paths == (path,) and line in found.lines_by_path[0][1] and found.size_bytes < 1_200
    assert f"linhas do erro que ficam em outro lugar no commit: {typed} → {path}:{line}" in found.notes


def test_code_that_the_commit_does_not_have_is_said(project):
    text = f'Traceback (most recent call last):\n  File "{ROOT}src\\loja\\caixa.py", line 12, in fechar\n    z = x + 99\nTypeError: x'
    found = prepared(project, text)[2].sources
    assert found.notes == ("linhas do erro colado: src/loja/caixa.py:12", "lugares em que o erro mostra um código que o commit não tem: src/loja/caixa.py:12") and "x + 77" in found.text


@pytest.mark.parametrize("line, code, name, expected", [
    ("\tat com.loja.Caixa.resto(Caixa.java:9)", "", "Caixa.resto", 9), ("    at async Caixa.fechar (C:\\loja\\web\\total.js:9:1)", "", "Caixa.fechar", 9), ("C:/loja/a.rb:9:in 'A::Caixa#fechar?': x", "", "Caixa.fechar?", 9),
    ("C:/loja/a.rb:9:in `block in fechar'", "", "fechar", 9), ("main.go:9:2: undefined: x", "", "", 9), ("loja/pkg.(*Caixa).Fechar(0x1)\n\tC:/loja/a.go:9 +0x1a", "", "Caixa.Fechar", 9),
    ('  File "a.py", line 9, in <module>\n    main()', "main()", "", 9), ('  File "a.py", line 9, in f\n  File "b.py", line 8, in g', "", "f", 9), ("a.rs:9:5\n  |\n9 |     let x = 1;\n  |  ^", "let x = 1;", "", 9),
])
def test_the_code_and_the_function_that_an_error_shows(line, code, name, expected):
    place = next(error_text.written(line))
    assert (place.line, place.code, place.name) == (expected, code, name)


def recursion(times):
    return "Traceback (most recent call last):\n" + f'  File "{ROOT}src\\loja\\caixa.py", line 7, in abrir\n    y = x + 11\n' * times + "RecursionError: maximum recursion depth exceeded"


def test_a_long_error_keeps_its_start_its_end_and_each_kind():
    kinds = [f"src\\a{n}.cs({n + 1},5): error CS{1000 + n}: x" for n in range(20)]
    text = "o que houve?\n\n" + "\n".join(["Compilando..."] + [f"src\\b{n}.cs({n + 1},5): error CS0103: O nome 'x{n}' não existe" for n in range(700)] + kinds + ["COMPILAÇÃO COM FALHA.", "    720 Erro(s)"])
    shorter, left_out = error_text.shortened(text, 8_000)
    assert len(shorter.encode()) <= 8_000 and shorter.startswith("o que houve?\n\nCompilando...") and shorter.endswith("    720 Erro(s)") and all(kind in shorter for kind in kinds)
    assert left_out > 600 and shorter.count("CS0103") == 11 and shorter.count("\n") + 1 + left_out == text.count("\n") + 1 + shorter.count("[… ")


@pytest.mark.parametrize("text", [
    "def f():\n    return 1\n" * 4_000, "explique o que é uma falha " * 800, "ValueError: x\n" * 20, "", "ValueError: x",
], ids=["long-code", "long-question", "repeated-error", "empty", "single-error"])
def test_other_texts_are_not_shortened(text):
    assert error_text.shortened(text, 8_000) == (text, 0)


def test_a_line_without_end_is_cut():
    shorter, left_out = error_text.shortened("C:\\loja\\a.min.js:1\n" + "x" * 500_000 + "\n   ^\nTypeError: x is not a function", 8_000)
    assert left_out == 0 and len(shorter) < 1_200 and shorter.endswith("TypeError: x is not a function")


def test_a_recursion_still_finds_its_function(project):
    shorter, left_out = error_text.shortened(recursion(900), 8_000)
    assert left_out > 1_700 and len(shorter) < 3_000 and prepared(project, shorter)[2].sources.paths == (CAIXA,)


def test_shortening_is_quick():
    for text in ("ValueError: x\n" + "a/b.py:1: " * 60_000, "ValueError: x\n" * 60_000, "ValueError: '" + "\"" * 300_000, "\n".join(f"E{n}rror: a.py:{n}" for n in range(40_000)) + "\nValueError: x"):
        start = time.perf_counter()
        error_text.shortened(text, 8_000)
        assert time.perf_counter() - start < 3.0, text[:20]


@pytest.mark.parametrize("width", [40, 48, 60, 72, 80])
@pytest.mark.parametrize("text, path, line", [
    ('Traceback (most recent call last):\n  File "C:\\Users\\Ana Maria\\Documentos\\projetos\\loja\\src\\loja\\caixa.py", line 12, in fechar\n    z = x + 77\nTypeError: x', CAIXA, 12),
    ("C:\\Users\\Ana Maria\\Documentos\\projetos\\loja\\Loja\\Venda.cs(8,13): error CS0103: The name 'x' does not exist in the current context", CS_PATH, 8),
])
def test_a_path_that_the_width_of_the_window_broke(project, text, path, line, width):
    broken = "\n".join(part[start:start + width] for part in text.split("\n") for start in range(0, len(part), width))
    found = prepared(project, broken)[2].sources
    assert found.paths == (path,) and line in found.lines_by_path[0][1]


def test_lines_that_only_share_a_width_stay_apart():
    same = "src/loja/caixa.py:7: error: a coisa deu errado\n" * 3
    assert [(place.path, place.line) for place in error_text.written(same)] == [("src/loja/caixa.py", 7)] * 3


def test_wide_lines_are_joined_quickly():
    for line in ("/" * 990, "C:\\" * 330, "a/b " * 240, "File \"" * 140, "(" * 990, "a:1,1" * 190):
        start = time.perf_counter()
        list(error_text.written("\n".join([line] * 400)))
        assert time.perf_counter() - start < 3.0, line[:10]


def test_a_dotless_wrapped_path_can_end_with_an_extension_on_the_next_line():
    first = "src/" + "a" * 36
    second = "more/" + "b" * 35
    places = list(error_text.written(f"{first}\n{second}\n.py:42: error"))
    assert [(place.path, place.line) for place in places] == [(first + second + ".py", 42)]
    lint = list(error_text.written("src/app.ts\n  83:4  warning  unused"))
    assert [(place.path, place.line) for place in lint] == [("src/app.ts", 83)]


def test_shortening_recognizes_errors_outside_the_last_chunk_without_creating_a_word_boundary():
    text = "x" + "TypeError: " + "a" * (error_text._LONGEST_LINE - len("TypeError: "))
    assert error_text.shortened(text, 400) == (text, 0)
    middle = "Compare os erros.\n" + "outra linha\n" * 120 + "ValueError: x\n" + "detalhes\n" * 120
    shorter, omitted = error_text.shortened(middle, 800)
    assert "ValueError: x" in shorter and omitted > 0 and shorter.startswith("Compare os erros.")
