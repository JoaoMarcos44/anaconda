"""A Tab inside a token keeps the suffix, remaining arguments and menu labels intact."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import to_formatted_text
from prompt_toolkit.formatted_text.utils import fragment_list_to_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from anaconda_harness import commands, console_ui, i18n


PATHS = ("src/cart.py", "src/catalog.kt", "src/case.rs", "src/My Cart.py", "src/literal:3", "src/café.ts")


@pytest.fixture
def completer():
    menu = console_ui._ConsoleCompleter(commands.COMMANDS)
    menu.paths = PATHS
    menu.load_names = lambda p: ("Cart.total", "Cart.tax", "Cart.too")
    menu.model_ids = ("gpt-alpha", "gpt-beta")
    menu.model_efforts = {"gpt-alpha": ("low", "high")}
    menu.current_model = "gpt-alpha"
    return menu


def document(marked):
    left, right = marked.split("|")
    return Document(left + right, cursor_position=len(left))


def entries(completer, marked):
    return list(completer.get_completions(document(marked), CompleteEvent(completion_requested=True)))


def tab(completer, marked):
    buf = Buffer(document=document(marked), completer=completer)
    buf.start_completion = Mock(side_effect=AssertionError("unexpected ambiguous menu"))
    action, = console_ui._console_bindings(console_ui._CtrlC()).get_bindings_for_keys((Keys.ControlI,))
    action.handler(SimpleNamespace(current_buffer=buf))
    return buf.document.text_before_cursor + "|" + buf.document.text_after_cursor


@pytest.mark.parametrize("before,after", [
    ("/aj|da", "/ajuda|"),
    ("  /le|r  src/cart.py:2", "  /ler|  src/cart.py:2"),
    ("/fat|ar src/cart.py:11", "/fatiar| src/cart.py:11"),
    ("/model gpt-|eta high", "/model gpt-beta| high"),
    ("/model 1 h|gh rest", "/model 1 high| rest"),
    ("/effort hi|h", "/effort high|"),
    ("/buscar --linguagem=Py|on symbol", "/buscar --linguagem=Python| symbol"),
    ("/read src/ca|.py", "/read src/cart.py|"),
    ("/ler src/c|rt.py:40", "/ler src/cart.py|:40"),
    ("/read src/ca|.kt:action", "/read src/catalog.kt|:action"),
    ("/read src/caf|.ts", "/read src/café.ts|"),
    ("/read src/cart.py:Cart.t|al", "/read src/cart.py:Cart.total|"),
    ('/read "src/My C|.py":13', '/read "src/My Cart.py"|:13'),
    ("/ler 'src/M| Cart.py':8", "/ler 'src/My Cart.py'|:8"),
    ('/slice "src/My C|.py":14', '/slice "src/My Cart.py":|14'),
    ("/slice src/ca|.rs:22", "/slice src/case.rs:|22"),
    ("/slice src/ca|.rs", "/slice src/case.rs:|"),
    ("/search defs:tax@src/ca|.kt", "/search defs:tax@src/catalog.kt|"),
    ("/implement --target=src/ca|.py  keep this", "/implement --target=src/cart.py|  keep this"),
    ("look at src/ca|.py and src/case.rs", "look at src/cart.py| and src/case.rs"),
    ("/read src/cart|.py", "/read src/cart.py|"),
    ("/ler src/car|t.py:4", "/ler src/cart.py|:4"),
    ("/ler src/car|:14", "/ler src/cart.py|:14"),
    ("/slice src/car|:2", "/slice src/cart.py:|2"),
    ("/model 1 h| other", "/model 1 high| other"),
    ("/read src/cart|", "/read src/cart.py|"),
])
def test_unique_completion_keeps_the_right_side(completer, before, after):
    with i18n.using("pt"):
        assert tab(completer, before) == after


@pytest.mark.parametrize("line", [
    "/ler src/ca|.md", "/read src/ca|.PY", "/model gpt-|omega",
    "/effort h|unknown", "/aj|unknown", "/read src/ca|.pyx:12", "/read src/ca|.py.py",
])
def test_an_incompatible_continuation_cannot_be_duplicated_or_discarded(completer, line):
    assert not entries(completer, line)
    assert tab(completer, line) == line


def test_ambiguous_choices_show_full_names_and_cycle_without_losing_the_extension(completer):
    completer.paths = ("src/card.py", "src/map.go", "src/cart.kt", "src/cart.py")
    line = "/read src/ca|.py:15"
    results = entries(completer, line)
    names = ["src/card.py", "src/cart.py"]
    assert [fragment_list_to_text(to_formatted_text(c.display)) for c in results] == names
    buf = Buffer(document=document(line), completer=completer)
    buf._set_completions(results)
    for index, path in enumerate(names):
        buf.go_to_completion(index)
        assert buf.text == "/read " + path + ":15"
    buf.cancel_completion()
    assert buf.document == document(line)


def test_moving_the_cursor_does_not_reuse_a_filtered_menu(completer):
    for extension in (".py", ".kt", ".rs", ".py"):
        options = entries(completer, "/read src/ca|" + extension)
        assert len(options) == 1
        assert options[0].text + extension in PATHS
    assert len(entries(completer, "/read src/ca|")) == 4


def test_mismatched_secret_entry_never_lists_the_repository(completer):
    completer.paths = ()
    completer.load_paths = Mock(side_effect=AssertionError("unexpected Git access"))
    assert entries(completer, "password=local-example /read src/ca|.py") == []
    completer.load_paths.assert_not_called()


@pytest.mark.parametrize("left,right", [("src/ca", ".py"), ("src/c", "rt.py")])
def test_real_tab_then_a_queued_selector_and_enter(tmp_path, left, right):
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(commands.COMMANDS, input=source, output=DummyOutput())
        source.send_text("/read " + left + right + "\x1b[D" * len(right) + "\t:9\r")
        line = ui.read(tmp_path, ".", "", paths=PATHS)
        assert line == "/read src/cart.py:9"


@pytest.mark.parametrize("command,delimiter", [
    ("/read ", ""), ("/ler ", ""), ("/slice ", ":"), ("/buscar defs:tax@", ""),
    ("/implement --target=", ""), ("look at ", ""), ("/analisar ", ""),
])
def test_suffix_is_checked_before_the_hundred_item_limit(completer, command, delimiter):
    hidden = tuple(f"src/lib{i}.kt" for i in range(1_200))
    later = tuple(f"src/lib{i}.py" for i in range(150))
    completer.paths = hidden + later
    marked = command + "src/li|.py" + delimiter
    matches = entries(completer, marked)
    assert [c.text + ".py" for c in matches] == list(later[:100])
    assert [c.text for c in entries(completer, command + "src/li|")][:2] == [p + delimiter for p in hidden[:2]]


@pytest.mark.parametrize("command", ["/ler ", "/read ", "/implement --target="])
def test_a_quoted_extension_can_disambiguate_a_late_spaced_path(completer, command):
    completer.paths = tuple(f"src/long {i}.rs" for i in range(120)) + ("src/long cart.py",)
    assert tab(completer, command + '"src/l| cart.py"') == command + '"src/long cart.py"|'


def test_a_folder_suffix_can_match_even_if_the_child_file_does_not(completer):
    completer.paths = tuple(f"src/other{i}/a.py" for i in range(120)) + ("src/orders/review.txt",)
    assert tab(completer, "/escopo src/|ders") == "/escopo src/orders|"


def test_suffix_does_not_poison_the_cached_basename_ranking(completer):
    completer.paths = tuple(f"prefix/{i}/cart.kt" for i in range(180)) + ("other/cart.py",)
    assert tab(completer, "/read ca|.py") == "/read other/cart.py|"
    assert len(entries(completer, "/read car|.kt")) == 100
    assert len(entries(completer, "/read cart|")) == 100
    assert tab(completer, "/read car|.py") == "/read other/cart.py|"


def test_preserve_language_filters_while_matching_the_extension(completer):
    completer.paths = tuple(f"src/foo{i}.rs" for i in range(120)) + ("src/food.py",)
    assert tab(completer, "/search --language=Python defs:f@src/fo|.py") == "/search --language=Python defs:f@src/food.py|"
    assert not entries(completer, "/search --language=Rust defs:f@src/fo|.py")


@pytest.mark.parametrize("line", ["/model gpt-alpha|alpha", "/read src/cart|art.py", "/read src/cart.|.py"])
def test_overlapping_prefix_and_suffix_are_not_a_license_to_delete_text(completer, line):
    assert not entries(completer, line)
    assert tab(completer, line) == line


@pytest.mark.parametrize("before,expected", [
    ('/implement --target="src/car"| --new-file="src/next.py"',
     '/implement --target="src/cart.py"| --new-file="src/next.py"'),
    ("/read src/litera|:3", "/read src/literal:3|"),
    ("/search --language=Py|on,Rust item", "/search --language=Python|,Rust item"),
    ("/buscar --linguagem Py|on,TypeScript item", "/buscar --linguagem Python|,TypeScript item"),
    ("look at @src/c|art.py after", "look at src/cart.py| after"),
    ("/read ./src/c|art.py:4", "/read src/cart.py|:4"),
])
def test_keep_delimiters_for_later_options_and_allow_normalized_prefixes(completer, before, expected):
    assert tab(completer, before) == expected
