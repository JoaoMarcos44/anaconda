"""Questions about who imports a file, what it imports and circular imports."""
import pytest

from anaconda_harness import dependency_context, import_links
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy

FILES = {
    "web/loja.ts": 'import { total } from "./total";\nimport type { Pedido } from "./pedido";\nimport React from "react";\nexport const x = total;\n',
    "web/total.ts": 'export function total() {}\n// import "./loja"\n', "web/pedido.ts": 'import { x } from "./loja";\nexport type Pedido = {};\n',
    "web/total.test.ts": 'import { total } from "./total";\n', "web/outro.ts": 'const texto = "total";\nfunction total() {}\n',
    "py/a.py": "from py import (\n    b,\n    c,\n)\n", "py/b.py": "import py.c\n", "py/c.py": "import py.b\n", "py/__init__.py": "",
    "go/go.mod": "module loja.example/api\n", "go/main.go": 'package api\n\nimport "loja.example/api/pedido"\n\nfunc Total() { pedido.Novo() }\n', "go/pedido/p.go": "package pedido\n\nfunc Novo() {}\n",
    "go/uso.go": "package api\n\nvar x = Total\n", "j/Caixa.java": "package j;\nclass Caixa { }\n", "j/Loja.java": "package j;\nclass Loja {\n  Caixa c;\n}\n", "a.sql": "select 1;\n",
}


def asked(tmp_path, *questions, files=None, budget=32_000):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files or FILES, "Projeto")
    talk, source = Conversation(), GitScope(tmp_path / "repo", ".", tmp_path / "p")
    for question in questions:
        prompt = talk._prepare(question, ChatSettings(budget=budget), source)[2]
        talk.approved = True
        talk.history.append((question, "ok"))
    return prompt.sources


@pytest.mark.parametrize("question", ["quem importa web/total.ts?", "quais arquivos dependem de web/total.ts?", "what imports web/total.ts?", "onde web/total.ts é importado?",
                                      "se eu apagar web/total.ts, o que quebra?", "o que depende de `web/total.ts`?", "¿quién importa web/total.ts?", "quem usa o arquivo web/total.ts?"])
def test_who_imports_a_file(tmp_path, question):
    found = asked(tmp_path, question)
    assert found.lines_by_path == (("web/loja.ts", (1,)), ("web/total.test.ts", (1,))), question
    assert found.notes == ("arquivos do escopo que importam ou usam web/total.ts: 2",)


@pytest.mark.parametrize("question", ["o que web/loja.ts importa?", "quais as dependências de web/loja.ts?", "what does web/loja.ts depend on?", "de que web/loja.ts depende?"])
def test_what_a_file_imports(tmp_path, question):
    found = asked(tmp_path, question)
    assert found.lines_by_path == (("web/loja.ts", (1, 2, 3)),)
    assert found.notes == ("arquivos do escopo que web/loja.ts importa ou usa: web/pedido.ts, web/total.ts",)


@pytest.mark.parametrize("question, lines", [
    ("quem importa py/b.py?", {"py/a.py": (2,), "py/c.py": (1,)}), ("quem importa go/pedido/p.go?", {"go/main.go": (3,)}), ("quem importa o pacote pedido?", {"go/main.go": (3,)}),
    ("quem usa o arquivo go/main.go?", {"go/uso.go": (3,)}), ("quem importa j/Caixa.java?", {"j/Loja.java": (3,)}), ("quem importa a classe Caixa?", {"j/Loja.java": (3,)}),
    ("which files import the outro module?", {}),
])
def test_other_languages_and_plain_names(tmp_path, question, lines):
    found = asked(tmp_path, question)
    assert dict(found.lines_by_path) == lines
    assert lines or found.notes == ("nenhum arquivo do escopo importa web/outro.ts",)


def test_circular_imports(tmp_path):
    found = asked(tmp_path, "existe alguma dependência circular?")
    assert dict(found.lines_by_path) == {"py/b.py": (1,), "py/c.py": (1,)}
    assert found.notes == ("ciclos de imports nos 14 arquivos lidos do escopo: 1", "ciclo: py/b.py -> py/c.py -> py/b.py",
                           "ciclos só por causa de imports dentro de funções ou só de tipos: 1")
    assert asked(tmp_path, "web/total.ts tem import circular?").notes[0] == "ciclos de imports que passam por web/total.ts nos 14 arquivos lidos do escopo: nenhum"


@pytest.mark.parametrize("question", ["explique web/total.ts", "por que web/loja.ts importa web/total.ts?", "corrija os imports de web/loja.ts", "quem chama total()?", "como importar um arquivo csv?",
                                      "quem depende de mim?", "o que faz web/loja.ts?", "há um loop infinito em web/loja.ts?", "o que faz dependency_rows() em py/a.py?", "o que faz importar_tudo em py/a.py?", "quem chama import_all() de py/a.py?", "o que faz `importLinks` em web/loja.ts?", "quem chama usage em web/loja.ts?"])
def test_other_questions_keep_their_route(tmp_path, question):
    found = asked(tmp_path, question)
    assert not any("importam ou usam" in note or "importa ou usa" in note or "ciclos" in note for note in found.notes), question


def test_a_follow_up_can_ask_about_the_links(tmp_path):
    assert asked(tmp_path, "explique `total`", "existe dependência circular?").notes[0].startswith("ciclos de imports")
    assert asked(tmp_path, "existe dependência circular?", "quem importa web/total.ts?").paths == ("web/loja.ts", "web/total.test.ts")


def test_links_that_do_not_fit_are_named(tmp_path):
    files = {"base.py": "X = 1\n"} | {f"m{n:03}.py": "import base  # " + "x" * 150 + "\n" for n in range(120)}
    found = asked(tmp_path, "quem importa base.py?", files=files, budget=9_000)
    assert found.size_bytes <= 9_000 and found.notes[0].endswith("base.py: 120") and 0 < len(found.paths) < 120
    assert found.notes[1].startswith("ligações sem a linha nas fontes: m0") and " e mais " in found.notes[1]


def test_a_secret_and_the_policy_keep_the_lines_out(tmp_path):
    secret = 'k = "ghp_' + "a1B2" * 9 + '"\n'
    files = {"base.py": "X = 1\n", "a.py": "import base\n" + secret, "b.py": "import base\n", "fora/c.py": "import base\n"}
    fixture_repository(tmp_path / "repo", files, "Projeto")
    set_policy(tmp_path / "p", tmp_path / "repo", ["."], ["fora"], True)
    found = asked(tmp_path, "quem importa base.py?")
    assert found.paths == ("b.py",) and found.notes[0].endswith(": 2") and found.notes[1].endswith(": 1") and "ghp_" not in found.text and "fora/" not in found.text


@pytest.mark.parametrize("suffix", sorted({".py", *import_links.SUFFIXES}))
def test_every_language_has_evidence(tmp_path, suffix):
    assert dependency_context._references(f"a{suffix}", "import x\n") is not None
    dependency_context._types(f"a{suffix}", "class A {\n")


def test_the_command_shows_both_directions_of_one_file(tmp_path, monkeypatch, capsys):
    from anaconda_harness.terminal import Session
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    fixture_repository(tmp_path / "repo", FILES | {"x/total.ts": ""}, "Projeto")
    session = Session(repo=tmp_path / "repo", data_dir=tmp_path / "p")
    session.execute("/arquitetura web/loja.ts")
    shown = capsys.readouterr().out
    assert "web/pedido.ts:1" in shown and shown.split("Importa ")[1].count("web/") == 2 and "2 arquivos" in shown
    session.execute("/architecture go/pedido")
    assert "go/main.go:3" in capsys.readouterr().out
    for name, message in (("total", "Mais de um arquivo corresponde a total"), ("nada.ts", "Nenhum arquivo de código do escopo corresponde a nada.ts"), ("a.sql", "Nenhum arquivo de código")):
        with pytest.raises(ValueError, match=message):
            session.execute(f"/arquitetura {name}")


def test_the_links_of_a_folder(tmp_path):
    from anaconda_harness.architecture_view import folder_blocks
    from anaconda_harness.project_graph import folder_links
    files = {"loja/__init__.py": "", "loja/base.py": "A = 1\n", "loja/caixa.py": "from loja.base import A\nfrom util.texto import B\n", "util/texto.py": "B = 1\n", "app.py": "from loja.caixa import A\nfrom loja.base import A\n",
             "web/a.ts": "import { b } from './b';\n", "web/b.ts": "export const b = 1;\n", "main.ts": "import { b } from './web/b';\n"}
    fixture_repository(tmp_path / "repo", files, "Projeto")
    links = folder_links(tmp_path / "repo", ".", tmp_path / "p", "loja")
    assert links == {"path": "loja/", "files": 3, "users": {"app.py": 2}, "used": {"util/texto.py": 1}, "inside": {"loja/base.py": 1}, "package": False}
    assert folder_links(tmp_path / "repo", ".", tmp_path / "p", "WEB\\") == {"path": "web/", "files": 2, "users": {"main.ts": 1}, "used": {}, "inside": {"web/b.ts": 1}, "package": False}
    for name in ("loja/base.py", "base", "nada", "", "."):
        assert folder_links(tmp_path / "repo", ".", tmp_path / "p", name) is None
    text = [getattr(block, "text", "") for block in folder_blocks(links)]
    assert text == ["loja/", "Usada por", "app.py  (importa 2 arquivos)", "Usa de fora", "util/texto.py  (importado por 1 arquivo)", "Mais importados dentro dela", "loja/base.py  (importado por 1 arquivo)"]


def test_the_folder_above_is_imported_without_its_name(tmp_path):
    from anaconda_harness.project_graph import module_graph
    files = {"index.js": "module.exports = require('./lib/loja');\n", "lib/loja.js": "exports.total = 1;\n", "lib/web/index.ts": "export const a = 1;\n", "lib/web/telas/b.ts": "// index\n\nimport { a } from '..';\nconst index = a;\n",
             "exemplos/venda/index.js": "// index\nconst fs = require('fs');\nconst loja = require('../../');\nlet index = 0;\n", "test/loja.js": "const loja = require('..');\n", "test/outro.js": "const index = require('./loja');\n"}
    fixture_repository(tmp_path / "repo", files, "Projeto")
    links = dependency_context.both(tmp_path / "repo", ".", tmp_path / "p", "index.js")
    assert links["importers"] == [("exemplos/venda/index.js", [3]), ("test/loja.js", [1])] and links["imports"] == ["lib/loja.js"]
    assert dependency_context.both(tmp_path / "repo", ".", tmp_path / "p", "lib/web/index.ts")["importers"] == [("lib/web/telas/b.ts", [3])]
    edges = module_graph(tmp_path / "repo", ".", tmp_path / "p")["other_languages"]["edges"]
    assert sum(edge["target"] == "index.js" for edge in edges) == 2 and len(edges) == 5


def test_a_name_of_a_file_is_not_of_a_folder_with_other_things(tmp_path, monkeypatch, capsys):
    from anaconda_harness.terminal import Session
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    files = {"app/__init__.py": "from app.auth import entrar\n", "app/auth.py": "def entrar(): pass\n", "app/templates/auth/login.html": "<p>\n", "app/pedidos/__init__.py": "import app.auth\n",
             "web/user.ts": "export const a = 1;\n", "web/user/form.ts": "import { a } from '../user';\n"}
    fixture_repository(tmp_path / "repo", files, "Projeto")
    session = Session(repo=tmp_path / "repo", data_dir=tmp_path / "p")
    for name, title in (("auth", "app/auth.py\n"), ("auth.py", "app/auth.py\n"), ("user", "web/user.ts\n"), ("auth/", "app/templates/auth/ "), ("auth\\", "app/templates/auth/ "),
                        ("templates/auth", "app/templates/auth/ "), ("pedidos", "app/pedidos/ "), ("app", "app/ "), ("web/user", "web/user/ ")):
        session.execute(f"/arquitetura {name}")
        assert title in capsys.readouterr().out, name


@pytest.mark.parametrize("piece", ["a", "aB", "_", "1", "`", "a.", "é", "quem importa "])
def test_a_long_pasted_text_is_read_fast(piece):
    import time
    started = time.monotonic()
    dependency_context.asked("quem importa " + piece * (30_000 // len(piece)) + " web/total.ts?", "web/total.ts")
    assert time.monotonic() - started < 2


def test_a_name_written_as_code_is_not_a_word_of_the_question():
    for question in ("quem importa_tudo web/total.ts?", "quem importaTudo web/total.ts?", "quem `importa` web/total.ts?", "quem importa(1) web/total.ts?"):
        assert dependency_context.asked(question, "web/total.ts") is None, question
    assert dependency_context.asked("quem importa web/total.ts?", "web/total.ts") == ("importers", "web/total.ts")
