"""Tab should resolve the same path and symbol forms accepted by /read and /slice."""
from functools import partial
from unittest.mock import Mock

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import console_ui, path_completion, terminal
from anaconda_harness.experiment_data import fixture_repository


def menu(paths, names):
    result = console_ui._ConsoleCompleter(terminal.completion_commands())
    result.paths, result.load_names = paths, names
    return result


def completed(completer, line):
    items = completer.get_completions(Document(line), CompleteEvent(completion_requested=True))
    return [line[:len(line) + item.start_position] + item.text for item in items]


@pytest.mark.parametrize("command", ["/slice", "/fatiar"])
@pytest.mark.parametrize("path", ["src.py/view.js", "src/view.python.js", "src/graph.pyi.ts"])
def test_python_in_the_directory_or_stem_does_not_hide_non_python_functions(command, path):
    names = Mock(return_value=("show",))
    assert completed(menu([path], names), f"{command} {path}:sh") == [f"{command} {path}:show"]
    names.assert_called_once_with(path)


@pytest.mark.parametrize("suffix", [".py", ".pY", ".PYI", ".PyW"])
@pytest.mark.parametrize("quote", ["", '"', "'"])
def test_slice_does_not_offer_a_python_declaration_as_a_line(suffix, quote):
    path = "lib/cart" + suffix
    names = Mock(return_value=("show",))
    text = f"/fatiar {quote}{path}{quote}:sh"
    assert completed(menu([path], names), text) == []
    names.assert_not_called()
    assert completed(menu([path], names), text.replace("/fatiar", "/ler")) == [
        f"/ler {quote}{path}{quote}:show"]


@pytest.mark.parametrize("command", ["/read", "/ler", "/slice", "/fatiar"])
@pytest.mark.parametrize("suffix,expected", [
    ("Cart::", ["Cart::add", "Cart::total"]), ("caRT::To", ["Cart::total"]),
    ("cart.to", ["Cart.total"]), ("to", ["Cart.total", "Bill.total"]),
    ("Cart::no", []), ("caRT::TotaL", ["Cart::total"]),
])
def test_qualified_completion_replaces_the_whole_selector_once(command, suffix, expected):
    completer = menu(("src/My Cart.rs",), lambda path: ("Cart.add", "Cart.total", "Bill.total"))
    line = command + r' "src\My Cart.rs":'
    assert completed(completer, line + suffix) == [line + name for name in expected]


def test_unicode_expansion_uses_the_original_text_length():
    completer = menu(("src/order.ts",), lambda path: ("Strasse.total",))
    assert completed(completer, "/read src/order.ts:Stra\u00dfe::t") == ["/read src/order.ts:Strasse::total"]


def test_qualified_menu_item_opens_the_intended_method_in_the_repository(tmp_path, capsys):
    repo = tmp_path / "repo"
    path = "src/cart.py"
    # /read shows lines from the selected declaration onward. Put the
    # namesake above it so selecting the wrong method cannot pass by accident.
    fixture_repository(repo, {path: "class Other:\n    def total(self):\n        return 999\n\n"
                                    "class Cart:\n    def total(self):\n        return 1729\n"}, "tab")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "profile")
    completer = menu(path_completion.load(session), partial(path_completion.function_names, session))
    line, = completed(completer, "/ler src/cart.py:cart::to")
    assert line == "/ler src/cart.py:Cart::total"
    session.execute(line)
    out = capsys.readouterr().out
    assert "return 1729" in out and "return 999" not in out


@pytest.mark.parametrize("extra", [(), ("tools/a:b.py",)])
def test_repeated_tabs_do_not_rescan_a_large_inventory_or_cache_the_names(extra):
    class Path(str):
        visits = 0

        def __contains__(self, *args):
            Path.visits += 1
            return super().__contains__(*args)

        def casefold(self):
            Path.visits += 1
            return super().casefold()

        def replace(self, *args):
            Path.visits += 1
            return super().replace(*args)

    paths = tuple(Path(f"src/p{i:05}.py") for i in range(50_000)) + extra
    names = Mock(side_effect=[("Cart.save",), ("Cart.sample",), ()])
    completer = menu(paths, names)
    base = "/read src/p49999.py:"
    assert completed(completer, base + "s") == [base + "Cart.save"]
    Path.visits = 0
    assert completed(completer, base + "sa") == [base + "Cart.sample"]
    assert completed(completer, base + "sam") == []
    assert names.call_count == 3 and Path.visits < 16


def test_prefix_cache_tracks_replacements_case_collisions_and_private_misses():
    names = Mock(return_value=("load",))
    completer = menu(("Cart.js", "other.py"), names)
    assert completed(completer, "/ler CART.JS:l") == ["/ler CART.JS:load"]
    assert completed(completer, "/ler CART.JS:privateunpublishedword") == []
    assert completed(completer, "/ler privatefilename.js:l") == []
    assert "private" not in repr(vars(completer._path_index))
    completer.paths = ("Cart.js", "cart.js")
    names.reset_mock()
    assert completed(completer, "/ler CART.JS:l") == []
    assert completed(completer, "/ler Cart.js:l") == ["/ler Cart.js:load"]
    assert completed(completer, "/ler cart.js:l") == ["/ler cart.js:load"]
    assert names.call_count == 2
    completer.paths = ("item.js", "other.py")
    assert completed(completer, "/ler Cart.js:l") == []
    assert names.call_count == 2


def test_colons_in_inventory_paths_preserve_direct_and_basename_matches():
    paths = ("src/x.rs", "src/x.rs:temp.md", "src/a:b.js", "other/head:thing.txt")
    completer = menu(paths, lambda path: ("Cart.test",))
    assert completed(completer, "/ler src/x.rs:t") == ["/ler src/x.rs:Cart.test", "/ler src/x.rs:temp.md"]
    assert completed(completer, "/ler src/a:b.js:Cart::te") == ["/ler src/a:b.js:Cart::test"]
    assert completed(completer, "/ler head:th") == ["/ler other/head:thing.txt"]
    assert completed(completer, "/ler src/x.rs:12") == ["/ler src/x.rs:12", "/ler src/x.rs:temp.md:12"]


def test_qualified_menus_follow_new_inventory_and_policy_with_the_same_number_of_files():
    from types import SimpleNamespace

    path = "src/cart.py"
    active = [path]
    exposed = ["Cart.total"]
    checks = []

    def listing():
        checks.append(tuple(active))
        return tuple(active)

    source = menu((), lambda file: exposed)
    source.menu = SimpleNamespace(paths=listing, listing=None)
    question = "/read src/cart.py:Cart::"
    assert completed(source, question) == [question + "total"]
    exposed[:] = ["Cart.tax"]
    assert completed(source, question) == [question + "tax"]
    active[:] = ["src/bill.py"]
    assert not completed(source, question)
    assert checks == [(path,), (path,), ("src/bill.py",)]


@pytest.mark.parametrize("arg", ["::", "src/cart.py:1", "src/cart.py:2-13", "src/cart.py::name"])
def test_unsupported_or_numeric_suffixes_do_not_load_names(arg):
    names = Mock(side_effect=AssertionError("unexpected file read"))
    assert list(path_completion.of_a_file(["src/cart.py"], arg, names)) == []
    names.assert_not_called()


def test_one_shot_file_list_prefers_literal_case_and_detects_ambiguity():
    names = Mock(return_value=("Cart.save",))
    entries = ("a/Cart.ts", "a/cart.ts", "a/Other.ts")
    assert list(path_completion.of_a_file(iter(entries), "a/CART.ts:Ca", names)) == []
    names.assert_not_called()
    assert list(path_completion.of_a_file(iter(entries), "a/Cart.ts:Ca", names)) == [("Cart.save", -2)]
    names.assert_called_once_with("a/Cart.ts")
