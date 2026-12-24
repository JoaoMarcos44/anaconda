"""Development options complete only from the indexed paths and only before the request."""
from unittest.mock import patch
from types import SimpleNamespace

import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.keys import Keys

from anaconda_harness import console_ui, patch_ui, path_completion
from anaconda_harness.commands import parse_command


@pytest.fixture
def completer():
    item = console_ui._ConsoleCompleter({"/implementar": "Patch", "/implement": "Patch",
                                        "/criar": "Projeto", "/create": "Projeto"})
    item.paths = ("src/cart.py", "src/loja antiga.py", "src/olho'dagua.py", "tests/test_cart.py", "tests/test_tax.py")
    return item


def choices(completer, line):
    return list(completer.get_completions(Document(line), CompleteEvent(completion_requested=True)))


def applied(line, completion):
    return line[:len(line) + completion.start_position] + completion.text


@pytest.mark.parametrize(("line", "expected"), [
    ("/criar ", {"--previa", "--novo="}),
    ("/create ", {"--preview", "--new-file="}),
    ("/criar --previa --n", {"--novo="}),
    ("/create --new-file=demo/item.py --p", {"--preview"}),
    ("/implementar ", {"--previa", "--alvo=", "--novo=", "--testes=", "--corrigir="}),
    ("/implement ", {"--preview", "--target=", "--new-file=", "--tests=", "--repair="}),
    ("/implementar --previa --co", {"--corrigir="}),
    ("/implement --repair=12abcdef ", {"--preview"}),
    ("/implementar --previa --a", {"--alvo="}),
    ("/implement --tests=tests/test_cart.py --pre", {"--preview"}),
    ('/implementar --alvo="src/loja antiga.py" --n', {"--novo="}),
])
def test_suggests_flags_only_in_option_prefix(completer, line, expected):
    assert {item.text for item in choices(completer, line)} == expected


@pytest.mark.parametrize(("line", "completed", "target", "tests"), [
    ("/implementar --alvo=src/ca", "/implementar --alvo=src/cart.py", "src/cart.py", ()),
    ('/implementar --previa --alvo="src/lo', '/implementar --previa --alvo="src/loja antiga.py"', "src/loja antiga.py", ()),
    ("/implementar --alvo=src/olho", '/implementar --alvo="src/olho\'dagua.py"', "src/olho'dagua.py", ()),
    ("/implement --preview --target=src/ca", "/implement --preview --target=src/cart.py", "src/cart.py", ()),
    ("/implementar --testes=tests/test_c", "/implementar --testes=tests/test_cart.py", None, ("tests/test_cart.py",)),
    ("/implement --tests=tests/test_cart.py,tests/test_t", "/implement --tests=tests/test_cart.py,tests/test_tax.py", None,
     ("tests/test_cart.py", "tests/test_tax.py")),
    ("/implementar --testes=tests/test_cart.py --alvo=src/ca", "/implementar --testes=tests/test_cart.py --alvo=src/cart.py",
     "src/cart.py", ("tests/test_cart.py",)),
    (r"/implementar --alvo=.\src\ca", "/implementar --alvo=src/cart.py", "src/cart.py", ()),
    ('/implement --target=".\\src\\lo', '/implement --target="src/loja antiga.py"', "src/loja antiga.py", ()),
    (r"/implementar --testes=.\tests\test_c", "/implementar --testes=tests/test_cart.py", None, ("tests/test_cart.py",)),
])
def test_completed_paths_roundtrip_through_request_parser(completer, line, completed, target, tests):
    result, = choices(completer, line)
    text = applied(line, result)
    assert text == completed
    command, arg = parse_command(text + " fazer ajuste")
    assert command == "/implementar"
    parsed = patch_ui._request_options(arg)
    assert parsed.target_paths == ((target,) if target else ())
    assert parsed.tests == tests and parsed.request == "fazer ajuste"


@pytest.mark.parametrize("line", [
    "/criar --alvo=src/", "/create --tests=tests/", "/criar demo --n", "criar ",
    "/implementar --alvo=src/cart.py --co", "/implementar --corrigir=12abcdef --alvo=src/",
    "/implementar --corrigir=12abcdef --testes=", "/criar --co", "/implement --tests=tests --re",
    "/implementar --novo=", "/implementar --novo=src/", "/implement --new-file=src/",
    "/implementar ajustar --alvo=src/", "/implement --preview adjust --target=src/",
    "/implementar --testes=tests/test_cart.py corrigir --testes=tests/",
    "/implementar --desconhecida --alvo=src/", "/implementar --novo= --alvo=src/",
    "/implementar --testes=a,,b --alvo=src/", '/implementar --alvo="x"resto --alvo=src/',
])
def test_never_completes_new_paths_or_text_after_request(completer, line):
    assert choices(completer, line) == []


def test_paths_are_safe_bounded_and_never_read_from_disk(completer, monkeypatch):
    completer.paths = ("src/hidden.py", "src/\x1b[2J.py", "src/\u202eoculto.py", "src/a\u2028b.py",
                       *(f"src/item-{number:03}.py" for number in range(110)))
    monkeypatch.setattr(path_completion, "display_path", lambda path: "[oculto]" if path == "src/hidden.py" else path)
    with patch("os.scandir", side_effect=AssertionError("disk")), \
         patch("os.listdir", side_effect=AssertionError("disk")), \
         patch("builtins.open", side_effect=AssertionError("disk")):
        result = choices(completer, "/implementar --alvo=src/")
    assert [item.text for item in result] == [f"src/item-{number:03}.py" for number in range(100)]


def test_test_paths_that_parser_cannot_roundtrip_are_not_suggested(completer):
    completer.paths = ("tests/with space.py", "tests/with,comma.py", "tests/test_cart.py",
                       "tests/test_ação.py", "tests/fixtures.json", "tests/test_cart.py:3")
    assert [item.text for item in choices(completer, "/implementar --testes=tests/")] == ["tests/test_cart.py"]


def test_test_completion_separates_production_files_and_test_files(completer):
    options = choices(completer, "/implementar --testes=")
    assert [item.text for item in options] == ["tests/test_cart.py", "tests/test_tax.py"]


def test_real_tab_replaces_only_the_path_at_the_cursor(completer):
    before, after = r"/implementar --previa --alvo=.\src\ca", " Corrigir total"
    buffer = Buffer(document=Document(before + after, cursor_position=len(before)), completer=completer)
    bindings = console_ui._console_bindings(console_ui._CtrlC())
    binding, = bindings.get_bindings_for_keys((Keys.ControlI,))
    binding.handler(SimpleNamespace(current_buffer=buffer))
    assert buffer.text == "/implementar --previa --alvo=src/cart.py" + after


@pytest.mark.parametrize("flag", ["--alvo=", "--target="])
def test_target_does_not_suggest_existing_tests(completer, flag):
    completer.paths = ("src/cart.py", "src/test_cart.py", "src/cart_test.py", "tests/helper.py", "src/tests/helper.py")
    assert [item.text for item in choices(completer, "/implementar " + flag)] == ["src/cart.py"]
