"""A pasted error sends the code where it happened, in the way each tool writes it on Windows and elsewhere."""
import time

import pytest

from anaconda_harness import error_places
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
    other = prepared(project, first.replace("total.js:7", "total.js:2").replace("caixa.py:7", "caixa.py:12"), chat)[2].sources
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
        list(error_places._written(error_places.without_shell(text)))
        error_places._MESSAGE.search(text), error_places._SETUP.search(text), error_places._ANY_FILE.sub("", text)
        assert time.perf_counter() - start < 2.0, text[:20]
