"""A literal file excluded by the byte limit cannot turn into a different file's evidence."""
import json

import pytest

from anaconda_harness import cli, snapshot, terminal
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.reader import MAX_READ_BYTES


def _sized(source, size):
    return source + "#" + "x" * (size - len(source.encode("utf-8")) - 2) + "\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    def no_submission(*args, **kwargs):
        pytest.fail("The selected file cannot be submitted")

    monkeypatch.setattr(Prompt, "submit", no_submission)
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/loja.py": _sized("def total(): return 1\n", snapshot.MAX_EXACT_PYTHON_BYTES + 1),
        "src/pequeno/loja.py": "def total(): return 99\n",
        "src/medio.py": _sized("def total(): return 2\n", snapshot.MAX_FILE_BYTES + 1),
        "src/Produto.java": _sized("class Produto { int total() {return 3;} }\n", snapshot.MAX_EXACT_JAVA_BYTES + 1),
        "src/dados.json": '{"rotulo":"' + "ç" * snapshot.MAX_FILE_BYTES + '"}\n',
        "fora.py": _sized("def fora(): return 5\n", snapshot.MAX_FILE_BYTES + 1),
        "src/.oculto.py": _sized("def oculto(): return 9\n", snapshot.MAX_FILE_BYTES + 1),
    }, "Limites de captura")
    return repo, tmp_path / "profile"


@pytest.mark.parametrize("scope, question, limit", [
    ("src", "Explique ausente() em src/loja.py", 48),
    ("src/loja.py", "Explique ausente()", 64),
    ("src/Produto.java", "Explique total() em src/Produto.java", 48),
    ("src/Produto.java", "Explique o método `Produto.total` em src/Produto.java", 96),
    ("src", "Veja src/dados.json", 48),
    ("src", "Compare src/dados.json com src/pequeno/loja.py", 48),
])
def test_size_exclusion_never_selects_an_unrelated_smaller_file(project, scope, question, limit):
    repo, profile = project
    chat = Conversation()
    source = GitScope(repo, scope, profile)
    settings = ChatSettings(budget=300_000)
    with pytest.raises(ValueError, match=f"limite de {limit} KiB"):
        chat.preview(question, settings, source)
    with pytest.raises(ValueError, match=f"limite de {limit} KiB"):
        chat.ask(question, settings, source, confirm=lambda _: pytest.fail("unexpected confirmation"))
    assert not chat.history and not chat.approved and not profile.exists()


@pytest.mark.parametrize("scope, question", [
    ("src", "Explique total() em loja.py"),
    ("src", "Explique total() em src/loja.py"),
    ("src", "Veja src/loja.py:1"),
    ("src", 'File "/build/src/loja.py", line 1, in total'),
    ("src/loja.py", "Explique total()"),
    ("src/loja.py", "Explique `total`"),
    ("src/loja.py", "Explique total() em src/loja.py"),
])
def test_function_of_an_oversized_file_goes_alone(project, scope, question):
    """The file stays above the capture limit. Only the lines of the named function can leave it."""
    repo, profile = project
    preview = Conversation().preview(question, ChatSettings(budget=300_000), GitScope(repo, scope, profile))
    assert preview.lines_by_path == (("src/loja.py", (1,)),) and preview.source_bytes < 500


@pytest.mark.parametrize("scope, question, path", [
    ("src", "Explique loja.py", "src/loja.py"),
    ("src/loja.py", "Explique src/loja.py", "src/loja.py"), ("src/loja.py", "Explique este arquivo", "src/loja.py"),
    ("src/medio.py", "Explique src/medio.py", "src/medio.py"),
])
def test_oversized_file_is_explained_by_its_own_outline(project, scope, question, path):
    repo, profile = project
    preview = Conversation().preview(question, ChatSettings(budget=300_000), GitScope(repo, scope, profile))
    assert preview.lines_by_path == ((path, (1,)),) and preview.source_bytes < 500


def test_a_cited_line_of_an_oversized_file_goes_with_the_ones_around_it(project):
    repo, profile = project
    preview = Conversation().preview("Veja src/loja.py:2", ChatSettings(budget=300_000), GitScope(repo, "src", profile))
    assert preview.lines_by_path == (("src/loja.py", (1, 2)),) and preview.notes == ("linhas citadas na pergunta: src/loja.py:2",)
    small = Conversation().preview("Veja src/loja.py:2", ChatSettings(), GitScope(repo, "src", profile))  # the line alone is above the budget
    assert small.lines_by_path == (("src/loja.py", (1,)),) and small.source_bytes < 500


@pytest.mark.parametrize("question, message", [("Veja fora.py", "fora.py fica fora do escopo atual, src"), ("Veja src/.oculto.py", "ausente ou ambíguo"), ("Veja nao_existe.py", "ausente ou ambíguo")])
def test_size_message_requires_the_requested_eligible_path(project, question, message):
    repo, profile = project
    with pytest.raises(ValueError, match=message) as error:
        Conversation().preview(question, ChatSettings(), GitScope(repo, "src", profile))
    assert "KiB" not in str(error.value)


def test_narrowing_to_a_named_function_preserves_the_allowed_margin(project):
    repo, profile = project
    preview = Conversation().preview("Veja total() em src/medio.py", ChatSettings(),
                                     GitScope(repo, "src/medio.py", profile))
    assert preview.lines_by_path == (("src/medio.py", (1,)),)
    selected = Conversation().preview("Veja src/pequeno/loja.py", ChatSettings(), GitScope(repo, "src", profile))
    assert tuple(dict(selected.lines_by_path)) == ("src/pequeno/loja.py",)


def test_reader_keeps_generic_exception_and_reports_bound_to_operator(project, capsys):
    repo, profile = project
    session = terminal.Session(repo=repo, data_dir=profile)
    session.execute("/ler src/loja.py")
    assert "def total(): return 1" in capsys.readouterr().out
    fixture_repository(profile.parent / "enorme", {"src/loja.py": _sized("def total(): return 1\n", MAX_READ_BYTES + 1)}, "Enorme")
    repo = profile.parent / "enorme"
    session = terminal.Session(repo=repo, data_dir=profile)
    with pytest.raises(ValueError) as error:
        session.execute("/ler src/loja.py")
    assert str(error.value) == "Arquivo indisponível no escopo permitido."
    assert "1024 KiB" in terminal._error_blocks(error.value)[0].text
    assert cli.main(["ler", "src/loja.py", "--repo", str(repo), "--ledger-dir", str(profile)]) == 1
    out, err = capsys.readouterr()
    assert not out and "1024 KiB" in err and "src/loja.py" not in err


def test_index_keeps_names_of_omitted_files_out_of_the_public_report(project, capsys):
    repo, profile = project
    assert cli.main(["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile),
                     "--authorized", "--index"]) == 0
    text = capsys.readouterr().out
    report = json.loads(text)
    assert "src/loja.py" not in text and "src/medio.py" not in text and "src/.oculto.py" not in text
    assert report["skipped"]["file_size"] == 3
    policy = ScopePolicy(("src/pequeno",), (), False)
    index = snapshot.inventory(repo, "src", permits=policy.includes)
    assert not index.skipped.get("file_size") and not index.size_limits


def test_oversized_names_take_part_in_ambiguity_without_entering_capture(project):
    repo, profile = project
    index = snapshot.inventory(repo, ".")
    assert "src/loja.py" in index.resolution_paths and "src/loja.py" not in index.entries
    assert "src/.oculto.py" not in index.resolution_paths and "src/dados.json" not in index.resolution_paths
    with pytest.raises(ValueError, match="unknown inventory path"):
        snapshot.read_inventory(index, ["src/loja.py"])
    with pytest.raises(ValueError, match="Mais de um arquivo tem o nome loja.py: src/loja.py, src/pequeno/loja.py"):
        Conversation().preview("Confira loja.py", ChatSettings(), GitScope(repo, ".", profile))
