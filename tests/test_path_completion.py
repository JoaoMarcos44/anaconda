"""Tab completes committed paths without /indexar, also by file name and inside a question."""
import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from anaconda_harness import console_ui, path_completion, terminal
from anaconda_harness.experiment_data import fixture_repository

PATHS = ("docs/guia.md", "src/loja/Logger.py", "src/loja/LoggerFactory.py", "src/loja/preço final.py", "src/total.py", "web/total.js")


def complete(completer, text):
    return [(item.text, item.start_position) for item in completer.get_completions(Document(text), CompleteEvent(completion_requested=True))]


@pytest.fixture
def completer():
    made = console_ui._ConsoleCompleter(terminal.completion_commands())
    made.load_paths = lambda: PATHS
    return made


def test_the_first_tab_reads_the_paths_once(completer):
    calls = []
    completer.load_paths = lambda: calls.append(1) or PATHS
    assert complete(completer, "/ler src/t") == [("src/total.py", -5)]
    assert complete(completer, "/ler web/") == [("web/total.js", -4)]
    assert calls == [1]


def test_commands_and_ordinary_typing_read_nothing(completer):
    completer.load_paths = lambda: pytest.fail("no path is needed")
    complete(completer, "/ana")
    complete(completer, "/modelo gp")
    list(completer.get_completions(Document("explique src/t"), CompleteEvent(text_inserted=True)))


@pytest.mark.parametrize("text, expected", [
    ("/ler Logger", ["src/loja/Logger.py", "src/loja/LoggerFactory.py"]),
    ("/ler total", ["src/total.py", "web/total.js"]),
    ("/fatiar logger", ["src/loja/Logger.py:", "src/loja/LoggerFactory.py:"]),
    ("/ler loja/Logger", []), ("/ler L", []), ("/ler zzz", []),
])
def test_a_file_name_finds_its_folder(completer, text, expected):
    assert [item for item, _ in complete(completer, text)] == expected


@pytest.mark.parametrize("text, expected", [
    ("explique src/to", [("src/total.py", -6)]), ("o que faz @Logger", [("src/loja/Logger.py", -7), ("src/loja/LoggerFactory.py", -7)]),
    ("veja (web/", [("web/total.js", -4)]), ("explique `src/tot", [("src/total.py", -7)]),
    ("explique preço", []), ("oi, tudo", []), ("explique ", []), ("explique a", []),
])
def test_a_question_completes_its_last_word(completer, text, expected):
    assert complete(completer, text) == expected


def test_hidden_names_are_not_suggested(completer):
    completer.load_paths = lambda: ("src/\x1b[2J.py", "src/ghp_" + "a1B2" * 9 + ".py", "src/ok.py")
    assert complete(completer, "explique src/") == [("src/ok.py", -4)]


def test_a_very_long_line_stays_fast(completer):
    completer.load_paths = lambda: tuple(f"src/p{n}/file{n}.py" for n in range(20_000))
    for text in ("a" * 100_000, "a/" * 50_000, "explique " + "x" * 50_000, "(" * 50_000):
        complete(completer, text)
    assert len(complete(completer, "explique file1")) == 100


def test_the_session_supplies_the_paths_that_index_shows(tmp_path):
    fixture_repository(tmp_path / "repo", {"src/a.py": "x = 1\n", "b.js": "f()\n"}, "Caminhos")
    session = terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "profile")
    assert set(path_completion.load(session)) == {"src/a.py", "b.js"} == set(session.tab_paths)
    assert not (tmp_path / "profile").exists()  # reading creates no history
    empty = terminal.Session(repo=tmp_path / "outro", data_dir=tmp_path / "profile")
    (tmp_path / "outro").mkdir()
    assert path_completion.load(empty) == ()


def test_the_toolbar_offers_tab_without_an_index():
    ui = console_ui._ConsoleUI(terminal.completion_commands(), input=DummyInput(), output=DummyOutput())
    ui._completer.load_paths = lambda: PATHS
    ui._session.default_buffer.reset(document=Document("/ler "))
    assert "depois de /indexar" not in "".join(value for _, value in ui._toolbar())
