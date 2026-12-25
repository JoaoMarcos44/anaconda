"""Questions in plain words send the functions of the files they are about."""
import time

import pytest

from anaconda_harness import word_context, word_ranking
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

FILLER = "".join(f"\n\ndef passo_{n}(itens):\n" + f"    itens.append({n})\n" * 12 + "    return itens\n" for n in range(60))


def project():
    return {"loja/expire.py": "import time\n\nLIMIT = 90\n\n\ndef expire_key(db, key):\n    \"\"\"Drop the key.\"\"\"\n    del db[key]\n" + FILLER,
            "loja/auth.py": "class Login:\n    def check_password(self, password):\n        return password == self.password\n" + FILLER.replace("\n", "\n    ").rstrip(" "),
            "tests/test_expire.py": "def test_expire():\n    assert expire_key({}, 'expired key')\n" * 9, "web/keys.css": ".key { color: red }\n" * 40,
            **{f"loja/m{n}.py": f"def outra_{n}():\n    return {n}\n" * 90 for n in range(40)}}


def asked(tmp_path, *questions, files=None, budget=32_000):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files or project(), "Projeto")
    talk, source = Conversation(), GitScope(tmp_path / "repo", ".", tmp_path / "p")
    for question in questions:
        prompt = talk._prepare(question, ChatSettings(budget=budget), source)[2]
        talk.approved = True
        talk.history.append((question, "ok"))
    return prompt.sources


def lines(found, path):
    return dict(found.lines_by_path)[path]


@pytest.mark.parametrize("question", ["como as chaves expiram?", "how are expired keys removed?", "¿cómo expiran las claves?", "when does a key expire?"])
def test_the_function_that_answers_goes_from_a_file_larger_than_the_budget(tmp_path, question):
    found = asked(tmp_path, question)
    assert found.paths[0] == "loja/expire.py" and set(range(6, 9)) <= set(lines(found, "loja/expire.py")) and "del db[key]" in found.text
    assert found.size_bytes <= 16_000 and found.notes[0].startswith("só uma parte das linhas destes arquivos: loja/expire.py (")


def test_a_portuguese_question_finds_the_english_name(tmp_path):
    found = asked(tmp_path, "onde a senha é validada?")
    assert found.paths[0] == "loja/auth.py" and "def check_password" in found.text


def test_a_question_about_tests_reads_them(tmp_path):
    assert asked(tmp_path, "o que os testes de expiração conferem?").paths[0] == "tests/test_expire.py"



def test_a_follow_up_with_another_subject_changes_the_sources(tmp_path):
    first, second = "como as chaves expiram?", "onde a senha é validada?"
    assert asked(tmp_path, first, second).paths[0] == "loja/auth.py"
    for question in ("e se a senha for vazia?", "isso é seguro?", "quais os casos de borda?", "como a chave é apagada?", "onde o zebralino fica?", "explique melhor", "por que isso usa password?"):
        assert asked(tmp_path, first, question).paths[0] == "loja/expire.py", question
    # A function that the question names stays the subject.
    for named in ("explique `expire_key`", "o que faz expire_key()?"):
        assert asked(tmp_path, named, second).paths == ("loja/expire.py",)


def test_a_subject_after_a_question_about_the_project_finds_its_files(tmp_path):
    general = "o que este projeto faz?"
    overview = asked(tmp_path, general)
    assert asked(tmp_path, general, "explique como as chaves expiram").paths[0] == "loja/expire.py"
    for question in ("e como ele funciona?", "explique melhor", "como o zebralino funciona?"):
        assert asked(tmp_path, general, question).text == overview.text, question


@pytest.mark.parametrize("budget", [3_000, 5_000, 9_000, 20_000, 64_000])
def test_the_budget_holds(tmp_path, budget):
    found = asked(tmp_path, "como as chaves expiram?", budget=budget)
    assert found.size_bytes <= budget and (found.paths[0] == "loja/expire.py" or budget < 5_000)


def test_a_long_function_shows_the_lines_near_the_words(tmp_path):
    body = "".join(f"    passo({n})\n" for n in range(900))
    files = project() | {"loja/expire.py": f"def ciclo(db):\n{body}    db.expire(key)\n{body}    return db\n"}
    found = asked(tmp_path, "como as chaves expiram?", files=files)
    assert {1, 902} <= set(lines(found, "loja/expire.py")) and len(lines(found, "loja/expire.py")) < 100


def test_each_subject_of_a_question_gets_a_file(tmp_path):
    files = project() | {f"loja/k{n}.py": "def key_expire():\n    return 'expire key'\n" * 40 for n in range(9)} | {"loja/a_zelda.py": "def zelda():\n    return 1\n"}
    assert "loja/a_zelda.py" in asked(tmp_path, "como as chaves expiram e a zelda calcula?", files=files).paths


def test_a_file_with_a_secret_stays_out_and_is_named(tmp_path):
    secret = 'k = "ghp_' + "a1B2" * 9 + '"\n'
    files = project()
    files["loja/expire.py"] = secret + files["loja/expire.py"]
    found = asked(tmp_path, "como as chaves expiram?", files=files)
    assert "loja/expire.py" not in found.paths and "ghp_" not in found.text and "por possível segredo: loja/expire.py" in found.text


@pytest.mark.parametrize("question, root, names", [
    ("how are expired files cached?", "expir", {"expir"}), ("how is the theme chosen?", "them+", {"them+"}), ("como a senha é lida?", "senh+", {"password", "senh+"}),
    ("how is a table built?", "built", {"build"}), ("como corrigir a cor?", "cor", {"color"}), ("how does the event loop work?", "loop", {"loop"}),
    ("where is the database opened?", "databas+", {"db", "database"}), ("como o parâmetro é extraído?", "extra", {"extract"}),
])
def test_the_beginnings_that_a_word_looks_for(question, root, names):
    found = next((value for key, value in word_ranking.groups(question).items() if key.startswith(root)), ())
    assert names <= set(found), word_ranking.groups(question)


@pytest.mark.parametrize("question", ["", "?", "o que é isso?", "explique", "é ã ç", "bug", "a b c", "1234", "corrija"])
def test_questions_with_nothing_to_look_for(question):
    assert not word_ranking.Matcher(question)


def test_a_word_counts_where_a_part_of_a_name_begins():
    matcher = word_ranking.Matcher("which port does it open?")
    assert matcher.count(b"port portNumber serverPort SERVER_PORT my_port") == {"port": 5}
    assert not matcher.count(b"support import report IMPORTANT")
    assert not word_ranking.Matcher("how is the theme drawn?").count(b"use them") and word_ranking.Matcher("the theme").count(b"Themes theme_x")


@pytest.mark.parametrize("piece", ["chave ", "senha senha ", "a", "é", "ação ", "_", "Aa", "coes"])
def test_long_questions_are_read_fast(piece):
    started = time.monotonic()
    question = piece * (32_000 // len(piece))
    word_ranking.groups(question)
    word_context.changes_subject("como " + question, "como o cache funciona?", "(trechos sobre a pergunta)" + question)
    assert time.monotonic() - started < 3


def test_a_change_request_reads_the_files_it_is_about(tmp_path):
    from anaconda_harness import scope_lookup, snapshot
    fixture_repository(tmp_path / "repo", project(), "Projeto")
    index = snapshot.inventory(tmp_path / "repo", ".")
    order = [path for path, _ in word_ranking.ranked(index, index.entries, "melhore a validação da senha").files]
    assert order[0] == "loja/auth.py" and scope_lookup.exceeds_capture(index, list(index.entries))


@pytest.mark.parametrize("question", ["how does KeyExpiry drop a key?", "como o `KeyExpiry` remove a chave?", "how does EXPIRY of keys work?"])
def test_a_name_without_a_definition_is_a_word_like_the_others(tmp_path, question):
    files = project()
    files["loja/expire.py"] = files["loja/expire.py"].replace('"""Drop the key."""', '"""Drop the key. See KeyExpiry and EXPIRY."""')
    found = asked(tmp_path, question, files=files)
    assert found.paths[0] == "loja/expire.py" and "del db[key]" in found.text and not any("não encontrado" in note for note in found.notes)


def test_an_absent_name_is_told_with_the_files_of_the_other_words(tmp_path):
    found = asked(tmp_path, "por que KeyExpiry não remove a chave expirada?")
    assert found.paths[0] == "loja/expire.py" and found.notes[0] == "nome não encontrado nos arquivos do escopo: KeyExpiry"


def test_words_that_nothing_has_show_what_the_project_has(tmp_path):
    found = asked(tmp_path, "como o zebralino funciona?")
    assert found.notes[0] == "nenhuma palavra da pergunta aparece nos arquivos do escopo" and found.notes[1].startswith("pastas do escopo")


def test_a_short_file_goes_whole(tmp_path):
    files = project() | {"loja/auth.py": "A = 1\n# nota\nB = 2\n\n\nclass Login:\n    def check_password(self, password):\n        return password == self.password\n\n    def x(self):\n        return A\n"}
    assert lines(asked(tmp_path, "onde a senha é validada?", files=files), "loja/auth.py") == (1, 3, 6, 7, 8, 10, 11)


def test_an_acronym_is_a_subject_unless_the_code_declares_it(tmp_path):
    files = project() | {"loja/rede.py": "# DNS lookup\ndef resolve(host):\n    return cache.dns(host)\n", "loja/cache.py": "class Cache:\n    def dns(self, host):\n        return host\n" * 1}
    found = asked(tmp_path, "how does DNS resolve a host?", files=files)
    assert {"loja/rede.py", "loja/cache.py"} <= set(found.paths) and "trechos sobre a pergunta" in found.text


@pytest.mark.parametrize("query, names", [("senha", "password"), ("chaves expiram", "key expire"), ("conexão", "connection"), ("total", None), ("session expire", None), ("src/a.py", None),
                                          ("password", None), ("", None), ("cor", "color"), ("corrigir", None), ("usuário total", "user total"), ("busca de usuário", "search user")])
def test_the_names_in_english_of_a_query(query, names):
    assert word_ranking.in_english(query) == names


def test_an_empty_search_offers_the_names_in_english(tmp_path, monkeypatch, capsys):
    from anaconda_harness.terminal import Session
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    fixture_repository(tmp_path / "repo", project(), "Projeto")
    session = Session(repo=tmp_path / "repo", data_dir=tmp_path / "p")
    session.execute("/buscar senha")
    assert "Com os nomes em inglês há 2 resultados: /buscar password" in " ".join(capsys.readouterr().out.split())
    for query in ("password", "zebralino", "defs:senha"):
        session.execute(f"/buscar {query}")
        assert "nomes em inglês" not in capsys.readouterr().out, query


NOISE = "".join(f"\nTYPE passo{n}(int itens) {{\n" + f"    itens = itens + {n};\n" * 12 + "}\n" for n in range(60))


@pytest.mark.parametrize("suffix, comment, head", [
    (".go", "// Quiesce drops every expired key.\n// It is safe to call twice.\n", "func quiesce(int db) {"),
    (".rs", "/// Drops every expired key.\n#[inline]\n", "pub fn quiesce(db: u8) -> u8 {"),
    (".java", "/**\n * Drops every expired key.\n *\n * @param db the store\n */\n@Final\n", "int quiesce(int db) {"),
    (".kt", "/**\n * Drops every expired key.\n */\n", "fun quiesce(db: Int): Int {"),
    (".js", "/* Drops every expired key. */\n", "function quiesce(db) {"),
    (".c", "/* Drops every\n * expired key. */\n", "int quiesce(int db) {"),
    (".php", "/** Drops every expired key. */\n", "function quiesce($db) {"),
])
def test_the_comment_above_a_function_says_what_it_does(tmp_path, suffix, comment, head):
    kinds = {".go": "func", ".rs": "fn", ".kt": "fun", ".js": "function", ".php": "function"}
    noise = NOISE.replace("TYPE", kinds.get(suffix, "int")).replace("int itens", {".rs": "itens: u8", ".kt": "itens: Int", ".js": "itens", ".php": "$itens"}.get(suffix, "int itens"))
    source = ("<?php\n" if suffix == ".php" else "") + noise + "\n" + comment + head + "\n    db = db - 77;\n    return db;\n}\n" + noise.replace("passo", "outro")
    files = {f"z/loja{suffix}": source} | {f"a/m{n}.py": f"def outra_{n}():\n    return {n}\n" * 90 for n in range(40)}
    found = asked(tmp_path, "how are expired keys dropped?", files=files)
    assert found.paths[0] == f"z/loja{suffix}" and "db = db - 77;" in found.text and "expired key" in found.text
    first = source.split("\n").index(head) + 1
    assert set(range(first - comment.count("\n"), first + 3)) <= set(lines(found, f"z/loja{suffix}"))


def test_a_long_comment_goes_from_its_beginning(tmp_path):
    comment = "// Quiesce drops every expired key.\n" + "// more about it\n" * 60
    files = {"z/loja.go": "package a\n" + NOISE.replace("TYPE", "func") + "\n// apart, of another thing\n\n" + comment + "func quiesce(int db) {\n    db = db - 77;\n}\n"}
    found = asked(tmp_path, "how are expired keys dropped?", files=files | {f"a/m{n}.py": f"def outra_{n}():\n    return {n}\n" * 90 for n in range(40)})
    assert "drops every expired key" in found.text and "db = db - 77;" in found.text and found.text.count("more about it") == 14 and "apart, of" not in found.text


@pytest.mark.parametrize("piece", ["// a\n", " * a\n", "#\n", "/*\n"])
def test_a_file_of_comments_is_outlined_fast(piece):
    from anaconda_harness import file_overview
    rows = (piece * (200_000 // len(piece))).split("\n")
    started = time.monotonic()
    assert len(file_overview.comment_above(rows, len(rows))) == len(rows) - 1
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("question, note", [
    ("a interface é zebralina?", "palavras da pergunta que não aparecem nos arquivos do escopo: zebralina"),
    ("quem trata o erro zebralino?", "palavras da pergunta que não aparecem nos arquivos do escopo: zebralino"),
    ("is the class zebraline or quagline?", "palavras da pergunta que não aparecem nos arquivos do escopo: zebraline, quagline"),
    ("como o zebralino funciona?", "nenhuma palavra da pergunta aparece nos arquivos do escopo"),
])
def test_the_note_names_only_the_words_that_were_looked_for(tmp_path, question, note):
    files = project() | {"loja/tela.go": "package loja\n\ntype Tela interface {\n\tMostrar() error\n}\n"}
    assert asked(tmp_path, question, files=files).notes[0] == note
