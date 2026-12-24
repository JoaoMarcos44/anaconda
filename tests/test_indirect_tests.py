"""Which tests cover a function: also the ones that arrive through the functions that call it."""
import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

SHOP = {
    "src/__init__.py": "",
    "src/imposto.py": "def taxa(itens):\n    return 1\n\n\ndef solta():\n    return 2\n",
    "src/loja.py": "from src.imposto import taxa\n\n\ndef total(itens):\n    return sum(itens) + taxa(itens)\n\n\n"
                   "def fechar(itens):\n    return total(itens)\n\n\ndef vender(itens):\n    return fechar(itens)\n",
    "tests/test_loja.py": "from src.loja import vender\n\n\ndef test_vender():\n    assert vender([1]) == 2\n",
    "tests/test_total.py": "from src.loja import total\n\n\ndef test_total():\n    assert total([1]) == 2\n",
}


def sources(tmp_path, question, files, budget=32_000):
    fixture_repository(tmp_path / "repo", files, "Cobertura")
    settings = ChatSettings(budget=budget)
    _, _, prompt, _ = Conversation()._prepare(question, settings, GitScope(tmp_path / "repo", ".", tmp_path / "profile"))
    return prompt.sources


def test_the_test_of_a_caller_is_shown_with_the_way_to_it(tmp_path):
    found = sources(tmp_path, "quais testes cobrem taxa()?", SHOP)
    assert found.notes == ("nenhum teste do escopo chama diretamente: taxa",
                           "testes que chegam a taxa por quem a chama: tests/test_total.py:5 (total), tests/test_loja.py:5 (vender)")
    assert set(found.paths) == {"src/imposto.py", "src/loja.py", "tests/test_total.py", "tests/test_loja.py"}
    for call in ("taxa(itens)", "return total(itens)", "return fechar(itens)", "vender([1])"):
        assert call in found.text


def test_a_direct_test_comes_first_and_is_not_repeated(tmp_path):
    found = sources(tmp_path, "which tests cover total()?", SHOP)
    assert found.notes == ("testes que chegam a total por quem a chama: tests/test_loja.py:5 (vender)",)
    assert found.text.index("tests/test_total.py (usos de total)") < found.text.index("caminho até os testes de total")


def test_a_function_that_no_test_reaches_says_only_that(tmp_path):
    found = sources(tmp_path, "solta() tem teste?", SHOP)
    assert found.paths == ("src/imposto.py",) and found.notes == ("nenhum teste do escopo chama diretamente: solta",)


def test_a_repeated_name_without_proof_is_not_a_way(tmp_path):
    files = {"a.js": "function taxa() {\n  return 1\n}\nfunction abrir() {\n  return taxa()\n}\n",
             "b.js": "function abrir() {\n  return 0\n}\n", "a.test.js": "test('abre', () => abrir())\n"}
    found = sources(tmp_path, "quais testes cobrem taxa()?", files)
    assert found.notes == ("nenhum teste do escopo chama diretamente: taxa",) and "a.test.js" not in found.paths


def test_a_unique_name_in_another_language_is_a_way(tmp_path):
    files = {"a.js": "function taxa() {\n  return 1\n}\nfunction abrir() {\n  return taxa()\n}\n",
             "a.test.js": "test('abre', () => abrir())\n"}
    found = sources(tmp_path, "quais testes cobrem taxa()?", files)
    assert found.notes[-1] == "testes que chegam a taxa por quem a chama: a.test.js:1 (abrir)" and "a.test.js" in found.paths


def test_a_cycle_of_calls_ends(tmp_path):
    files = {"a.py": "def x():\n    return y()\n\n\ndef y():\n    return z()\n\n\ndef z():\n    return x()\n",
             "test_a.py": "from a import y\n\n\ndef test_y():\n    y()\n"}
    found = sources(tmp_path, "quais testes cobrem x()?", files)
    assert found.notes[-1] == "testes que chegam a x por quem a chama: test_a.py:5 (y)"


def test_the_way_is_bounded(tmp_path):
    chain = "def f0():\n    return 0\n" + "".join(f"\n\ndef f{n}():\n    return f{n - 1}()\n" for n in range(1, 12))
    far = {"a.py": chain, "test_a.py": "from a import f9\n\n\ndef test_f9():\n    f9()\n"}
    assert sources(tmp_path, "quais testes cobrem f0()?", far).notes == ("nenhum teste do escopo chama diretamente: f0",)
    wide = {"a.py": "def base():\n    return 0\n" + "".join(f"\n\ndef c{n}():\n    return base()\n" for n in range(40)),
            "test_a.py": "from a import c0, c39\n\n\ndef test_c():\n    c0()\n    c39()\n"}
    (tmp_path / "w").mkdir()
    assert "test_a.py:5 (c0)" in sources(tmp_path / "w", "quais testes cobrem base()?", wide).notes[-1]


def test_a_file_with_a_possible_secret_gives_no_line_on_the_way(tmp_path):
    files = {**SHOP, "tests/test_loja.py": "from src.loja import vender\nTOKEN = 'ghp_" + "a1B2" * 9 + "'\n\n\ndef test_vender():\n    vender([1])\n"}
    found = sources(tmp_path, "quais testes cobrem fechar()?", files)
    assert "ghp_" not in found.text and "tests/test_loja.py" not in found.paths


def test_a_short_budget_drops_parts_of_the_way(tmp_path):
    fixture_repository(tmp_path / "repo", SHOP, "Cobertura")
    sizes = []
    for budget in range(4_000, 900, -50):
        try:
            _, _, prompt, _ = Conversation()._prepare("quais testes cobrem taxa()?", ChatSettings(budget=budget),
                                                      GitScope(tmp_path / "repo", ".", tmp_path / "profile"))
        except ValueError:
            break
        assert prompt.size() <= budget and prompt.sources.notes[0].endswith("chama diretamente: taxa")
        sizes.append(len(prompt.sources.paths))
    assert sizes[0] == 4 and sizes == sorted(sizes, reverse=True) and sizes[-1] < 4
