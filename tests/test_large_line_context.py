"""Line references must agree in local Git, the preview and the exact text sent to a simulated client."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import envelope, providers, reader, snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

PATH = "src/ação.py"
SPACED = "src/ação mensal.py"
FIRST = 520
ROWS = [f"# registro {n} {'á' * 44}" for n in range(1, FIRST - 1)]
ROWS += ["# " + "🌍" * 900, "TÍTULO = 'Preço 🌳'", "# revisão\u2028continua", r"# literal \U{41}"]
ROWS += [f"VALOR_{n} = {n}" for n in range(FIRST + 3, FIRST + 160)]
SOURCE = "\r\n".join(ROWS) + "\r\n"


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("large-lines")
    assert len(SOURCE) < snapshot.MAX_FILE_BYTES < len(SOURCE.encode("utf-8"))
    files = {PATH: SOURCE, SPACED: SOURCE, "src/outro.py": SOURCE.replace("VALOR_", "OUTRO_")}
    fixture_repository(root / "repo", files, "Linhas físicas")
    (root / "repo" / PATH).write_text("ALTERAÇÃO_LOCAL = 1\n", encoding="utf-8")
    return GitScope(root / "repo", ".", root / "p")


@pytest.fixture
def client(monkeypatch):
    complete = Mock(return_value=("Resposta sintética.", {}))
    monkeypatch.setattr(providers.codex, "complete", complete)
    return complete


@pytest.mark.parametrize("question,path", [
    ("Explique src/ação.py:530-560", PATH),
    (r"Explain src\ação.py:560-530", PATH),
    ('Explique as linhas 530 a 560 de "src/ação mensal.py"', SPACED),
    (r'Explain "src\ação mensal.py":530-560', SPACED),
    ("Explain lines 530 through 560 of 'src/ação mensal.py'", SPACED),
    ("Explain lines 530 through 560 of `src/ação mensal.py`", SPACED),
])
def test_the_full_range_is_selected_even_above_the_capture_limit(project, question, path):
    preview = Conversation().preview(question, ChatSettings(), project)
    assert preview.lines_by_path == ((path, tuple(range(528, 563))),)
    assert preview.notes == (f"linhas citadas na pergunta: {path}:530-560",)


def test_unicode_neighbors_yield_to_cited_rows_and_wire_matches_local_git(project, client):
    question = f"Explique as linhas {FIRST} a {FIRST + 2} de {PATH}"
    settings = ChatSettings(budget=3_000)
    chat = Conversation()
    page = reader.read_source(project.location, ".", PATH, project.profile, start=FIRST, limit=3)
    preview = chat.preview(question, settings, project)
    assert chat.context is None and client.call_count == 0
    assert page["lines"] == ROWS[FIRST - 1:FIRST + 2]
    assert preview.lines_by_path == ((PATH, (520, 521, 522)),)
    confirm = Mock(return_value=True)
    result = chat.ask(question, settings, project, confirm=confirm)
    confirm.assert_called_once()
    client.assert_called_once()
    wire = client.call_args.args[0]
    assert preview.commit == result["commit"] == page["commit"]
    assert result["answer"] == "Resposta sintética."
    assert preview.prompt_bytes == result["prompt_bytes"] == len(wire.encode("utf-8")) <= settings.budget
    assert preview.lines_by_path == confirm.call_args.args[0].lines_by_path
    assert envelope.blocks(wire, [PATH])[PATH].rows == dict(enumerate(page["lines"], FIRST))
    assert "ALTERAÇÃO_LOCAL" not in wire and "🌍" not in wire
    assert json.loads(wire.split("\n")[-1]) == {"role": "user", "content": question}


def test_a_cited_line_that_does_not_fit_stops_before_confirmation(project, client):
    confirm = Mock(return_value=True)
    with pytest.raises(ValueError, match="orçamento"):
        Conversation().ask(f"Explique a linha 519 de {PATH}", ChatSettings(budget=3_000), project, confirm=confirm)
    confirm.assert_not_called()
    client.assert_not_called()


@pytest.mark.parametrize("path", [PATH, f"`{SPACED}`"])
def test_a_changed_range_end_requires_new_sources_and_confirmation(project, client, path):
    chat, settings, confirm = Conversation(), ChatSettings(), Mock(return_value=True)
    for end in (532, 570):
        question = f"Explain {path}:530-{end}"
        chat.ask(question, settings, project, confirm=confirm)
    assert confirm.call_count == client.call_count == 2
    first, second = [call.args[0] for call in client.call_args_list]
    assert "VALOR_570" not in first and "570|VALOR_570 = 570" in second
    assert "530-532" not in second


def test_tight_budget_keeps_each_requested_file_and_marks_the_first_missing_row(project):
    query = f"Compare {PATH}:530-640 e src/outro.py:540-650"
    preview = Conversation().preview(query, ChatSettings(budget=3_000), project)
    assert preview.prompt_bytes <= 3_000
    assert len(preview.lines_by_path) == 2
    for (path, numbers), start in zip(preview.lines_by_path, (530, 540), strict=True):
        assert numbers == tuple(range(start, numbers[-1] + 1))
        assert f"{path}:{numbers[-1] + 1}" in preview.notes[1]


def test_the_excerpt_limit_is_in_bytes_and_does_not_change_the_local_reader_limit(tmp_path):
    line = "# café 🌳\n"
    size = snapshot.MAX_EXCERPT_FILE_BYTES
    source = line + "#" + " " * (size - 1 - len(line.encode("utf-8")))
    files = {"dentro.py": source, "fora.py": source + " "}
    fixture_repository(tmp_path / "repo", files, "Limite UTF-8")
    scope = GitScope(tmp_path / "repo", ".", tmp_path / "perfil")
    assert 1 in Conversation().preview("Explain dentro.py:1-1", ChatSettings(), scope).lines_by_path[0][1]
    with pytest.raises(ValueError, match="limite"):
        Conversation().preview("Explain fora.py:1-1", ChatSettings(), scope)
    for path in files:
        assert reader.read_source(scope.location, ".", path, scope.profile, limit=1)["lines"] == [line.rstrip()]


def test_privacy_outside_the_window_still_blocks_the_file(tmp_path, client):
    source = SOURCE + "password = 'synthetic-private-value'\n"
    fixture_repository(tmp_path / "repo", {PATH: source}, "Controle de privacidade")
    scope = GitScope(tmp_path / "repo", ".", tmp_path / "perfil")
    assert reader.read_source(scope.location, ".", PATH, scope.profile, start=530, limit=1)["withheld"]
    with pytest.raises(ValueError, match="privacidade"):
        Conversation().ask(f"Explain {PATH}:530-560", ChatSettings(), scope, confirm=lambda _: True)
    client.assert_not_called()


def test_range_cap_reports_the_first_omitted_physical_line(project):
    preview = Conversation().preview(f"Explain {PATH}:1-510", ChatSettings(budget=100_000), project)
    rows = preview.lines_by_path[0][1]
    assert rows == tuple(range(1, 401))
    assert preview.notes[0].endswith(":1-510")
    assert preview.notes[1].endswith(":401")


@pytest.mark.parametrize("question", ["Explique a linha 0 de src/ação.py", "Explain src/ação.py:10-0"])
def test_zero_is_not_a_physical_line(project, client, question):
    with pytest.raises(ValueError, match="linha inválida"):
        Conversation().ask(question, ChatSettings(), project, confirm=lambda _: True)
    client.assert_not_called()


def test_switching_from_an_approved_range_to_the_whole_file_rebinds(project, client):
    chat, settings, confirm = Conversation(), ChatSettings(), Mock(return_value=True)
    chat.ask(f"Explain `{SPACED}`:530-540", settings, project, confirm=confirm)
    chat.ask("E depois?", settings, project, confirm=confirm)
    chat.ask(f"Explain `{SPACED}`", settings, project, confirm=confirm)
    assert client.call_count == 3 and confirm.call_count == 2
    assert "VALOR_650" in client.call_args.args[0]


@pytest.mark.parametrize("question", ["Explain src/total.py:2300-2304", 'Explique a linha 2300 de "src/valor total.py"'])
def test_line_in_a_function_larger_than_the_budget_still_has_a_window(tmp_path, question):
    body = "def calcular(valor):\n" + "".join(f"    valor += {n}  # ação\n" for n in range(2600)) + "    return valor\n"
    files = {"src/total.py": body, "src/valor total.py": body}
    fixture_repository(tmp_path / "repo", files, "Funções extensas")
    scope = GitScope(tmp_path / "repo", ".", tmp_path / "perfil")
    preview = Conversation().preview(question, ChatSettings(budget=3_000), scope)
    path, numbers = preview.lines_by_path[0]
    assert path in question and {1, 2300, 2301, 2302, 2303, 2304} <= set(numbers)
    assert preview.prompt_bytes <= 3_000


def test_the_exact_utf8_budget_includes_the_envelope_and_escaped_question(project, client):
    question = 'Explain line 520 of "src/ação mensal.py" 🌳'
    baseline = Conversation().preview(question, ChatSettings(budget=3_000), project)
    assert baseline.lines_by_path == ((SPACED, (520,)),)
    budget = baseline.prompt_bytes
    result = Conversation().ask(question, ChatSettings(budget=budget), project, confirm=lambda _: True)
    assert result["prompt_bytes"] == budget == len(client.call_args.args[0].encode("utf-8"))
    with pytest.raises(ValueError, match="orçamento"):
        Conversation().ask(question, ChatSettings(budget=budget - 1), project, confirm=lambda _: True)
    client.assert_called_once()


def test_short_function_in_a_quoted_oversized_file_keeps_the_requested_statement(tmp_path):
    source = SOURCE + "def somar(valor):\n    valor += 1\n    return valor\n"
    fixture_repository(tmp_path / "repo", {SPACED: source}, "Função no fim do arquivo")
    scope = GitScope(tmp_path / "repo", ".", tmp_path / "perfil")
    line = len(ROWS) + 2
    preview = Conversation().preview(f'Explain line {line} of "{SPACED}"', ChatSettings(budget=3_000), scope)
    path, rows = preview.lines_by_path[0]
    assert path == SPACED and {line - 1, line} <= set(rows)
    assert preview.source_bytes < 900


@pytest.mark.parametrize("question", [
    'Explain "src/ação mensal.py:530-560"',
    r"Explique `src\ação mensal.py:530-560`",
])
def test_quoted_range_including_line_numbers_keeps_the_entire_path(project, question):
    preview = Conversation().preview(question, ChatSettings(), project)
    assert preview.lines_by_path == ((SPACED, tuple(range(528, 563))),)
