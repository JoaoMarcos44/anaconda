"""`qual é a porta padrão?` gets the line that gives the value, in whatever way the language writes it."""
import time

import pytest

from anaconda_harness import snapshot, value_lines
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.name_definitions import readable
from anaconda_harness.source_offer import about_the_code

FILLER = "\n".join(f"def tentativa_de_rede_{n}(retry, timeout, porta):\n    return retry + timeout + porta + {n}\n" for n in range(120))
FILES = {
    "src/rede.py": FILLER, "src/rede2.py": FILLER.replace("rede", "conexao"), "src/rede3.py": FILLER.replace("rede", "servidor"),
    "src/limites.py": "import os\n\n# Quantas vezes a rede tenta de novo.\nMAX_RETRIES = 3\nCONNECT_TIMEOUT_SECONDS = 2.5\nMAX_FILE_BYTES = 48 * 1024\nPORTA = int(os.getenv(\"PORTA\", \"8000\"))\nDEBUG = False\n",
    "lib/config.rb": "module Loja\n  DEFAULTS = {\n    \"host\"  => \"127.0.0.1\",\n    \"markdown\" => \"kramdown\",\n  }\nend\n",
    "server/fila.go": "package fila\n\nconst (\n\tdefaultQueueSize = 512 // mensagens\n)\n", "core/corpo.rs": "/// The largest request body.\npub const DEFAULT_BODY_LIMIT: usize = 2_097_152;\n",
    "core/Pool.kt": "class ConnectionPool(\n    maxIdleConnections: Int = 5,\n)\n", "include/bits.h": "#define LRU_BITS 24\n", "web/app.ts": "export const pageSize: number = 25;\nconst port = process.env.PORT || 3000;\n",
    "Retry/RetryConstants.cs": "internal static class RetryConstants\n{\n    public static readonly TimeSpan DefaultDelay = TimeSpan.FromSeconds(2);\n}\n", "tests/test_x.py": "MAX_RETRIES = 99\n",
    "src/chave.py": "MAX_TOKENS_DA_CHAVE = 7\napi_key = 'sk-ant-api03-" + "abcdefghijklmnopqrstuvwxyz0123456789ABCD" + "'\n",
}


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("valores")
    fixture_repository(root / "repo", FILES, "Valores")
    return GitScope(root / "repo", ".", root / "p")


def sources(project, question):
    return Conversation()._prepare(question, ChatSettings(), project)[2].sources


@pytest.mark.parametrize("question, line", [
    ("quantas vezes a rede tenta de novo no máximo?", "MAX_RETRIES = 3"), ("qual é o número máximo de tentativas?", "MAX_RETRIES = 3"), ("what is the maximum number of retries?", "MAX_RETRIES = 3"),
    ("qual é o timeout da conexão?", "CONNECT_TIMEOUT_SECONDS = 2.5"), ("how long is the connect timeout?", "CONNECT_TIMEOUT_SECONDS = 2.5"), ("o que acontece se o arquivo passar de 48 KB?", "MAX_FILE_BYTES = 48 * 1024"),
    ("qual é o tamanho máximo do arquivo?", "MAX_FILE_BYTES = 48 * 1024"), ("qual é o host padrão?", '"host"  => "127.0.0.1"'), ("qual markdown é o padrão?", '"markdown" => "kramdown"'), ("qual é o tamanho padrão da fila?", "defaultQueueSize = 512"),
    ("qual é o limite do corpo da requisição?", "DEFAULT_BODY_LIMIT: usize = 2_097_152"), ("quantas conexões ociosas o pool mantém?", "maxIdleConnections: Int = 5"), ("quantos bits o lru usa?", "#define LRU_BITS 24"),
    ("qual é o tamanho da página?", "pageSize: number = 25"), ("qual é a porta padrão da web?", "process.env.PORT || 3000"), ("qual é o delay padrão do retry?", "DefaultDelay = TimeSpan.FromSeconds(2)"),
])
def test_the_line_with_the_value_goes(project, question, line):
    found = sources(project, question)
    assert line in found.text and found.size_bytes <= 32_000 and any(note.startswith("linhas que dão um valor: ") for note in found.notes)
    assert about_the_code(project, question)


def test_the_comment_and_the_header_go_with_the_value(project):
    assert "# Quantas vezes a rede tenta de novo." in sources(project, "qual é o número máximo de tentativas?").text
    assert "DEFAULTS = {" in sources(project, "qual é o host padrão?").text


def test_the_code_comes_before_the_tests(project):
    index = snapshot.inventory(project.location, ".")
    found = value_lines.find(index, readable(index), "qual é o número máximo de tentativas?")
    assert found[0].path == "src/limites.py" and found[0].lines == (3, 4) and found[0].whole


@pytest.mark.parametrize("question", ["como a rede tenta de novo?", "o que faz tentativa_de_rede_1()?", "quem chama total?", "onde a senha é validada?", "qual é a diferença entre a e b?", "qual a versão do projeto?", "", "x" * 400 + " qual é o limite?"])
def test_other_questions_do_not_ask_for_a_value(question):
    assert value_lines.asked(question) is None


@pytest.mark.parametrize("question", ["qual é a altura máxima do everest?", "quantos planetas existem?", "qual é o prazo do imposto de renda?", "qual é o limite de velocidade na rodovia?", "quantos bytes tem um kilobyte?"])
def test_a_general_question_does_not_offer_the_code(project, question):
    assert not about_the_code(project, question)


def test_a_file_with_a_possible_secret_stays_out(project):
    found = sources(project, "qual é o máximo de tokens da chave?")
    assert "sk-ant" not in found.text and "MAX_TOKENS_DA_CHAVE = 7" not in found.text
    assert any("possível segredo: src/chave.py" in note for note in found.notes)


def test_long_lines_are_quick():
    pattern = value_lines._VALUE
    for line in (b"a " * 200, b"\"" * 400, b"a, " * 130, b"x" * 400, b"# define " * 44, b"const a: " * 44, b"ENV " * 100 + b"=", b"a = " * 100, b"::" * 200):
        start = time.perf_counter()
        for _ in range(200):
            pattern.match(line)
        assert time.perf_counter() - start < 1.0, line[:20]
