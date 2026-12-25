"""A file that does not fit the budget sends its outline and the functions that do fit."""
import pytest

from anaconda_harness import file_overview, snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


def _python(functions, length=12):
    head = '"""Módulo grande.\n\nTexto longo da documentação.\n"""\nimport os\nfrom decimal import Decimal\n\n# comentário solto\nLIMITE = 40\n'
    body = "".join(f"\n\ndef etapa_{n}(valor):\n    \"\"\"Etapa {n}.\"\"\"\n" + "".join(f"    valor += {n * 100 + i}\n" for i in range(length))
                   + "    return valor\n" for n in range(functions))
    special = "\n\nclass Caixa:\n    \"\"\"Guarda o dinheiro.\"\"\"\n    moeda = 'BRL'\n\n    def estornar(self, pedido):\n        saldo = self.saldo\n        return saldo - pedido\n"
    return head + body + special


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    root = tmp_path_factory.mktemp("visao")
    files = {
        "loja/medio.py": _python(60), "loja/grande.py": _python(120), "loja/enorme.py": _python(260), "pequeno.py": "def oi():\n    return 1\n",
        "web/api.ts": "import { x } from './x'\n" + "".join(f"\nexport function rota{n}(a: number) {{\n" + "  a += 1\n" * 14 + "  return a\n}\n" for n in range(180)),
        "Conta.java": "class Conta {\n" + "".join(f"  int passo{n}(int v) {{\n" + "    v += 1;\n" * 12 + "    return v;\n  }\n" for n in range(220)) + "}\n",
        "dados.sql": "".join(f"INSERT INTO precos VALUES ({n}, 'produto numero {n} com nome comprido');\n" for n in range(700)),
    }
    assert 15_000 < len(files["loja/medio.py"]) < 28_000 < 32_000 < len(files["loja/grande.py"]) < snapshot.MAX_FILE_BYTES < len(files["loja/enorme.py"])
    fixture_repository(root / "repo", files, "Arquivos grandes")
    return root


def _sources(root, question, scope=".", **settings):
    _, _, prompt, size = Conversation()._prepare(question, ChatSettings(**settings), GitScope(root / "repo", scope, root / "p"))
    assert size == len(prompt.text.encode("utf-8")) <= ChatSettings(**settings).budget
    return prompt.sources


@pytest.mark.parametrize("path", ["loja/grande.py", "loja/enorme.py", "web/api.ts", "Conta.java", "dados.sql"])
@pytest.mark.parametrize("cited", [True, False])
def test_large_file_is_explained_by_its_outline(shop, path, cited):
    sources = _sources(shop, f"Explique {path}") if cited else _sources(shop, "Explique este arquivo", path)
    assert sources.paths == (path,) and sources.size_bytes > 20_000
    assert len(sources.notes) == 1 and sources.notes[0].startswith("arquivo maior que o orçamento") and sources.notes[0] in sources.text


def test_every_signature_goes_and_the_short_functions_go_whole(shop):
    sources = _sources(shop, "Explique loja/grande.py")
    assert all(f"def etapa_{n}(valor):" in sources.text and f"Etapa {n}." in sources.text for n in range(120))
    assert "import os" in sources.text and "LIMITE = 40" in sources.text and "class Caixa:" in sources.text and "moeda = 'BRL'" in sources.text
    assert "return saldo - pedido" in sources.text  # the shortest one
    assert "Texto longo" not in sources.text and "comentário solto" not in sources.text


def test_functions_about_the_question_go_first(shop):
    text = _sources(shop, "Em loja/enorme.py, como a etapa_259 calcula o valor?").text
    assert "valor += 25911" in text
    text = _sources(shop, "Explique o estorno de loja/enorme.py").text
    assert "return saldo - pedido" in text


def test_file_chosen_as_scope_uses_the_budget_of_a_target(shop):
    sources = _sources(shop, "Explique este arquivo", "loja/medio.py")
    assert sources.notes == () and dict(sources.lines_by_path) == {"loja/medio.py": None}


def test_code_outside_functions_fills_the_budget_and_is_counted(tmp_path):
    source = "import os\n\n\ndef inicio():\n    return 1\n\n\n" + "".join(f"PRECO_{n} = {n} * 3 + os.cpu_count()\n" for n in range(1_200))
    fixture_repository(tmp_path / "repo", {"tabela.py": source}, "Tabela longa")
    sources = _sources(tmp_path, "Explique tabela.py")
    note, = sources.notes
    sent, total = (int(part) for part in note.partition(", ")[2].partition(" linhas")[0].split(" de "))
    assert total == 1_203 and 600 < sent < total and sources.size_bytes > 25_000


@pytest.mark.parametrize("path", ["app/[id]/page.tsx", "src/(grupo)/page.tsx", "libs/@equipe/ui/index.ts", "src/$lib/a.ts"])
def test_paths_of_web_projects_need_no_quotes(tmp_path, path):
    files = {name: f"export const nome = '{name}'\n" for name in ("app/[id]/page.tsx", "src/(grupo)/page.tsx", "libs/@equipe/ui/index.ts",
                                                                "src/$lib/a.ts", "page.tsx", "ui/index.ts")}
    fixture_repository(tmp_path / "repo", files, "Caminhos")
    for question in (f"Explique {path}", f"Explique `{path}`", f"O que há em {path}?", f"Veja ({path})."):
        assert _sources(tmp_path, question).paths == (path,)
    assert _sources(tmp_path, f"Compare {path} com ui/index.ts").paths == tuple(sorted((path, "ui/index.ts")))


def test_file_named_like_a_credential_says_why_it_stays_out(tmp_path):
    fixture_repository(tmp_path / "repo", {"src/token.py": "def ler():\n    return 1\n", "src/a.py": "x = 1\n"}, "Nome de credencial")
    for question, scope in (("Explique src/token.py", "."), ("Explique este arquivo", "src/token.py")):
        with pytest.raises(ValueError, match="nome de credencial"):
            _sources(tmp_path, question, scope)


def test_two_large_files_share_the_budget(shop):
    for first, second in (("loja/grande.py", "web/api.ts"), ("loja/enorme.py", "loja/grande.py")):
        sources = _sources(shop, f"Compare {first} com {second}")
        assert set(sources.paths) == {first, second} and len(sources.notes) == 1 and first in sources.notes[0] and second in sources.notes[0]


def test_scope_with_only_large_files_is_not_refused(shop):
    sources = _sources(shop, "Explique esta pasta", "web")
    assert sources.paths == ("web/api.ts",) and sources.notes


def test_smaller_budget_sends_part_of_the_same_lines(shop):
    wide = dict(_sources(shop, "Explique loja/grande.py").lines_by_path)["loja/grande.py"]
    narrow = dict(_sources(shop, "Explique loja/grande.py", budget=16_000).lines_by_path)["loja/grande.py"]
    assert set(narrow) < set(wide)
    context = _sources(shop, "Explique loja/grande.py")
    smaller = context.fit_factory(12_000)
    assert smaller.size_bytes <= 12_000 and set(dict(smaller.lines_by_path)["loja/grande.py"]) <= set(wide)


def test_tiny_budget_keeps_the_refusal(shop):
    with pytest.raises(ValueError, match="orçamento"):
        _sources(shop, "Explique loja/grande.py", budget=5_000)


def test_file_with_a_secret_has_no_outline(tmp_path):
    key = "sk-ant-api03-" + "Zx9Kq2Lm" * 6
    for size in (120, 260):
        root = tmp_path / str(size)
        root.mkdir()
        fixture_repository(root / "repo", {"grande.py": _python(size) + f"\n\nCHAVE = '{key}'\n"}, "Segredo")
        for question, scope in (("Explique grande.py", "."), ("Explique este arquivo", "grande.py"), ("Explique o projeto", ".")):
            with pytest.raises(ValueError, match="verificação de privacidade") as error:
                _sources(root, question, scope)
            assert key not in str(error.value)


def test_beyond_the_excerpt_limit_the_size_is_reported(tmp_path):
    fixture_repository(tmp_path / "repo", {"imenso.py": _python(1_400)}, "Imenso")
    for question, scope in (("Explique imenso.py", "."), ("Explique este arquivo", "imenso.py")):
        with pytest.raises(ValueError, match="limite de 48 KiB"):
            _sources(tmp_path, question, scope)


def test_outline_of_broken_and_odd_files():
    class Revision:
        root = None

    for source in ("def quebrado(:\n" * 2_000, "x = [\n" * 5_000, '"""' + "a\n" * 9_000, "\n" * 40_000 + "x = 1\n", "a" * 40_000 + "\n"):
        context = file_overview.select(Revision, {"a.py": source}, 20_000, "Explique")
        assert context is None or context.size_bytes <= 20_000
