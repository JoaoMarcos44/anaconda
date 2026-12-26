"""Files too large to go whole still answer: up to 768 KiB their functions, their values and the review of the project are read here."""
import pytest

from anaconda_harness import project_context, snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

BODY = {"ts": "export function calcula{n}(valor: number): number {{\n  if (valor > {n}) {{\n    return valor * {n};\n  }}\n  return calcula{m}(valor);\n}}\n\n",
        "py": "def calcula{n}(valor):\n    if valor > {n}:\n        return valor * {n}\n    return calcula{m}(valor)\n\n\n",
        "c": "int calcula{n}(int valor) {{\n  if (valor > {n}) {{\n    return valor * {n};\n  }}\n  return calcula{m}(valor);\n}}\n\n"}


def source(kind, size):
    text, parts, total = BODY[kind], [], 0
    while total < size:
        parts.append(text.format(n=len(parts), m=max(0, len(parts) - 1)))
        total += len(parts[-1])
    return "".join(parts)


def sources(tmp_path, question):
    return Conversation()._prepare(question, ChatSettings(), GitScope(tmp_path / "repo", ".", tmp_path / "profile"))[2].sources


@pytest.fixture(params=["ts", "py", "c"])
def project(request, tmp_path):
    kind = request.param
    fixture_repository(tmp_path / "repo", {f"src/tudo.{kind}": source(kind, 400_000), f"src/uso.{kind}": BODY[kind].format(n=99_999, m=700)}, "Um arquivo enorme")
    return kind, tmp_path


def test_a_function_of_a_file_of_400_kb_and_who_calls_it(project):
    kind, tmp_path = project
    context = sources(tmp_path, "o que faz calcula700()?")
    assert context.paths[0] == f"src/tudo.{kind}" and "valor * 700" in context.text and context.size_bytes < 2_000
    context = sources(tmp_path, "quem chama calcula700()?")
    assert {f"src/tudo.{kind}", f"src/uso.{kind}"} <= set(context.paths) and "calcula701" in context.text


def test_the_review_of_a_project_starts_with_its_large_file(project):
    kind, tmp_path = project
    context = sources(tmp_path, "revise o projeto")
    assert context.paths[0] == f"src/tudo.{kind}" and f"src/uso.{kind}" in context.paths and context.size_bytes > 8_000


def test_a_review_with_many_files_names_the_large_ones(tmp_path):
    small = {f"src/m{n}.py": f"def tarefa{n}(valor):\n" + f"    valor += {n}\n" * 150 + "    return valor\n" for n in range(40)}
    fixture_repository(tmp_path / "repo", small | {"src/tudo.py": source("py", 90_000), "tests/test_tudo.py": source("py", 95_000)}, "Muitos arquivos")
    note = next(note for note in sources(tmp_path, "revise o projeto").notes if "arquivos grandes" in note)
    assert note.endswith(": src/tudo.py, tests/test_tudo.py")


def test_a_value_of_a_header_above_the_limit(tmp_path):
    header = "/* Settings */\n#define CONFIG_DEFAULT_HZ 10 /* calls per second */\n" + source("c", snapshot.MAX_EXCERPT_FILE_BYTES + 1)
    fixture_repository(tmp_path / "repo", {"src/server.h": header, **{f"src/m{n}.c": f"int m{n}(void) {{ return {n}; }}\n" for n in range(5)}}, "Um cabeçalho enorme")
    context = sources(tmp_path, "what is the default hz?")
    assert context.paths == ("src/server.h",) and "CONFIG_DEFAULT_HZ 10" in context.text and context.size_bytes < 700


def test_a_project_with_a_large_file_is_not_a_small_one(tmp_path):
    fixture_repository(tmp_path / "repo", {"a.py": source("py", 60_000)}, "Um só")
    index = snapshot.inventory(tmp_path / "repo", ".")
    assert not project_context.small(index, 32_000)
    fixture_repository(tmp_path / "outro", {"a.py": source("py", 6_000)}, "Um só")
    assert project_context.small(snapshot.inventory(tmp_path / "outro", "."), 32_000)


def test_a_file_out_for_a_possible_secret_is_named_once(tmp_path):
    files = {f"m{n}.py": f"def tarefa{n}():\n" + "    trabalhar()\n" * 100 + f"    return {n}\n" for n in range(40)}
    files["limites.py"] = "LIMITE_DE_ITENS = 512\n" + "api_key = '50fe39c839958dfad797000f33e2ec17'\n"
    files["itens.py"] = "def itens(limite):\n    return limite\n"
    fixture_repository(tmp_path / "repo", files, "Segredo")
    text = sources(tmp_path, "qual o limite de itens?").text
    assert text.count("possível segredo: limites.py") == 1 and "512" not in text
