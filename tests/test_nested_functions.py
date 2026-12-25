"""A question about a function declared inside another one sends the function that holds it."""
import time

import pytest

from anaconda_harness import nested_functions
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

SOURCES = {
    ".py": "def fora(a):\n    @marca\n    def interna(b):\n        return b + 1\n    return interna(a)\n\n\ndef depois():\n    return 0\n",
    ".js": "function fora(a) {\n  const interna = async (b) => {\n    return b + 1\n  }\n  return interna(a)\n}\n\nfunction depois() {\n}\n",
    ".ts": "export function fora(a: number) {\n  function interna(b: number): number {\n    return b + 1\n  }\n  return interna(a)\n}\n\nfunction depois() {\n}\n",
    ".go": "package a\n\nfunc fora(a int) int {\n\tinterna := func(b int) int {\n\t\treturn b + 1\n\t}\n\treturn interna(a)\n}\n\nfunc depois() {\n}\n",
    ".rs": "fn fora(a: i32) -> i32 {\n    let interna = |b| b + 1;\n    interna(a)\n}\n\nfn depois() {\n}\n",
    ".swift": "func fora(a: Int) -> Int {\n    func interna(_ b: Int) -> Int {\n        b + 1\n    }\n    return interna(a)\n}\n\nfunc depois() {\n}\n",
    ".kt": "fun fora(a: Int): Int {\n    val interna = { b: Int -> b + 1 }\n    return interna(a)\n}\n\nfun depois() {\n}\n",
    ".cc": "int fora(int a) {\n  auto interna = [&](int b) { return b + 1; };\n  return interna(a);\n}\n\nvoid depois() {\n}\n",
    ".cs": "class C {\n  int Fora(int a) {\n    int x = 1;\n    Func<int, int> interna = b => b + 1;\n    return interna(a);\n  }\n  void Depois() {\n  }\n}\n",
}
MANY = {f"a/f{n:02}.py": f"def outra{n}():\n    return {n}\n" + "# x\n" * 50 for n in range(60)}


def filler(suffix):
    return ("# filler\n" if suffix == ".py" else "// filler\n") * 300


def asked(tmp_path, files, question, budget=32_000):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files, "Internas")
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(budget=budget), GitScope(tmp_path / "repo", ".", tmp_path / "p"))
    return prompt.sources


@pytest.mark.parametrize("suffix", SOURCES)
@pytest.mark.parametrize("scope", ["small", "large"])
def test_the_holder_answers(tmp_path, suffix, scope):
    path = "z/m" + suffix
    files = {**(MANY if scope == "large" else {}), path: SOURCES[suffix] + filler(suffix)}
    for question in ("o que faz interna()?", f"o que faz interna() em {path}?", "explique `interna`"):
        found = asked(tmp_path, files, question)
        assert found.paths == (path,) and "b + 1" in found.text and "filler" not in found.text and "epois" not in found.text
        assert found.notes == ("função interna, declarada dentro de outra: interna",)
        assert found.size_bytes < 500


def test_a_function_of_its_own_comes_first(tmp_path):
    files = {"m.py": SOURCES[".py"] + "\n\ndef interna():\n    return 7\n" + filler(".py")}
    found = asked(tmp_path, files, "o que faz interna()?")
    assert "return 7" in found.text and not found.notes


def test_every_holder_goes_when_they_are_few(tmp_path):
    files = {f"m{n}.py": SOURCES[".py"].replace("b + 1", f"b + {n}") for n in range(3)}
    found = asked(tmp_path, files, "o que faz interna()?")
    assert found.paths == ("m0.py", "m1.py", "m2.py") and "depois" not in found.text


@pytest.mark.parametrize("line", ["interna = 3", "x.interna = lambda: 1", "# def interna(b):", "s = 'def interna(b):'", "interna(a)", "interna = total(a)"])
def test_a_variable_or_a_mention_is_not_a_function(tmp_path, line):
    assert nested_functions._holders("m.py", f"def fora(a):\n    {line}\n    return a\n", "interna") == []


def test_a_secret_blocks_the_holder(tmp_path):
    files = {"m.py": SOURCES[".py"] + "K = 'ghp_" + "a1B2" * 9 + "'\n"}
    with pytest.raises(ValueError, match="segredo"):
        asked(tmp_path, files, "o que faz interna() em m.py?")


@pytest.mark.parametrize("piece", ["interna = (", "def interna ", "let interna: ", "interna = [", "const ", "interna = a", "interna : a", "interna\t"])
def test_hostile_sources_stay_fast(piece):
    source = "function f() {\n" + ((piece * 1_000)[:1_900] + "\n") * 120 + "}\n"
    started = time.monotonic()
    nested_functions._holders("a.js", source, "interna")
    assert time.monotonic() - started < 4
