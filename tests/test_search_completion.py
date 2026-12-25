"""Search Tab completion uses only the supplied inventory paths."""
from unittest.mock import patch
from types import SimpleNamespace

import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.keys import Keys

from anaconda_harness import console_history, console_ui
from anaconda_harness.commands import parse_command


@pytest.fixture
def completer():
    item = console_ui._ConsoleCompleter({"/buscar": "Busca", "/search": "Search", "/ler": "Ler"})
    item.paths = ("src/alpha.py", "src/Abaco.PY", "src/com espaço@v1.py", " pasta/relatório.py",
                  "src/notes.txt", "src/\x1b[2J.py", "src/\u202eoculto.py")
    return item


def choices(completer, line):
    return list(completer.get_completions(Document(line), CompleteEvent(completion_requested=True)))


def applied(line, completion):
    return line[:len(line) + completion.start_position] + completion.text


@pytest.mark.parametrize("command", ["/buscar", "buscar", "/search", "search"])
@pytest.mark.parametrize("selector", ["defs:total", "calls:nome*", "callers:nome()"])
def test_search_shortcuts_complete_a_valid_selector_without_changing_it(completer, command, selector):
    line = f"{command} {selector}@src/al"
    options = choices(completer, line)
    assert [applied(line, item) for item in options] == [f"{command} {selector}@src/alpha.py"]
    assert parse_command(applied(line, options[0])) == ("/buscar", f"{selector}@src/alpha.py")


def test_normalizes_the_prefix_but_inserts_the_literal_git_path(completer):
    line = "/search DeFs:K()@SRC\\AB"
    result, = choices(completer, line)
    assert applied(line, result) == "/search DeFs:K()@src/Abaco.PY"


def test_empty_prefix_offers_only_safe_python_files(completer):
    options = choices(completer, "/buscar calls:if*@")
    assert [item.text for item in options] == ["src/alpha.py", "src/Abaco.PY", "src/com espaço@v1.py",
                                               " pasta/relatório.py"]


def test_definition_paths_follow_supported_grammars_and_calls_stay_python(completer):
    completer.paths = ("src/load.rs", "src/load.java", "src/task.PSM1", "src/item.kts", "src/readme.txt",
                       "src/load.py", "src/code.vbs")
    assert [item.text for item in choices(completer, "/buscar defs:Soma-Valor@")] == [
        "src/load.rs", "src/load.java", "src/task.PSM1", "src/item.kts", "src/load.py"]
    assert [item.text for item in choices(completer, "/buscar callers:load@")] == ["src/load.py"]
    assert not choices(completer, "/buscar calls:Soma-Valor@")


def test_tab_binding_applies_completion_only_at_the_cursor(completer):
    before = "/search callers:nome()@SRC\\AB"
    after = " and remaining text"
    buffer = Buffer(document=Document(before + after, cursor_position=len(before)), completer=completer)
    bindings = console_ui._console_bindings(console_ui._CtrlC())
    binding, = bindings.get_bindings_for_keys((Keys.ControlI,))
    binding.handler(SimpleNamespace(current_buffer=buffer))
    assert buffer.text == "/search callers:nome()@src/Abaco.PY" + after


@pytest.mark.parametrize(("prefix", "path"), [
    ("src/com ", "src/com espaço@v1.py"),
    ("src/com espaço@", "src/com espaço@v1.py"),
    (" ", " pasta/relatório.py"),
])
def test_spaces_and_at_signs_in_literal_paths_are_preserved(completer, prefix, path):
    line = "/buscar defs:total@" + prefix
    result, = choices(completer, line)
    assert applied(line, result) == "/buscar defs:total@" + path
    assert parse_command(applied(line, result)) == ("/buscar", "defs:total@" + path)


@pytest.mark.parametrize("line", [
    "/buscar email pessoa@example.org", "/buscar pessoa@example.org", "search pessoa@example.org",
    "Explique defs:total@", "/perguntar defs:total@", "/ler defs:total@",
    "/buscar def:total@", "/buscar defs:@", "/buscar defs:*@", "/buscar defs:if@",
    "/buscar calls:foo**@", "/buscar callers:foo(1)@", "/buscar defs:foo.py@",
    "/buscar defs:foo bar@", "/buscar defs:foo*@ src/x\\n",
])
def test_questions_plain_text_email_and_invalid_names_get_no_paths(completer, line):
    assert choices(completer, line) == []


def test_safe_python_files_only_and_at_most_100_without_disk_access(completer):
    completer.paths = ("src/note.txt", "src/\x1b[2J.py", "src/\u202eoculto.py",
                       *(f"src/item-{number:03}.py" for number in range(110)))
    with patch("os.scandir", side_effect=AssertionError("disk access")), \
         patch("os.listdir", side_effect=AssertionError("disk access")), \
         patch("builtins.open", side_effect=AssertionError("disk access")):
        options = choices(completer, "/buscar defs:item@src/")
    assert [item.text for item in options] == [f"src/item-{number:03}.py" for number in range(100)]


def test_completion_respects_the_query_budget_including_the_selector(completer):
    from anaconda_harness.retrieval import MAX_QUERY_CHARS
    selector = "callers:total@"
    path = "a" * (MAX_QUERY_CHARS - len(selector) - len(".py")) + ".py"
    completer.paths = ("b" + path, path)
    assert [item.text for item in choices(completer, "/buscar " + selector)] == [path]


def test_search_completion_does_not_persist_search_arguments(completer):
    line = "/search callers:total()@src/al"
    result, = choices(completer, line)
    completed = applied(line, result)
    history = console_history.CommandHistory()
    history.store_string(completed)
    assert history.get_strings() == []
